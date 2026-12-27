from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from src.db.models import City, Location, Trip
from src.services.cities import city_of_district, districts
from src.services.clock import utcnow

# Друзьям сообщаем не сразу: за это время можно исправить город или скрыться.
ANNOUNCE_DELAY = timedelta(minutes=5)


def set_location(session: Session, telegram_id: int, city: City) -> bool:
    """Upsert текущей локации пользователя (флоу 0.5.2).

    True, если человек сменил один город на другой.

    Единственное место, где меняется город. Новый город ставит в очередь
    уведомление друзьям (Этап 10), отправляет его src/jobs.py.
    До открытия сессии вызови residence.prepare_move: первый город решает,
    в какой базе хранить новичка.
    """
    location = session.get(Location, telegram_id)
    moved = location is not None and location.city_id != city.id
    if location is None:
        location = Location(user_id=telegram_id)
        session.add(location)
    if location.city_id != city.id:
        # Вернулся в уже объявленный город, пока новый не разослан, — молчим.
        location.announce_at_utc = (
            None
            if location.announced_city_id == city.id
            else utcnow() + ANNOUNCE_DELAY
        )
    location.country_code = city.country_code
    location.city_id = city.id
    location.updated_at_utc = utcnow()
    return moved


def confirm_location(session: Session, telegram_id: int, city_id: int) -> City | None:
    """«Да, я всё ещё здесь». None, если город с тех пор другой или удалён."""
    location = session.get(Location, telegram_id)
    if location is None or location.city_id != city_id:
        return None
    location.updated_at_utc = utcnow()
    return session.get(City, city_id)


def people_in_districts(session: Session) -> list[int]:
    """У кого городом или в поездке записан район большого города (ADR-47)."""
    known = districts()
    found = {
        user_id
        for user_id, city_id in session.execute(select(Location.user_id, Location.city_id))
        if city_id in known
    }
    for user_id, city_id, home_id in session.execute(
        select(Trip.user_id, Trip.city_id, Trip.home_city_id)
    ):
        if city_id in known or home_id in known:
            found.add(user_id)
    return sorted(found)


def leave_district(session: Session, user_id: int) -> tuple[City, City] | None:
    """Заменить район его городом: (район, город), если менялся город человека.

    Человек никуда не переехал: дата обновления прежняя, друзьям не сообщаем.
    Поездки исправляем так же, но о них отдельно не говорим.
    """
    known = districts()
    for trip in session.scalars(
        select(Trip).where(
            Trip.user_id == user_id,
            or_(Trip.city_id.in_(list(known)), Trip.home_city_id.in_(list(known))),
        )
    ).all():
        trip.city_id = city_of_district(session, trip.city_id)
        if trip.home_city_id is not None:
            home_id = city_of_district(session, trip.home_city_id)
            trip.home_city_id = home_id if home_id != trip.city_id else None
    location = session.get(Location, user_id)
    if location is None:
        return None
    old_id, new_id = location.city_id, city_of_district(session, location.city_id)
    if old_id == new_id:
        return None
    if location.announced_city_id is not None:
        location.announced_city_id = city_of_district(session, location.announced_city_id)
    if location.announced_city_id == new_id:
        location.announce_at_utc = None  # друзья этот город уже знают
    location.city_id = new_id
    return session.get(City, old_id), session.get(City, new_id)
