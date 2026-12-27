"""Невидимка на время.

Скрывает по-прежнему один флаг invisible_mode: его читают все проверки
видимости. Срок только говорит, когда фоновая задача этот флаг снимет.
Пока человека не предупредили, невидимка не выключается: пусть лучше
город побудет скрытым дольше, чем покажется неожиданно.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import City, Location, User, VisibilitySettings
from src.services.clock import utcnow
from src.services.settings import get_see
from src.services.trip_parse import MONTHS_GEN

FOREVER = "forever"
TERMS = {"day": timedelta(days=1), "week": timedelta(days=7), FOREVER: None}
WARN_BEFORE = timedelta(hours=3)
MIN_NOTICE = timedelta(hours=1)  # если предупреждение запоздало (бот лежал)
# Выключаемся днём по времени города, чтобы предупреждение не пришло ночью.
END_FROM, END_BEFORE = 12, 21


def _zone(session: Session, user_id: int) -> ZoneInfo | timezone:
    location = session.get(Location, user_id)
    city = session.get(City, location.city_id) if location else None
    try:
        return ZoneInfo(city.timezone_iana) if city else timezone.utc
    except (ZoneInfoNotFoundError, ValueError):
        return timezone.utc


def _end(now: datetime, term: timedelta, zone: ZoneInfo | timezone) -> datetime:
    """Не раньше, чем через term, и всегда днём."""
    local = (now + term).replace(tzinfo=timezone.utc).astimezone(zone)
    if local.hour >= END_BEFORE:
        local += timedelta(days=1)
    if not END_FROM <= local.hour < END_BEFORE:
        local = local.replace(hour=END_FROM, minute=0)
    return local.replace(second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)


def hide(session: Session, settings: VisibilitySettings, term: str) -> None:
    """Включить невидимку или продлить её, считая от этой минуты."""
    length = TERMS[term]
    settings.invisible_mode = True
    settings.invisible_warned = False
    settings.invisible_until_utc = (
        _end(utcnow(), length, _zone(session, settings.user_id)) if length else None
    )


def unhide(settings: VisibilitySettings) -> None:
    settings.invisible_mode = False
    settings.invisible_until_utc = None
    settings.invisible_warned = False


def until_label(session: Session, settings: VisibilitySettings) -> str | None:
    """«28 декабря, 17:15» по времени города. None — срока нет."""
    if not settings.invisible_mode or settings.invisible_until_utc is None:
        return None
    zone = _zone(session, settings.user_id)
    local = settings.invisible_until_utc.replace(tzinfo=timezone.utc).astimezone(zone)
    return f"{local.day} {MONTHS_GEN[local.month - 1]}, {local:%H:%M}"


def _with_term(session: Session, border: datetime, warned: bool) -> list[VisibilitySettings]:
    return list(
        session.scalars(
            select(VisibilitySettings)
            .join(User, User.telegram_id == VisibilitySettings.user_id)
            .where(
                User.deleted_at_utc.is_(None),
                VisibilitySettings.invisible_mode.is_(True),
                VisibilitySettings.invisible_until_utc <= border,
                VisibilitySettings.invisible_warned.is_(warned),
            )
        )
    )


def take_warnings(session: Session) -> list[tuple[int, str, str]]:
    """Кого предупредить о конце невидимки: (user_id, когда, что увидят друзья)."""
    now = utcnow()
    due = _with_term(session, now + WARN_BEFORE, warned=False)
    for settings in due:
        settings.invisible_warned = True
        settings.invisible_until_utc = max(settings.invisible_until_utc, now + MIN_NOTICE)
    return [(s.user_id, until_label(session, s), get_see(s)) for s in due]


def end_hiding(session: Session) -> int:
    """Выключить невидимки, срок которых вышел."""
    due = _with_term(session, utcnow(), warned=True)
    for settings in due:
        unhide(settings)
    return len(due)
