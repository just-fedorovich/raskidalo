"""Кто хранится в базе РФ. Правило меняется только здесь.

Правило Александра от 26.12.2026: в базе РФ тот, кто провёл в городах РФ больше
половины известного времени за последний год. Время до регистрации, без города
и со скрытым местоположением неизвестно, его не считаем и год не удлиняем.

Для расчёта раз в сутки отмечается страна человека: отрезки «страна, с … по …»
в country_stays. Города туда не пишутся, старше года ничего не остаётся.
Эта история нужна только для соблюдения закона о хранении данных. Показывать её,
считать по ней статистику или строить функции нельзя (Александр, 26.12.2026).
"""

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import Connection, delete, or_, select, update
from sqlalchemy.orm import Session

from src.db import split
from src.db.base import SessionLocal
from src.db.models import CountryStay, Location, VisibilitySettings
from src.services.clock import utcnow

# История описана в docs/privacy.md. Меняя расчёт или срок, поправь и политику.
# Если выключить, новые отметки не пишутся, а старые остаются в базе.
KEEP_HISTORY = True

YEAR = timedelta(days=365)


def home_region(ru_days: int, known_days: int, country_code: str | None, current: str) -> str:
    """Само правило. country_code — страна текущего города, None — города нет."""
    if known_days:
        return split.RU if ru_days * 2 > known_days else split.MAIN
    if country_code is None:
        return current  # считать не из чего
    return split.RU if country_code == "RU" else split.MAIN


def _days(stays, today: date) -> tuple[int, int]:
    """(дней в РФ, известных дней) за последний год. Сегодня входит."""
    tomorrow = today + timedelta(days=1)
    first = tomorrow - YEAR
    ru = known = 0
    for stay in stays:
        days = ((stay.ended_on or tomorrow) - max(stay.started_on, first)).days
        if days > 0:
            known += days
            ru += days if stay.country_code == "RU" else 0
    return ru, known


def homes(db: Session | Connection, today: date) -> dict[int, str]:
    """Где должен храниться каждый, у кого указан город."""
    stays = defaultdict(list)
    for stay in db.execute(
        select(
            CountryStay.user_id,
            CountryStay.country_code,
            CountryStay.started_on,
            CountryStay.ended_on,
        )
    ):
        stays[stay.user_id].append(stay)
    return {
        user_id: home_region(*_days(stays[user_id], today), country, split.region_of(user_id))
        for user_id, country in db.execute(select(Location.user_id, Location.country_code))
    }


def prepare_move(user_id: int, country_code: str | None) -> None:
    """Перед сменой города перенести человека, если его база меняется.

    Важно для новичка: первый город сразу пишется в нужную базу. Вызывать
    до открытия сессии.
    """
    if split.ru_engine is None or country_code is None:
        return
    with SessionLocal() as session:
        stays = session.scalars(select(CountryStay).where(CountryStay.user_id == user_id)).all()
    days = _days(stays, utcnow().date())
    split.move_person(user_id, home_region(*days, country_code, split.region_of(user_id)))


def note_countries(session: Session, today: date) -> None:
    """Отметить, кто в какой стране сегодня, и стереть всё старше года."""
    hidden = set(
        session.scalars(
            select(VisibilitySettings.user_id).where(
                or_(
                    VisibilitySettings.invisible_mode.is_(True),
                    VisibilitySettings.level == "none",
                    VisibilitySettings.granularity == "nothing",
                )
            )
        )
    )
    now, since = {}, {}
    for user_id, country, updated_at in session.execute(
        select(Location.user_id, Location.country_code, Location.updated_at_utc)
    ):
        if user_id not in hidden:
            now[user_id], since[user_id] = country, updated_at.date()
    # Самый первый запуск: город известен с даты его последнего обновления.
    first_run = not session.scalars(select(CountryStay.user_id)).all()
    for stay in session.scalars(select(CountryStay).where(CountryStay.ended_on.is_(None))).all():
        if now.get(stay.user_id) == stay.country_code:
            del now[stay.user_id]  # всё по-прежнему
        elif stay.started_on == today:
            session.delete(stay)  # отметка за сегодня уже устарела
        else:
            stay.ended_on = today
    session.flush()
    session.add_all(
        CountryStay(
            user_id=user_id,
            started_on=min(since[user_id], today) if first_run else today,
            country_code=country,
        )
        for user_id, country in now.items()
    )
    session.flush()
    first = today + timedelta(days=1) - YEAR
    session.execute(delete(CountryStay).where(CountryStay.ended_on <= first))
    session.execute(
        update(CountryStay).where(CountryStay.started_on < first).values(started_on=first)
    )


def daily(today: date) -> int:
    """Раз в сутки: отметить страны и перенести тех, чья база изменилась."""
    if KEEP_HISTORY:
        with SessionLocal.begin() as session:
            note_countries(session, today)
    if split.ru_engine is None:
        return 0
    with SessionLocal() as session:
        due = [(i, home) for i, home in homes(session, today).items() if home != split.region_of(i)]
    for user_id, home in due:
        split.move_person(user_id, home)
    return len(due)


def delete_user_stays(session: Session, user_id: int) -> None:
    session.execute(delete(CountryStay).where(CountryStay.user_id == user_id))
