"""Петля возврата (Этап 10): кому и что пора сообщить.

Здесь только выборки из БД. Тексты — в src/handlers/nearby.py,
расписание и отправка — в src/jobs.py.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from src.db.models import City, Location, User, VisibilitySettings
from src.services.clock import utcnow
from src.services.friends import get_friendship
from src.services.trips import crossings_for, is_travelling
from src.services.viewing import FriendView, friend_ids, view_user

CHECK_EVERY = timedelta(days=25)  # «раз в 3–4 недели»
CHECK_HOURS = range(11, 20)  # спрашиваем днём по времени города
LOUD_HOURS = range(9, 22)  # вне этих часов уведомления приходят без звука


@dataclass
class Arrival:
    view: FriendView  # кто приехал, с учётом его приватности
    city: City
    recipient_ids: list[int]
    # Друзья, которые сюда едут (Этап 12): [(id, с какого дня, по какой)].
    travellers: list[tuple[int, date, date]] = field(default_factory=list)


def local_hour(city: City) -> int:
    try:
        tz = ZoneInfo(city.timezone_iana)
    except (ZoneInfoNotFoundError, ValueError):
        tz = timezone.utc
    return datetime.now(tz).hour


def wants_nearby(session: Session, user_id: int) -> bool:
    settings = session.get(VisibilitySettings, user_id)
    return settings is None or settings.notify_nearby


def arrival_recipients(session: Session, location: Location) -> list[int]:
    """Взаимные друзья в том же городе, которым стоит сообщить о приезде.

    Подружившиеся уже после смены города узнали о ней в момент дружбы.
    """
    result = []
    for friend_id in friend_ids(session, location.user_id):
        friend = session.get(User, friend_id)
        theirs = session.get(Location, friend_id)
        if friend is None or friend.deleted_at_utc is not None:
            continue
        if theirs is None or theirs.city_id != location.city_id:
            continue
        friendship = get_friendship(session, location.user_id, friend_id)
        if friendship.mutual_at_utc and friendship.mutual_at_utc >= location.updated_at_utc:
            continue
        if wants_nearby(session, friend_id):
            result.append(friend_id)
    return result


def pending_recipients(session: Session, user_id: int) -> list[int]:
    """Кому скоро уйдёт уведомление о приезде user_id (для честной подписи)."""
    location = session.get(Location, user_id)
    if location is None or location.announce_at_utc is None:
        return []
    if view_user(session, session.get(User, user_id)).city_id is None:
        return []
    return arrival_recipients(session, location)


def take_arrivals(session: Session) -> list[Arrival]:
    """Забрать созревшие объявления о смене города.

    Очередь очищается до отправки: при сбое уведомление лучше потерять,
    чем прислать дважды. Приватность проверяется здесь, а не при смене города.
    """
    due = session.scalars(select(Location).where(Location.announce_at_utc <= utcnow())).all()
    arrivals = []
    for location in due:
        location.announce_at_utc = None
        location.announced_city_id = location.city_id
        user = session.get(User, location.user_id)
        city = session.get(City, location.city_id)
        if user is None or user.deleted_at_utc is not None or city is None:
            continue
        view = view_user(session, user)
        if view.city_id is None:
            continue
        recipient_ids = arrival_recipients(session, location)
        travellers = _coming_here(session, location, recipient_ids)
        if recipient_ids or travellers:
            arrivals.append(Arrival(view, city, recipient_ids, travellers))
    return arrivals


def _coming_here(
    session: Session, location: Location, skip: list[int]
) -> list[tuple[int, date, date]]:
    """Друзья, чья поездка ведёт в новый город user_id."""
    if is_travelling(session, location.user_id):
        return []  # о совпадении двух поездок уже сообщил take_matches
    coming: dict[int, tuple[int, date, date]] = {}
    for trip, _, _ in crossings_for(
        session, location.user_id, location.city_id, date.min, date.max
    ):
        if trip.user_id not in skip and wants_nearby(session, trip.user_id):
            coming.setdefault(
                trip.user_id, (trip.user_id, trip.date_from, trip.date_to)
            )
    return list(coming.values())


def take_city_checks(session: Session) -> list[tuple[int, City]]:
    """Кого пора спросить «Ты всё ещё в X?»: (user_id, город)."""
    border = utcnow() - CHECK_EVERY
    due = session.scalars(
        select(Location)
        .join(User, User.telegram_id == Location.user_id)
        .outerjoin(VisibilitySettings, VisibilitySettings.user_id == Location.user_id)
        .where(
            User.deleted_at_utc.is_(None),
            Location.updated_at_utc <= border,
            or_(Location.last_check_at_utc.is_(None), Location.last_check_at_utc <= border),
            or_(VisibilitySettings.user_id.is_(None), VisibilitySettings.ask_city.is_(True)),
        )
    ).all()
    checks = []
    for location in due:
        city = session.get(City, location.city_id)
        if city is None or local_hour(city) not in CHECK_HOURS:
            continue
        if is_travelling(session, location.user_id):
            continue  # в поездке свои вопросы, см. trips.take_prompts
        location.last_check_at_utc = utcnow()
        checks.append((location.user_id, city))
    return checks
