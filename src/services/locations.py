from datetime import timedelta

from sqlalchemy.orm import Session

from src.db.models import City, Location
from src.services.clock import utcnow
from src.services.residence import note_city

# Друзьям сообщаем не сразу: за это время можно исправить город или скрыться.
ANNOUNCE_DELAY = timedelta(minutes=5)


def set_location(session: Session, telegram_id: int, city: City) -> bool:
    """Upsert текущей локации пользователя (флоу 0.5.2).

    True, если человек сменил один город на другой.

    Единственное место, где меняется город. Новый город ставит в очередь
    уведомление друзьям (Этап 10), отправляет его src/jobs.py.
    До открытия сессии вызови residence.prepare_move: город может перенести
    человека в другую базу.
    """
    note_city(session, telegram_id, city.country_code)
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
