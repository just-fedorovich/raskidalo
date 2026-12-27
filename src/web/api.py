"""Запросы webapp к данным (Этап 15).

Правил приватности здесь нет: всё, что видно о друге, решают те же сервисы,
что и в чате (viewing.view_user, trips.radar). Нет и запросов, которые
соединяют двух людей (ADR-23).
"""

import asyncio
import logging
from base64 import b64encode
from datetime import date, timedelta
from functools import partial
from urllib.parse import quote

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.storage.base import BaseStorage
from aiogram.types import InlineQueryResultCachedPhoto
from aiogram.utils.deep_linking import create_start_link
from aiohttp import web
from sqlalchemy.orm import Session

from src.db.base import SessionLocal
from src.db.models import City, Location, Trip, User
from src.handlers.friends import RESULT_LINES, accept_and_tell, request_people
from src.handlers.invites import INVITE_TEXT
from src.handlers.location import forget_city_question
from src.handlers.menu import next_step
from src.handlers.trips import PROBLEMS, TELL_REFUSALS, clean_ticket, take_announcement
from src.jobs import notify
from src.keyboards import is_author
from src.services import news
from src.services.analytics import track
from src.services.cities import (
    city_label,
    city_labels,
    country_point,
    distance_between,
    suggest_cities,
)
from src.services.clock import time_ago, utcnow
from src.services.friends import (
    block_requests,
    can_find,
    decline_request,
    find_user_by_username,
    incoming_requests,
    list_friends,
    outgoing_count,
    set_alias,
)
from src.services.hiding import TERMS, hide, unhide, until_label
from src.services.invites import get_or_create_token
from src.services.locations import confirm_location, set_location
from src.services.metrics import collect, live
from src.services.names import clean_alias, full_name, name_for
from src.services.photos import get_photo, visible_photos
from src.services.residence import prepare_move
from src.services.settings import SEE, get_see, get_settings, set_see
from src.services.trip_parse import MAX_AHEAD_DAYS, check_dates, format_dates
from src.services.trips import (
    MAX_TRIPS,
    Meeting,
    announce_targets,
    create_trip,
    local_today,
    own_trip,
    radar,
    user_trips,
    visible_part,
)
from src.services.users import refresh_name, update_name
from src.services.viewing import view_user

log = logging.getLogger(__name__)

routes = web.RouteTableDef()
BOT = web.AppKey("bot", Bot)
STORAGE = web.AppKey("storage", BaseStorage)

STALE = timedelta(days=14)
SWITCHES = (
    "invisible_mode", "notify_nearby", "ask_city", "findable", "show_photo", "send_news",
)
MAX_PHOTOS = 12  # за один запрос; остальные страница спросит следующим


class Refusal(Exception):
    """Отказ с текстом, который можно показать человеку."""

    def __init__(self, status: int, code: str, text: str) -> None:
        super().__init__(code)
        self.status, self.code, self.text = status, code, text


GONE = Refusal(404, "gone", "Этой поездки уже нет.")
BAD = Refusal(400, "bad", "Не понял запрос. Обнови карту.")


async def _body(request: web.Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise BAD from None
    if not isinstance(body, dict):
        raise BAD
    return body


def _number(value) -> int:
    # Больше 2^63 база не примет.
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 2**63:
        raise BAD
    return value


def _path_id(request: web.Request) -> int:
    return _number(int(request.match_info["id"][:20]))


def _person(session: Session, viewer_id: int, user: User) -> dict:
    """tg — имя из Telegram, если зритель назвал друга по-своему."""
    name, real = name_for(session, viewer_id, user), full_name(user)
    return {
        "id": user.telegram_id,
        "name": name,
        "username": user.username,
        "tg": real if name != real else None,
    }


def _city(session: Session, city: City) -> dict:
    return {
        "id": city.id,
        "name": city.name_ru,
        "country": city_label(session, city).rsplit(", ", 1)[1],
        "lat": city.latitude,
        "lon": city.longitude,
    }


# --- Карта ---


def _pins(session: Session, user_id: int, friends: list[User]) -> tuple[list[dict], int]:
    """Булавки друзей и сколько друзей на карту не попало."""
    pins: dict[tuple, dict] = {}
    hidden = 0
    for friend in friends:
        view = view_user(session, friend)
        if view.city_id is not None:
            place = _city(session, session.get(City, view.city_id))
            key = ("city", view.city_id)
        else:
            # Виден не город, а страна: её код берём, только если её можно показать.
            code = (
                session.get(Location, friend.telegram_id).country_code
                if view.country_name is not None
                else None
            )
            point = country_point(session, code) if code else None
            if point is None:
                hidden += 1
                continue
            place = {
                "id": None,
                "name": None,
                "country": view.country_name,
                "lat": point.latitude,
                "lon": point.longitude,
            }
            key = ("country", code)
        pin = pins.setdefault(key, {**place, "people": []})
        pin["people"].append({**_person(session, user_id, friend), "ago": view.updated_ago})
    for pin in pins.values():
        pin["people"].sort(key=lambda p: p["name"])
    return list(pins.values()), hidden


def _settings(session: Session, user_id: int) -> dict:
    settings = get_settings(session, user_id)
    return {
        "see": get_see(settings),
        **{field: getattr(settings, field) for field in SWITCHES},
        "invisible_until": until_label(session, settings),
    }


def _trip_line(session: Session, trip: Trip) -> dict:
    return {
        "id": trip.id,
        "city": session.get(City, trip.city_id).name_ru,
        "dates": format_dates(trip.date_from, trip.date_to),
    }


def _home(session: Session, user_id: int) -> dict:
    friends = list_friends(session, user_id)
    pins, hidden = _pins(session, user_id, friends)
    location = session.get(Location, user_id)
    city = session.get(City, location.city_id) if location else None
    today = local_today(session, user_id)
    return {
        "city": _city(session, city) if city else None,
        "ago": time_ago(location.updated_at_utc) if city else None,
        # Город давно не подтверждали: карта предложит сделать это одной кнопкой.
        "stale": bool(city) and utcnow() - location.updated_at_utc >= STALE,
        "pins": pins,
        "friends": len(friends),
        "hidden": hidden,
        "asked": outgoing_count(session, user_id) > 0,
        "requests": [
            _person(session, user_id, u) for u in incoming_requests(session, user_id)
        ],
        "trips": [_trip_line(session, t) for t in user_trips(session, user_id)],
        "settings": _settings(session, user_id),
        "today": today.isoformat(),
        "ahead_days": MAX_AHEAD_DAYS,
    }


def _home_response(user_id: int) -> web.Response:
    with SessionLocal.begin() as session:  # настройки могут создаться при чтении
        return web.json_response(_home(session, user_id))


async def _has_main_app(bot: Bot) -> bool:
    """Есть ли у бота «главное приложение» (@BotFather): ярлык открывает только его.

    Ответ живёт до перезапуска: включили в @BotFather — перезапустить бота.
    """
    try:
        return bool((await bot.me()).has_main_web_app)
    except Exception:  # без ярлыка карта работает
        log.warning("Не узнал, есть ли у бота главное приложение", exc_info=True)
        return False


@routes.get("/api/home")
async def home(request: web.Request) -> web.Response:
    user_id = request["user"].id
    with SessionLocal.begin() as session:  # настройки могут создаться при чтении
        if request.query.get("open"):
            refresh_name(session, request["user"])
        data = _home(session, user_id)
        if request.query.get("open"):
            track(session, "webapp_opened", user_id, {"found": len(data["pins"])})
            item = news.current(session, user_id)
            data["news"] = {"key": item.key, "text": item.line} if item else None
    if request.query.get("open"):
        data["shortcut"] = await _has_main_app(request.app[BOT])
    return web.json_response(data)


@routes.post("/api/news")
async def news_seen(request: web.Request) -> web.Response:
    """Карточку о новинке показали или закрыли. Карта сама знает, можно ли её показать."""
    body = await _body(request)
    key, done = body.get("key"), body.get("done")
    if key not in {n.key for n in news.NEWS if n.line} or not isinstance(done, bool):
        raise BAD
    with SessionLocal.begin() as session:
        (news.mark_opened if done else news.mark_shown)(session, request["user"].id, key)
    return web.json_response({})


# --- Статистика, только для автора (Этап 17) ---


def _metrics(days: int, shift: timedelta) -> dict:
    with SessionLocal() as session:
        return collect(session, utcnow(), days, shift)


def _live() -> dict:
    with SessionLocal() as session:
        return live(session, utcnow())


def _only_author(request: web.Request) -> None:
    if not is_author(request["user"]):
        raise Refusal(403, "author", "Эта страница только для автора бота.")


@routes.get("/api/stats/live")
async def stats_live(request: web.Request) -> web.Response:
    """Что происходит прямо сейчас: страница спрашивает каждые 10 секунд."""
    _only_author(request)
    return web.json_response(await asyncio.to_thread(_live))


@routes.get("/api/stats")
async def stats(request: web.Request) -> web.Response:
    _only_author(request)
    days = {"1": 1, "7": 7, "30": 30}.get(request.query.get("days", ""), 0)
    try:  # на сколько минут часы автора впереди UTC
        minutes = max(-720, min(840, int(request.query.get("tz", "0"))))
    except ValueError:
        raise BAD from None
    # В потоке: подсчёт не должен задерживать ответы бота.
    data = await asyncio.to_thread(_metrics, days, timedelta(minutes=minutes))
    me = await request.app[BOT].me()
    return web.json_response({**data, "bot": me.username})


# --- Город ---


@routes.post("/api/cities")  # не GET: адреса запросов видны в журнале хостинга
async def find_cities(request: web.Request) -> web.Response:
    query = (await _body(request)).get("q")
    if not isinstance(query, str):
        raise BAD
    with SessionLocal() as session:
        found = suggest_cities(session, query[:64])
        cities = []
        for city, label in zip(found, city_labels(session, found)):
            # Подпись «название, область, страна»: всё после названия — мелким.
            place = label.removeprefix(f"{city.name_ru}, ")
            cities.append(_city(session, city) | {"country": place})
        return web.json_response({"cities": cities})


@routes.post("/api/city")
async def change_city(request: web.Request) -> web.Response:
    me = request["user"]
    city_id = _number((await _body(request)).get("city_id"))
    with SessionLocal() as session:
        city = session.get(City, city_id)
        if city is None:
            raise Refusal(404, "gone", "Этого города больше нет в списке.")
        country_code = city.country_code
    prepare_move(me.id, country_code)
    with SessionLocal.begin() as session:
        is_first = session.get(Location, me.id) is None
        city = session.get(City, city_id)
        moved = set_location(session, me.id, city)
        update_name(session, me.id, me.first_name, me.username, me.last_name)
        track(session, "location_updated", me.id, {"moved": moved, "via": "webapp"})
        label = city_label(session, city)
        session.flush()
        step, kb = next_step(session, me.id)
    bot = request.app[BOT]
    await forget_city_question(request.app[STORAGE], bot.id, me.id)
    if is_first:  # в чате ещё висит вопрос о городе: закрываем его и даём меню
        await notify(bot, me.id, f"Есть, ты на карте: {label}.\n\n{step}", kb)
    return _home_response(me.id)


@routes.post("/api/city/confirm")
async def still_here(request: web.Request) -> web.Response:
    user_id = request["user"].id
    city_id = _number((await _body(request)).get("city_id"))
    with SessionLocal.begin() as session:
        if confirm_location(session, user_id, city_id) is not None:
            track(session, "location_confirmed", user_id, {"via": "webapp"})
    return _home_response(user_id)


# --- Приватность ---


@routes.post("/api/settings")
async def change_settings(request: web.Request) -> web.Response:
    user_id = request["user"].id
    body = await _body(request)
    if len(body) != 1:
        raise BAD
    ((field, value),) = body.items()
    with SessionLocal.begin() as session:
        settings = get_settings(session, user_id)
        if field == "see" and isinstance(value, str) and value in SEE:
            set_see(settings, value)
            field = "granularity"
        elif field == "hide" and isinstance(value, str) and value in TERMS:
            hide(session, settings, value)
            field = "invisible_mode"
        elif field == "invisible_mode" and isinstance(value, bool):
            # True присылает только страница, открытая до обновления.
            hide(session, settings, "forever") if value else unhide(settings)
        elif field in SWITCHES and isinstance(value, bool):
            setattr(settings, field, value)
        else:
            raise BAD
        track(session, "settings_changed", user_id, {"field": field, "via": "webapp"})
        session.flush()
        return web.json_response(_settings(session, user_id))


# --- Поездки ---


def _meeting(session: Session, viewer_id: int, meeting: Meeting, badge: str) -> dict:
    if meeting.date_from and meeting.date_to:
        # Попутчик в том же городе или друг, который в эти дни окажется рядом.
        dates = format_dates(meeting.date_from, meeting.date_to)
        detail = f"вместе {dates}" if badge == "едет тоже" else dates
    else:
        detail = ""
    if badge not in ("едет тоже", "уже там"):
        place = meeting.city_name or "город скрыт"
        if meeting.distance_km:
            distance = f"{meeting.distance_km:,}".replace(",", "\u00a0")
            place = f"{place}, {distance}\u00a0км"
        detail = f"{place}, {detail}" if detail else place
    return {**_person(session, viewer_id, meeting.user), "badge": badge, "detail": detail}


def _ticket(session: Session, trip: Trip) -> dict:
    city = session.get(City, trip.city_id)
    home_city = session.get(City, trip.home_city_id) if trip.home_city_id else None
    found = radar(session, trip)
    meet = partial(_meeting, session, trip.user_id)
    people = [
        *(meet(m, "едет тоже") for m in found.crossing),
        *(meet(m, "уже там") for m in found.here),
        *(meet(m, "рядом") for m in found.nearby),
        *(meet(m, "в той же стране") for m in found.country),
    ]
    return {
        "id": trip.id,
        "from": home_city.name_ru if home_city else None,
        "to": city.name_ru,
        "first": trip.date_from.isoformat(),
        "last": trip.date_to.isoformat(),
        "days": (trip.date_to - trip.date_from).days + 1,
        "km": distance_between(home_city, city) if home_city else None,
        "people": people,
        "nearest": meet(found.nearest, "ближе всех") if found.nearest else None,
        "friends": found.friends_total,
        "told": trip.announced_at_utc is not None,
        "can_tell": trip.announced_at_utc is None and bool(announce_targets(session, trip)),
        "hidden": visible_part(session, trip.user_id) is None,
    }


@routes.post("/api/trips")
async def new_trip(request: web.Request) -> web.Response:
    user_id = request["user"].id
    body = await _body(request)
    city_id = _number(body.get("city_id"))
    try:
        first = date.fromisoformat(body.get("first"))
        last = date.fromisoformat(body.get("last"))
    except (TypeError, ValueError):
        raise Refusal(400, "dates", "Выбери даты поездки.") from None
    with SessionLocal.begin() as session:
        problem = check_dates(first, last, local_today(session, user_id))
        if last < first:
            raise Refusal(400, "dates", "Обратно раньше, чем туда. Проверь даты.")
        if problem:
            raise Refusal(400, "dates", PROBLEMS[problem])
        city = session.get(City, city_id)
        if city is None:
            raise BAD
        trip, is_new = create_trip(session, user_id, city, first, last)
        if trip is None:
            raise Refusal(
                409,
                "many",
                f"У тебя уже {MAX_TRIPS} поездок, больше не запомню. Отмени лишнюю.",
            )
        if is_new:
            found = radar(session, trip).found
            track(session, "trip_created", user_id, {"found": found, "via": "webapp"})
        return web.json_response(_ticket(session, trip))


@routes.get(r"/api/trips/{id:\d+}")
async def show_trip(request: web.Request) -> web.Response:
    with SessionLocal() as session:
        trip = own_trip(session, request["user"].id, _path_id(request))
        if trip is None:
            raise GONE
        return web.json_response(_ticket(session, trip))


@routes.delete(r"/api/trips/{id:\d+}")
async def cancel_trip(request: web.Request) -> web.Response:
    user_id = request["user"].id
    with SessionLocal.begin() as session:
        trip = own_trip(session, user_id, _path_id(request))
        if trip is None:
            raise GONE
        session.delete(trip)
        track(session, "trip_cancelled", user_id)
    return _home_response(user_id)


@routes.post(r"/api/trips/{id:\d+}/tell")
async def tell_friends(request: web.Request) -> web.Response:
    with SessionLocal.begin() as session:
        result, messages, kb = take_announcement(
            session, request["user"].id, _path_id(request)
        )
    if result == "gone":
        raise GONE
    if result != "ok":
        raise Refusal(409, result, TELL_REFUSALS[result])
    bot = request.app[BOT]
    sent = sum([await notify(bot, target, text, kb) for target, text in messages])
    return web.json_response({"sent": sent, "total": len(messages)})


@routes.post(r"/api/trips/{id:\d+}/share")
async def share_trip(request: web.Request) -> web.Response:
    """Билет картинкой. Кладём его в чат с ботом, а новым версиям Telegram
    отдаём ещё и готовое сообщение: его можно переслать, не выходя из карты."""
    user_id = request["user"].id
    bot = request.app[BOT]
    ticket = await clean_ticket(bot, user_id, _path_id(request))
    if ticket is None:
        raise GONE
    picture, text, link = ticket
    caption = f"{text}\n{link}"
    try:
        message = await bot.send_photo(user_id, picture, caption=caption)
    except TelegramAPIError:
        raise Refusal(
            502, "telegram", "Telegram не принял билет. Попробуй ещё раз."
        ) from None
    prepared = None
    if message.photo:
        try:
            prepared = await bot.save_prepared_inline_message(
                user_id=user_id,
                result=InlineQueryResultCachedPhoto(
                    id="ticket", photo_file_id=message.photo[-1].file_id, caption=caption
                ),
                allow_user_chats=True,
                allow_group_chats=True,
                allow_channel_chats=True,
            )
        except TelegramAPIError:
            pass  # билет уже в чате, оттуда его тоже можно переслать
    return web.json_response({"prepared_id": prepared.id if prepared else None})


# --- Друзья ---


@routes.post("/api/invite")
async def invite(request: web.Request) -> web.Response:
    with SessionLocal.begin() as session:
        token = get_or_create_token(session, request["user"].id)
    link = await create_start_link(request.app[BOT], token)
    share = f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(INVITE_TEXT, safe='')}"
    return web.json_response({"link": link, "share": share})


@routes.post("/api/friends")
async def add_friend(request: web.Request) -> web.Response:
    me = request["user"]
    username = (await _body(request)).get("username")
    if not isinstance(username, str):
        raise BAD
    target_id = None
    with SessionLocal() as session:
        target = find_user_by_username(session, username[:64])
        if target is not None and can_find(session, me.id, target.telegram_id):
            target_id = target.telegram_id
            name = full_name(target)
    if target_id is None:
        raise Refusal(
            404, "not_found", "В Раскидало этого человека пока не видно. Отправь ссылку."
        )
    bot = request.app[BOT]
    results = await request_people(bot, me, {target_id: name}, None)
    result = results[target_id]
    return web.json_response({"result": result, "text": RESULT_LINES[result]})


@routes.post(r"/api/friends/{id:\d+}/alias")
async def name_friend(request: web.Request) -> web.Response:
    """Своё имя для друга. Пустое — вернуть имя из Telegram."""
    user_id, friend_id = request["user"].id, _path_id(request)
    text = (await _body(request)).get("alias")
    if not isinstance(text, str):
        raise BAD
    alias = clean_alias(text)
    with SessionLocal.begin() as session:
        if not set_alias(session, user_id, friend_id, alias):
            raise Refusal(409, "gone", "Вы уже не друзья.")
        track(session, "friend_named", user_id, {"set": alias is not None, "via": "webapp"})
    return _home_response(user_id)


@routes.post("/api/photos")
async def photos(request: web.Request) -> web.Response:
    """Фото друзей: {id: картинка или null}. Чужих id в ответе не будет."""
    ids = (await _body(request)).get("ids")
    if not isinstance(ids, list) or len(ids) > MAX_PHOTOS:
        raise BAD
    wanted = [_number(i) for i in ids]
    with SessionLocal() as session:
        allowed = visible_photos(session, request["user"].id, wanted)
    bot = request.app[BOT]
    found = await asyncio.gather(*(get_photo(bot, i) for i in allowed))
    return web.json_response(
        {
            str(i): f"data:image/jpeg;base64,{b64encode(body).decode()}" if body else None
            for i, body in zip(allowed, found)
        }
    )


@routes.post(r"/api/requests/{id:\d+}")
async def answer_request(request: web.Request) -> web.Response:
    me = request["user"]
    from_id = _path_id(request)
    action = (await _body(request)).get("action")
    if action == "accept":
        done = await accept_and_tell(request.app[BOT], me, from_id) is not None
    elif action in ("decline", "block"):
        change, event = {
            "decline": (decline_request, "friend_request_declined"),
            "block": (block_requests, "friend_request_blocked"),
        }[action]
        with SessionLocal.begin() as session:
            done = change(session, me.id, from_id)
            if done:
                track(session, event, me.id)
    else:
        raise BAD
    if not done:
        raise Refusal(409, "gone", "Заявка уже неактуальна.")
    return _home_response(me.id)
