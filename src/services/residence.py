"""Кто хранится в базе РФ (ADR-26). Правило меняется только здесь.

Сейчас: люди, чей текущий город в РФ, и те, кто провёл в РФ больше половины
последних 12 месяцев. Дни считаются с момента разделения. Хранятся только
отрезки «был в РФ с … по …», без городов, и не дольше года.
"""

from datetime import date, timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.db import split
from src.db.base import SessionLocal
from src.db.models import Location, RuStay
from src.services.clock import utcnow

YEAR = timedelta(days=365)
HALF_YEAR_DAYS = 183


def home_region(country_code: str | None, ru_days: int, current: str) -> str:
    """Само правило. country_code — страна города, ru_days — дни за год."""
    if country_code is None:
        return current  # города нет, переносить не из-за чего
    if country_code == "RU" or ru_days >= HALF_YEAR_DAYS:
        return split.RU
    return split.MAIN


def ru_days(session: Session, user_id: int) -> int:
    today = utcnow().date()
    first = today - YEAR
    return sum(
        ((stay.ended_on or today) - max(stay.started_on, first)).days
        for stay in session.scalars(select(RuStay).where(RuStay.user_id == user_id))
        if (stay.ended_on or today) > first
    )


def prepare_move(user_id: int, country_code: str | None) -> None:
    """Перед сменой города перенести человека в нужную базу.

    Вызывать до открытия сессии: новый город сразу пишется туда, где
    человек теперь хранится, и не попадает в чужую базу даже на миг.
    """
    if split.ru_engine is None:
        return
    current = split.region_of(user_id)
    with SessionLocal() as session:
        target = home_region(country_code, ru_days(session, user_id), current)
    split.move_person(user_id, target)


def note_city(session: Session, user_id: int, country_code: str) -> None:
    """Отметить начало или конец времени в РФ. До разделения не считаем."""
    if split.ru_engine is None:
        return
    current = split.region_of(user_id)
    if home_region(country_code, ru_days(session, user_id), current) != current:
        raise RuntimeError("Перед set_location нужен prepare_move, см. residence.py")
    today = utcnow().date()
    stay = session.scalar(
        select(RuStay).where(RuStay.user_id == user_id, RuStay.ended_on.is_(None))
    )
    if country_code == "RU" and stay is None:
        # Вернулся в тот же день: продолжаем прежний отрезок.
        same_day = session.get(RuStay, (user_id, today))
        if same_day is not None:
            same_day.ended_on = None
        else:
            session.add(RuStay(user_id=user_id, started_on=today))
    elif country_code != "RU" and stay is not None:
        stay.ended_on = today


def delete_user_stays(session: Session, user_id: int) -> None:
    session.execute(delete(RuStay).where(RuStay.user_id == user_id))


def reconsider(today: date) -> int:
    """Раз в сутки: кто больше не набирает полгода, уезжает в основную базу."""
    with SessionLocal.begin() as session:
        session.execute(delete(RuStay).where(RuStay.ended_on < today - YEAR))
        due = []
        for user_id, country in session.execute(
            select(Location.user_id, Location.country_code)
        ).all():
            current = split.region_of(user_id)
            if current == split.MAIN and country != "RU":
                continue  # отрезки прошлого без нового города никого не переносят
            target = home_region(country, ru_days(session, user_id), current)
            if target != current:
                due.append((user_id, target))
    for user_id, target in due:
        split.move_person(user_id, target)
    return len(due)
