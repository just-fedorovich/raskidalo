"""Одно тихое сообщение новичку на следующий день (ADR-46).

Только тем, кто пришёл после выкладки, один раз за всё время, днём по времени
их города и только если их ждёт конкретный человек: заявка без ответа или
знакомый из переклички. Здесь только выборка, тексты — в handlers/hint_view.py.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db import split
from src.db.models import AnalyticsEvent, City, FriendLink, Location, Trip, User
from src.services import hints
from src.services.analytics import anon_user_id, track
from src.services.clock import utcnow
from src.services.friends import friend_ids, incoming_requests
from src.services.nearby import CHECK_HOURS

# Время выкладки (UTC). Кто был в боте раньше, новых уведомлений не получает.
SINCE = datetime(2026, 12, 27, 10, 30)
SENT = "newcomer_nudge_sent"
# Бот уже что-то присылал за эти дни — молчим. Сами заявки не в счёт:
# о них это сообщение и напоминает.
QUIET = timedelta(days=3)
PUSHES = (
    "nearby_notified", "city_check_sent", "city_fixed", "trip_match_notified",
    "trip_prompt_soon", "trip_prompt_arrival", "trip_prompt_return",
)
# Если из первых TRIAL получивших бота заблокируют TRIAL_BLOCKS, выключаемся.
TRIAL, TRIAL_BLOCKS = 10, 2
BLOCKED_WITHIN = timedelta(days=3)

log = logging.getLogger(__name__)


@dataclass
class Nudge:
    user_id: int
    kind: str  # request | roll
    people: list[User]


def _local(city: City, moment: datetime) -> datetime:
    try:
        tz = ZoneInfo(city.timezone_iana)
    except (ZoneInfoNotFoundError, ValueError):
        tz = timezone.utc
    return moment.replace(tzinfo=timezone.utc).astimezone(tz)


def _events(session: Session, anon: str, *kinds: str) -> list:
    rows = session.execute(
        select(AnalyticsEvent.event_type, AnalyticsEvent.created_at_utc).where(
            AnalyticsEvent.user_id_anon == anon, AnalyticsEvent.event_type.in_(kinds)
        )
    ).all()
    return sorted(rows, key=lambda row: row.created_at_utc)


def switched_off(session: Session) -> bool:
    """Первые получившие начали блокировать бота: больше не шлём."""
    sent = session.execute(
        select(AnalyticsEvent.user_id_anon, AnalyticsEvent.created_at_utc).where(
            AnalyticsEvent.event_type == SENT
        )
    ).all()
    first = sorted(sent, key=lambda row: row.created_at_utc)[:TRIAL]
    return blocked_after(session, first) >= TRIAL_BLOCKS


def blocked_after(session: Session, sent: list) -> int:
    """Сколько получивших заблокировали бота вскоре после сообщения."""
    return sum(
        any(
            row.created_at_utc <= event.created_at_utc <= row.created_at_utc + BLOCKED_WITHIN
            for event in _events(session, row.user_id_anon, "bot_blocked")
        )
        for row in sent
    )


def pushed(session: Session, user_id: int, since: datetime) -> bool:
    """Присылал ли бот что-то сам, не считая заявок в друзья."""
    if any(e.created_at_utc >= since for e in _events(session, anon_user_id(user_id), *PUSHES)):
        return True
    # «Вы теперь друзья» после заявки самого человека.
    accepted = session.scalars(
        select(FriendLink.link_id).where(
            FriendLink.owner_id == user_id,
            FriendLink.direction == "out",
            FriendLink.mutual_at_utc >= since,
        )
    ).all()
    if accepted:
        return True
    # Друг нажал «Сказать своим» о поездке.
    friends = friend_ids(session, user_id)
    return bool(friends) and bool(
        session.scalars(
            select(Trip.user_id).where(
                Trip.user_id.in_(friends), Trip.announced_at_utc >= since
            )
        ).all()
    )


def _due(session: Session, user: User, now: datetime) -> Nudge | None:
    location = session.get(Location, user.telegram_id)
    city = session.get(City, location.city_id) if location else None
    if city is None:
        return None  # без города не знаем, когда у человека день
    here = _local(city, now)
    if here.date() != _local(city, user.created_at_utc).date() + timedelta(days=1):
        return None
    if here.hour not in CHECK_HOURS:
        return None
    anon = anon_user_id(user.telegram_id)
    if _events(session, anon, SENT):
        return None
    blocks = _events(session, anon, "bot_blocked", "bot_unblocked")
    if blocks and blocks[-1].event_type == "bot_blocked":
        return None
    if pushed(session, user.telegram_id, now - QUIET):
        return None
    requests = incoming_requests(session, user.telegram_id)
    if requests:
        return Nudge(user.telegram_id, "request", requests)
    people = hints.candidates(session, user.telegram_id)
    return Nudge(user.telegram_id, "roll", people) if people else None


def take_nudges(session: Session) -> list[Nudge]:
    """Забрать тех, кому пора. Отметка ставится до отправки: лучше потерять
    сообщение при сбое, чем прислать дважды."""
    now = utcnow()
    newcomers = session.scalars(
        select(User).where(
            User.created_at_utc >= max(SINCE, now - QUIET), User.deleted_at_utc.is_(None)
        )
    ).all()
    if not newcomers or switched_off(session):
        return []
    nudges = []
    for user in newcomers:
        if not split.is_available(user.telegram_id):
            continue
        nudge = _due(session, user, now)
        if nudge is not None:
            track(session, SENT, user.telegram_id, {"kind": nudge.kind})
            session.flush()
            nudges.append(nudge)
    return nudges
