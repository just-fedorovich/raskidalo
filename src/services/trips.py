"""Поездки и подбор «с кем пересечься» (Этап 12, ТЗ §6.2).

Поездку видят только взаимные друзья и только в пределах настроек
VisibilitySettings — тех же, что действуют для текущего города:
невидимка, level='none' и granularity='nothing' скрывают её совсем,
'country_only' оставляет страну без города.
Прошедшие поездки удаляются: истории перемещений нет.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.db.models import City, Country, Location, Trip, User, VisibilitySettings
from src.services.cities import distance_between
from src.services.clock import time_ago, utcnow
from src.services.friends import list_friends

NEARBY_KM = 150
MAX_TRIPS = 10
# Попутчикам сообщаем не сразу: за это время можно отменить поездку.
MATCH_DELAY = timedelta(minutes=2)
PROMPT_HOURS = range(10, 21)  # напоминаем днём по местному времени


@dataclass
class Meeting:
    """Друг, с которым можно пересечься. city_name=None — город скрыт."""

    user: User
    city_name: str | None = None
    country_name: str | None = None
    distance_km: int | None = None
    # Дни, когда друг там; None — он там живёт.
    date_from: date | None = None
    date_to: date | None = None
    updated_ago: str | None = None  # для тех, кто там живёт


@dataclass
class Radar:
    here: list[Meeting] = field(default_factory=list)  # живут в этом городе
    crossing: list[Meeting] = field(default_factory=list)  # едут туда же
    nearby: list[Meeting] = field(default_factory=list)  # до 150 км
    country: list[Meeting] = field(default_factory=list)  # та же страна
    nearest: Meeting | None = None  # если выше пусто: ближайший друг
    friends_total: int = 0

    @property
    def found(self) -> int:
        return len({m.user.telegram_id for m in self.everyone()})

    def everyone(self) -> list[Meeting]:
        return [*self.crossing, *self.here, *self.nearby, *self.country]


def local_today(session: Session, user_id: int) -> date:
    """Сегодня в городе пользователя (ADR-7); без города — по UTC."""
    location = session.get(Location, user_id)
    city = session.get(City, location.city_id) if location else None
    return city_now(city).date()


def city_now(city: City | None) -> datetime:
    return datetime.now(ZoneInfo(city.timezone_iana) if city else timezone.utc)


def visible_part(session: Session, user_id: int) -> str | None:
    """Что друзья видят о перемещениях: 'city' | 'country' | None."""
    vis = session.get(VisibilitySettings, user_id)
    if vis is None:
        return "city"
    if vis.invisible_mode or vis.level == "none" or vis.granularity == "nothing":
        return None
    return "country" if vis.granularity == "country_only" else "city"


def create_trip(
    session: Session, user_id: int, city: City, first: date, last: date
) -> tuple[Trip | None, bool]:
    """(поездка, новая ли). Повтор той же фразы дубля не создаёт.

    None — уже MAX_TRIPS поездок.
    """
    trips = user_trips(session, user_id)
    for trip in trips:
        if (trip.city_id, trip.date_from, trip.date_to) == (city.id, first, last):
            return trip, False
    if len(trips) >= MAX_TRIPS:
        return None, False
    location = session.get(Location, user_id)
    home_id = location.city_id if location else None
    if home_id is not None:
        # Поездку добавили уже в другой поездке — вернуться надо домой.
        for trip in trips:
            if trip.city_id == home_id and trip.home_city_id is not None:
                home_id = trip.home_city_id
                break
    trip = Trip(
        user_id=user_id,
        city_id=city.id,
        home_city_id=home_id if home_id != city.id else None,
        date_from=first,
        date_to=last,
        created_at_utc=utcnow(),
        match_at_utc=utcnow() + MATCH_DELAY,
    )
    session.add(trip)
    session.flush()
    return trip, True


def user_trips(session: Session, user_id: int) -> list[Trip]:
    """Будущие и идущие поездки по порядку дат."""
    today = local_today(session, user_id)
    return list(
        session.scalars(
            select(Trip)
            .where(Trip.user_id == user_id, Trip.date_to >= today)
            .order_by(Trip.date_from, Trip.id)
        )
    )


def _friends_trips(session: Session, friends: list[User]) -> dict[int, list[Trip]]:
    """user_trips сразу для всех друзей, одним запросом."""
    result: dict[int, list[Trip]] = {f.telegram_id: [] for f in friends}
    if not friends:
        return result
    today = {i: local_today(session, i) for i in result}
    for trip in session.scalars(
        select(Trip).where(Trip.user_id.in_(list(result))).order_by(Trip.date_from, Trip.id)
    ):
        if trip.date_to >= today[trip.user_id]:
            result[trip.user_id].append(trip)
    return result


def own_trip(session: Session, user_id: int, trip_id: int) -> Trip | None:
    trip = session.get(Trip, trip_id)
    return trip if trip is not None and trip.user_id == user_id else None


def is_travelling(session: Session, user_id: int) -> bool:
    """Идёт ли поездка сегодня: тогда «ты всё ещё в X?» не спрашиваем."""
    today = local_today(session, user_id)
    return any(t.date_from <= today for t in user_trips(session, user_id))


def purge_past(session: Session) -> int:
    """Удалить закончившиеся поездки. Три дня запаса — на вопрос о возвращении."""
    border = utcnow().date() - timedelta(days=3)
    return session.execute(delete(Trip).where(Trip.date_to < border)).rowcount


def _country_name(session: Session, code: str) -> str:
    country = session.get(Country, code)
    return country.name_ru if country else code


def radar(session: Session, trip: Trip) -> Radar:
    """С кем из взаимных друзей можно пересечься в этой поездке."""
    target = session.get(City, trip.city_id)
    result = Radar()
    if target is None:
        return result
    nearest: tuple[int, Meeting] | None = None
    friends = list_friends(session, trip.user_id)
    trips = _friends_trips(session, friends)
    for friend in friends:
        result.friends_total += 1
        part = visible_part(session, friend.telegram_id)
        if part is None:
            continue
        overlapping = [
            t
            for t in trips[friend.telegram_id]
            if t.date_from <= trip.date_to and t.date_to >= trip.date_from
        ]
        # (город, с какого дня, по какой); без дней — живёт там.
        stays: list[tuple[City, date | None, date | None]] = []
        for other in overlapping:
            city = session.get(City, other.city_id)
            if city is not None:
                stays.append(
                    (
                        city,
                        max(other.date_from, trip.date_from),
                        min(other.date_to, trip.date_to),
                    )
                )
        # Если друг в отъезде все дни поездки, дома его не застать.
        away = any(
            t.date_from <= trip.date_from and t.date_to >= trip.date_to
            for t in overlapping
        )
        location = session.get(Location, friend.telegram_id)
        if location is not None and not away:
            city = session.get(City, location.city_id)
            if city is not None and all(city.id != s[0].id for s in stays):
                stays.append((city, None, None))

        best: tuple[int, int, str, Meeting] | None = None
        for city, first, last in stays:
            ago = None if first else time_ago(location.updated_at_utc)
            same_country = city.country_code == target.country_code
            country_name = _country_name(session, city.country_code)
            if part == "country":
                if not same_country:
                    continue
                meeting = Meeting(friend, None, country_name, None, first, last, ago)
                option = (3, 0, "country", meeting)
            else:
                distance = distance_between(target, city)
                meeting = Meeting(
                    friend, city.name_ru, country_name, distance, first, last, ago
                )
                if city.id == target.id:
                    option = (0, 0, "crossing" if first else "here", meeting)
                elif distance <= NEARBY_KM:
                    option = (1, distance, "nearby", meeting)
                elif same_country:
                    option = (2, distance, "country", meeting)
                else:
                    if nearest is None or distance < nearest[0]:
                        nearest = (distance, meeting)
                    continue
            if best is None or option[:2] < best[:2]:
                best = option
        if best is not None:
            getattr(result, best[2]).append(best[3])
    result.nearby.sort(key=lambda m: m.distance_km or 0)
    result.country.sort(key=lambda m: m.distance_km or 10**6)
    if not result.everyone() and nearest is not None:
        result.nearest = nearest[1]
    return result


def announce_targets(session: Session, trip: Trip) -> list[int]:
    """Кому уйдёт «я еду»: друзья в этом городе и рядом.

    Попутчики узнают сами (take_matches). Пусто, если поездка скрыта
    настройками самого путешественника.
    """
    if visible_part(session, trip.user_id) != "city":
        return []
    found = radar(session, trip)
    return [m.user.telegram_id for m in (*found.here, *found.nearby)]


def crossings_for(
    session: Session, user_id: int, city_id: int, first: date, last: date
) -> list[tuple[Trip, date, date]]:
    """Поездки друзей в этот же город, которые совпадают с указанными днями.

    Нужны, чтобы сообщить другу о новом совпадении. Пусто, если город
    user_id скрыт: иначе уведомление выдало бы его.
    """
    if visible_part(session, user_id) != "city":
        return []
    result = []
    friends = list_friends(session, user_id)
    trips = _friends_trips(session, friends)
    for friend in friends:
        for trip in trips[friend.telegram_id]:
            if (
                trip.city_id == city_id
                and trip.date_from <= last
                and trip.date_to >= first
            ):
                result.append(
                    (trip, max(first, trip.date_from), min(last, trip.date_to))
                )
    return result


def visible_trips_of(session: Session, friend_id: int) -> list[tuple[Trip, str]]:
    """Поездки друга для просмотра: [(поездка, «Рим, Италия» или «Италия»)]."""
    part = visible_part(session, friend_id)
    if part is None:
        return []
    result = []
    for trip in user_trips(session, friend_id):
        city = session.get(City, trip.city_id)
        if city is None:
            continue
        country = _country_name(session, city.country_code)
        label = f"{city.name_ru}, {country}" if part == "city" else country
        result.append((trip, label))
    return result


def delete_user_trips(session: Session, user_id: int) -> None:
    session.execute(delete(Trip).where(Trip.user_id == user_id))


@dataclass
class Match:
    """Два друга едут в один город. Сообщаем обоим."""

    trip: Trip
    other: Trip
    first: date
    last: date


def take_matches(session: Session) -> list[Match]:
    """Забрать созревшие совпадения новых поездок с поездками друзей.

    Как и в take_arrivals, очередь очищается до отправки. Скрытая поездка
    не выдаётся никому: ни та, ни другая сторона о ней не узнаёт.
    """
    due = session.scalars(select(Trip).where(Trip.match_at_utc <= utcnow())).all()
    due = sorted(due, key=lambda trip: trip.id)  # на этом порядке держится проверка ниже
    result = []
    for trip in due:
        trip.match_at_utc = None
        for other, first, last in crossings_for(
            session, trip.user_id, trip.city_id, trip.date_from, trip.date_to
        ):
            if visible_part(session, other.user_id) != "city":
                continue
            if other.match_at_utc is not None and other.id > trip.id:
                continue  # обе поездки новые: о паре сообщит вторая из них
            result.append(Match(trip, other, first, last))
    return result


def take_prompts(session: Session) -> list[tuple[str, Trip]]:
    """Кому пора напомнить о поездке: [(soon | arrival | return, поездка)].

    soon — за 1–2 дня, arrival — в поездке, return — на следующий день после.
    """
    result = []
    rows = session.scalars(
        select(Trip).where(Trip.last_prompt.is_distinct_from("return"))
    ).all()
    # Держим в памяти: иначе за городом каждого пришлось бы ходить отдельно.
    travellers = {trip.user_id for trip in rows}
    locations = session.scalars(  # noqa: F841
        select(Location).where(Location.user_id.in_(travellers))
    ).all()
    for trip in rows:
        target = session.get(City, trip.city_id)
        location = session.get(Location, trip.user_id)
        current = session.get(City, location.city_id) if location else None
        now_here = city_now(current)
        now_there = city_now(target)
        is_there = location is not None and location.city_id == trip.city_id
        if now_there.date() > trip.date_to:
            if now_there.hour not in PROMPT_HOURS:
                continue
            trip.last_prompt = "return"
            if is_there and trip.home_city_id is not None:
                result.append(("return", trip))
        elif now_there.date() >= trip.date_from:
            if trip.last_prompt == "arrival" or now_there.hour not in PROMPT_HOURS:
                continue
            trip.last_prompt = "arrival"
            if not is_there:
                result.append(("arrival", trip))
        elif trip.last_prompt is None and now_here.hour in PROMPT_HOURS:
            days_left = (trip.date_from - now_here.date()).days
            fresh = utcnow() - trip.created_at_utc < timedelta(hours=20)
            if days_left <= 2 and not fresh:
                trip.last_prompt = "soon"
                result.append(("soon", trip))
    return result
