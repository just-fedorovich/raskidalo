"""Поездки (Этап 12): «лечу в Тбилиси 3–7 января» -> с кем пересечься.

Роутер подключается последним: свободный текст без активного диалога
разбирается как фраза о поездке.
"""

import asyncio
from datetime import date, timedelta
from urllib.parse import quote

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.deep_linking import create_start_link
from sqlalchemy.orm import Session

from src.db.base import SessionLocal
from src.db.models import City, Trip, User
from src.handlers.nearby import display, who_is_here, with_username
from src.keyboards import BACK_ROW, MAIN_MENU_KB
from src.services.analytics import track
from src.services.cities import (
    biggest_cities,
    city_label,
    city_labels,
    distance_between,
    find_places,
)
from src.services.clock import utcnow
from src.services.friends import get_friendship
from src.services.invites import get_or_create_token
from src.services.locations import set_location
from src.services.names import name_for
from src.services.residence import prepare_move
from src.services.ticket import render_ticket
from src.services.trip_parse import (
    check_dates,
    format_dates,
    parse_trip,
    place_candidates,
)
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
from src.services.viewing import FriendView, friends_in_country

router = Router()
router.message.filter(F.chat.type == "private")

CAPTION_LIMIT = 1024  # лимит Telegram для подписи к картинке
CONFETTI = "5046509860389126442"  # эффект сообщения 🎉

EXAMPLE = "«лечу в Тбилиси 3–7 января»"
ASK_TRIP = (
    "✈️ Куда и когда? Напиши одной фразой, как другу:\n"
    f"{EXAMPLE} или «в Риме на выходных»."
)
PROBLEMS = {
    "past": "Эти даты уже прошли. Когда едешь?",
    "far": "Так далеко я не заглядываю, максимум на год вперёд. Когда едешь?",
    "long": "Это больше полугода, похоже на переезд 🙂 Назови даты покороче.",
    "invalid": "Не понял даты. Напиши, например, «3–7 января».",
}


class NewTrip(StatesGroup):
    waiting = State()


def _button(text: str, data: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, callback_data=data)]


def _kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _name(session: Session, viewer_id: int, user: User) -> str:
    """Как viewer_id знает этого человека."""
    return with_username(name_for(session, viewer_id, user), user.username)


def _write_button(user: User, name: str) -> list[InlineKeyboardButton]:
    """Ссылка на чат. Без @username Telegram может её не открыть — тогда пусто."""
    if not user.username:
        return []
    return [
        InlineKeyboardButton(
            text=f"💬 Написать: {name}",
            url=f"https://t.me/{user.username}",
        )
    ]


# --- Тексты ---


def _meeting_line(session: Session, viewer_id: int, meeting: Meeting) -> str:
    parts = []
    if meeting.city_name is None:
        parts.append("город скрыт")
    elif meeting.distance_km:
        parts.append(f"{meeting.city_name}, {meeting.distance_km} км")
    if meeting.date_from and meeting.date_to:
        parts.append(format_dates(meeting.date_from, meeting.date_to))
    elif meeting.updated_ago:
        parts.append(f"⏱ обновлено {meeting.updated_ago}")
    return f"• {_name(session, viewer_id, meeting.user)} — {', '.join(parts)}"


def trip_report(session: Session, trip: Trip) -> tuple[str, int]:
    """Главный ответ: с кем пересечься. Возвращает (текст, сколько своих)."""
    city = session.get(City, trip.city_id)
    found = radar(session, trip)
    lines = [
        f"✈️ {city_label(session, city)}, {format_dates(trip.date_from, trip.date_to)}",
        "",
    ]
    sections = (
        ("🎯 Едут туда же, вы совпадаете:", found.crossing),
        ("🏙 Уже там:", found.here),
        ("🚗 Рядом:", found.nearby),
        ("🌍 В той же стране:", found.country),
    )
    for title, meetings in sections:
        if meetings:
            lines += [title, *(_meeting_line(session, trip.user_id, m) for m in meetings), ""]
    if not found.found:
        if found.friends_total == 0:
            lines.append(
                "Друзей в Раскидало у тебя пока нет, поэтому и подсказать некого. "
                "Перешли билет своим: кто откроет ссылку, появится у тебя в заявках."
            )
        elif found.nearest is not None:
            near = found.nearest
            when = (
                f", {format_dates(near.date_from, near.date_to)}"
                if near.date_from and near.date_to
                else ""
            )
            lines.append(
                "Своих там пока не видно. Ближе всех "
                f"{_name(session, trip.user_id, near.user)}: {near.city_name}, {near.distance_km} км{when}."
            )
            lines.append("Перешли билет в общий чат: вдруг кто-то окажется рядом.")
        else:
            lines.append(
                "Своих там пока не видно. Перешли билет в общий чат: "
                "вдруг кто-то окажется рядом."
            )
        lines.append("")
    part = visible_part(session, trip.user_id)
    if part is None:
        lines.append("🕶 Твой город скрыт настройками, поэтому и поездку никто не видит.")
    elif part == "country":
        lines.append("🗺 Друзья увидят только страну: так стоит в настройках.")
    elif found.crossing and trip.match_at_utc is not None:
        lines.append("Через пару минут скажу попутчикам, что вы совпали.")
    else:
        lines.append("Поездку видят только взаимные друзья. Если кто-то добавится, скажу.")
    return "\n".join(lines).strip(), found.found


def _trip_kb(session: Session, trip: Trip) -> InlineKeyboardMarkup:
    rows = []
    if trip.announced_at_utc is None and announce_targets(session, trip):
        rows.append(_button("👋 Сказать им, что еду", f"trip_tell:{trip.id}"))
    rows.append(_button("📨 Билет для пересылки", f"trip_share:{trip.id}"))
    rows.append(_button("🗑 Отменить поездку", f"trip_del:{trip.id}"))
    rows.append(_button("⬅️ В меню", "st_back"))
    return _kb(rows)


def match_message(
    session: Session, viewer_id: int, theirs: Trip, first: date, last: date
) -> tuple[str, InlineKeyboardMarkup]:
    """Путешественнику viewer_id: друг едет туда же."""
    user = session.get(User, theirs.user_id)
    city = session.get(City, theirs.city_id)
    text = (
        f"🎯 Вы пересечётесь! {_name(session, viewer_id, user)} тоже едет: {city_label(session, city)}.\n"
        f"Вместе вы там {format_dates(first, last)}."
    )
    return text, _kb([_button("👋 Давай увидимся", f"trip_meet:{theirs.id}")])


def coming_message(
    session: Session, view: FriendView, city: City, first: date, last: date
) -> tuple[str, InlineKeyboardMarkup | None]:
    """Путешественнику: друг теперь живёт там, куда он едет."""
    text = (
        f"🎯 {display(view)} теперь там, куда ты едешь: {city_label(session, city)}.\n"
        f"Твоя поездка: {format_dates(first, last)}."
    )
    write = _write_button(view.user, view.name)
    return text, _kb([write]) if write else None


def prompt_message(
    session: Session, kind: str, trip: Trip
) -> tuple[str, InlineKeyboardMarkup]:
    """Напоминания: soon | arrival | return."""
    city = session.get(City, trip.city_id)
    if kind == "soon":
        text, _ = trip_report(session, trip)
        return f"🧳 Скоро в путь!\n\n{text}", _trip_kb(session, trip)
    if kind == "arrival":
        return (
            f"🛬 Ты уже на месте: {city_label(session, city)}?\n\n"
            "Одно нажатие, и друзья рядом узнают, что ты здесь.",
            _kb(
                [
                    _button("✅ Да, я здесь", f"trip_here:{trip.id}"),
                    _button("⏳ Ещё нет", f"trip_later:{trip.id}"),
                    _button("🗑 Поездка отменилась", f"trip_del_yes:{trip.id}"),
                ]
            ),
        )
    home = session.get(City, trip.home_city_id)
    return (
        f"🏠 Поездка закончилась. Ты снова дома: {city_label(session, home)}?",
        _kb(
            [
                _button("✅ Да, я дома", f"trip_home:{trip.id}"),
                _button(f"📍 Пока остаюсь: {city.name_ru}", f"trip_stay:{trip.id}"),
                _button("✈️ Я в другом городе", "set_city"),
            ]
        ),
    )


# --- Ввод поездки ---


@router.callback_query(F.data == "trip")
async def ask_trip(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(NewTrip.waiting)
    with SessionLocal() as session:
        rows = [
            _button(f"🎫 {_short(session, t)}", f"trip_show:{t.id}")
            for t in user_trips(session, callback.from_user.id)
        ]
    if callback.message is not None:
        text = f"{ASK_TRIP}\n\nТвои поездки:" if rows else ASK_TRIP
        await callback.message.answer(text, reply_markup=_kb([*rows, BACK_ROW]))
    await callback.answer()


def _short(session: Session, trip: Trip) -> str:
    city = session.get(City, trip.city_id)
    return f"{city.name_ru}, {format_dates(trip.date_from, trip.date_to)}"


@router.message(StateFilter(None, NewTrip.waiting), F.text, ~F.text.startswith("/"))
async def trip_typed(message: Message, state: FSMContext) -> None:
    if message.from_user is None:
        return
    user_id = message.from_user.id
    data = await state.get_data()
    in_dialog = await state.get_state() is not None
    with SessionLocal() as session:
        user = session.get(User, user_id)
        if user is None or user.deleted_at_utc is not None:
            await message.answer("Сначала нажми /start.")
            return
        parsed = parse_trip((message.text or "")[:200], local_today(session, user_id))
        about_trip = in_dialog or parsed.has_travel_word or parsed.date_from is not None
        cities, country = find_places(
            session, place_candidates(parsed.place_text), fuzzy=about_trip
        )
        if not about_trip and parsed.problem is None and not cities and country is None:
            await message.answer(
                f"Не понял 🙂 Если куда-то едешь, так и напиши: {EXAMPLE}. "
                "Остальное — кнопками:",
                reply_markup=MAIN_MENU_KB,
            )
            return
        first, last = parsed.date_from, parsed.date_to
        if first is None and data.get("first"):
            first = date.fromisoformat(data["first"])
            last = date.fromisoformat(data["last"]) if data.get("last") else None
        city_id = cities[0].id if len(cities) == 1 else None
        if not cities and country is None:
            city_id = data.get("city_id")
        choices = []
        if country is not None:
            choices = _country_choices(session, user_id, country)
        elif len(cities) > 1:
            choices = cities
        rows = [
            _button(label, f"trip_city:{c.id}")
            for c, label in zip(choices, city_labels(session, choices))
        ]
        country_name = country.name_ru if country else None

    await state.set_state(NewTrip.waiting)
    await state.set_data(
        {
            "city_id": city_id,
            "first": first.isoformat() if first else None,
            "last": last.isoformat() if last else None,
        }
    )
    if parsed.problem:
        await message.answer(PROBLEMS[parsed.problem])
        return
    if rows:
        text = (
            f"Страна понятна: {country_name}. А город? Нажми или напиши свой:"
            if country_name
            else "Уточни, какой именно город:"
        )
        await message.answer(text, reply_markup=_kb(rows))
        return
    await _advance(message, state, user_id)


def _country_choices(session: Session, user_id: int, country) -> list[City]:
    """Сначала города, где уже есть друзья, потом крупнейшие."""
    ids = [
        v.city_id
        for v in friends_in_country(session, user_id, country.name_ru)
        if v.city_id is not None
    ]
    ids += [c.id for c in biggest_cities(session, country.code, 5)]
    return [session.get(City, i) for i in list(dict.fromkeys(ids))[:6]]


async def _advance(message: Message, state: FSMContext, user_id: int) -> None:
    """Спросить только то, чего не хватает; когда всё есть — создать поездку."""
    data = await state.get_data()
    city_id = data.get("city_id")
    if city_id is None:
        if data.get("first"):
            await message.answer("Даты понял. А в какой город?")
        else:
            await message.answer(f"Не нашёл такого города. Попробуй так: {EXAMPLE}.")
        return
    with SessionLocal() as session:
        city = session.get(City, city_id)
        label = city_label(session, city)
        today = local_today(session, user_id)
    if not data.get("first"):
        saturday = today + timedelta(days=(5 - today.weekday()) % 7)
        next_saturday = saturday + timedelta(days=7)
        options = [
            (saturday, saturday + timedelta(days=1)),
            (next_saturday, next_saturday + timedelta(days=1)),
        ]
        rows = [
            _button(f"Выходные {format_dates(a, b)}", f"trip_when:{a}:{b}")
            for a, b in options
        ]
        await message.answer(
            f"📅 {label}. Когда? Напиши даты, например «3–7 января», или выбери:",
            reply_markup=_kb(rows),
        )
        return
    first = date.fromisoformat(data["first"])
    if not data.get("last"):
        rows = [
            _button(f"{text}: {format_dates(first, end)}", f"trip_when:{first}:{end}")
            for text, end in (
                ("Один день", first),
                ("Три дня", first + timedelta(days=2)),
                ("Неделя", first + timedelta(days=6)),
                ("Две недели", first + timedelta(days=13)),
            )
        ]
        await message.answer(
            f"📅 {label}, с {format_dates(first, first)}. Надолго? "
            "Выбери или напиши даты целиком, например «3–7 января»:",
            reply_markup=_kb(rows),
        )
        return
    await state.clear()
    await _create(message, user_id, city_id, first, date.fromisoformat(data["last"]))


@router.callback_query(F.data.startswith("trip_city:"))
async def city_chosen(callback: CallbackQuery, state: FSMContext) -> None:
    if await state.get_state() != NewTrip.waiting.state:
        await callback.answer("Этот вопрос уже неактуален.", show_alert=True)
        return
    await state.update_data(city_id=int(callback.data.split(":")[1]))
    await callback.answer()
    if callback.message is not None:
        await _advance(callback.message, state, callback.from_user.id)


@router.callback_query(F.data.startswith("trip_when:"))
async def dates_chosen(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    if await state.get_state() != NewTrip.waiting.state or not data.get("city_id"):
        await callback.answer("Этот вопрос уже неактуален.", show_alert=True)
        return
    _, first, last = callback.data.split(":")
    with SessionLocal() as session:
        today = local_today(session, callback.from_user.id)
    if check_dates(date.fromisoformat(first), date.fromisoformat(last), today):
        await callback.answer("Эти даты уже прошли, напиши новые.", show_alert=True)
        return
    await state.update_data(first=first, last=last)
    await callback.answer()
    if callback.message is not None:
        await _advance(callback.message, state, callback.from_user.id)


async def _create(
    message: Message, user_id: int, city_id: int, first: date, last: date
) -> None:
    with SessionLocal.begin() as session:
        trip, is_new = create_trip(
            session, user_id, session.get(City, city_id), first, last
        )
        if trip is not None and is_new:
            track(
                session, "trip_created", user_id, {"found": radar(session, trip).found}
            )
        trip_id = trip.id if trip is not None else None
    if trip_id is None:
        await message.answer(
            f"У тебя уже {MAX_TRIPS} поездок, больше не запомню. "
            "Отмени лишнюю: «✈️ Еду в город» в меню.",
            reply_markup=MAIN_MENU_KB,
        )
        return
    await _show(message, user_id, trip_id, confetti=is_new)


# --- Билет ---


def _ticket_args(session: Session, trip: Trip) -> tuple:
    city = session.get(City, trip.city_id)
    home = session.get(City, trip.home_city_id) if trip.home_city_id else None
    return (
        city.name_ru,
        city_label(session, city).rsplit(", ", 1)[1],
        trip.date_from,
        trip.date_to,
        home.name_ru if home else None,
        distance_between(home, city) if home else None,
    )


async def _picture(args: tuple) -> BufferedInputFile:
    """Рисуется в отдельном потоке и всегда после закрытия сессии БД."""
    return BufferedInputFile(
        await asyncio.to_thread(render_ticket, *args), "raskidalo.png"
    )


async def _show(
    message: Message, user_id: int, trip_id: int, confetti: bool = False
) -> None:
    with SessionLocal() as session:
        trip = own_trip(session, user_id, trip_id)
        if trip is None:
            await message.answer("Этой поездки уже нет.", reply_markup=MAIN_MENU_KB)
            return
        text, found = trip_report(session, trip)
        kb = _trip_kb(session, trip)
        ticket = _ticket_args(session, trip)
    picture = await _picture(ticket)
    fits = len(text) <= CAPTION_LIMIT
    params = {"caption": text, "reply_markup": kb} if fits else {}
    if confetti and found:
        try:
            await message.answer_photo(picture, message_effect_id=CONFETTI, **params)
        except TelegramBadRequest:
            # Эффект — украшение: без него ответ всё равно должен дойти.
            await message.answer_photo(picture, **params)
    else:
        await message.answer_photo(picture, **params)
    if not fits:
        await message.answer(text[:4096], reply_markup=kb)


@router.callback_query(F.data.startswith("trip_show:"))
async def show_trip(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await callback.answer()
    if callback.message is not None:
        await _show(callback.message, callback.from_user.id, _id(callback))


async def clean_ticket(
    bot: Bot, user_id: int, trip_id: int
) -> tuple[BufferedInputFile, str, str] | None:
    """Билет для пересылки: без имён друзей. (картинка, текст, личная ссылка)."""
    with SessionLocal.begin() as session:
        trip = own_trip(session, user_id, trip_id)
        if trip is None:
            return None
        token = get_or_create_token(session, user_id)
        track(session, "trip_shared", user_id)
        short = _short(session, trip)
        ticket = _ticket_args(session, trip)
    link = await create_start_link(bot, token)
    text = f"Еду: {short}. Кто из своих будет рядом? Жми ссылку, потом Start — сверимся."
    return await _picture(ticket), text, link


@router.callback_query(F.data.startswith("trip_share:"))
async def share_trip(callback: CallbackQuery) -> None:
    ticket = None
    if callback.message is not None:
        ticket = await clean_ticket(callback.bot, callback.from_user.id, _id(callback))
    if ticket is None:
        await callback.answer("Этой поездки уже нет.", show_alert=True)
        return
    await callback.answer()
    picture, text, link = ticket
    share_url = (
        f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(text, safe='')}"
    )
    await callback.message.answer_photo(picture, caption=f"{text}\n{link}")
    await callback.message.answer(
        "👆 Перешли этот билет в чат своих. Имён друзей на нём нет.",
        reply_markup=_kb(
            [[InlineKeyboardButton(text="📨 Отправить только текст", url=share_url)]]
        ),
    )


# --- Договориться о встрече ---


TELL_REFUSALS = {
    "gone": "Этой поездки уже нет.",
    "already": "Уже сказал 🙂",
    "nobody": "Сейчас там никого из своих не видно.",
}


def take_announcement(
    session: Session, user_id: int, trip_id: int
) -> tuple[str, list[tuple[int, str]], InlineKeyboardMarkup | None]:
    """«Сказать им, что еду»: (итог, [(кому, текст)], кнопки).

    Итог — ok или ключ TELL_REFUSALS. При ok поездка уже отмечена как
    объявленная, второй раз друзей не побеспокоим.
    """
    trip = own_trip(session, user_id, trip_id)
    if trip is None:
        return "gone", [], None
    if trip.announced_at_utc is not None:
        return "already", [], None
    targets = announce_targets(session, trip)
    if not targets:
        return "nobody", [], None
    trip.announced_at_utc = utcnow()
    me = session.get(User, user_id)
    city = session.get(City, trip.city_id)
    where = f"{city_label(session, city)}, {format_dates(trip.date_from, trip.date_to)}"
    messages = [
        (target, f"✈️ {_name(session, target, me)} едет к тебе: {where}.\n\nУвидитесь?")
        for target in targets
    ]
    kb = _kb([_button("👋 Давай увидимся", f"trip_meet:{trip.id}")])
    track(session, "trip_announced", user_id, {"count": len(targets)})
    return "ok", messages, kb


@router.callback_query(F.data.startswith("trip_tell:"))
async def tell_friends(callback: CallbackQuery) -> None:
    from src.jobs import notify  # jobs импортирует тексты отсюда

    user_id = callback.from_user.id
    with SessionLocal.begin() as session:
        result, messages, kb = take_announcement(session, user_id, _id(callback))
        if result == "ok":
            new_kb = _trip_kb(session, own_trip(session, user_id, _id(callback)))
    if result != "ok":
        await callback.answer(TELL_REFUSALS[result], show_alert=result != "already")
        return
    await callback.answer()
    sent = sum([await notify(callback.bot, target, text, kb) for target, text in messages])
    if callback.message is not None:
        try:
            await callback.message.edit_reply_markup(reply_markup=new_kb)
        except TelegramBadRequest:
            pass
        await callback.message.answer(
            f"👋 Сказал своим: {sent} из {len(messages)}. Кто захочет увидеться, "
            "ответит кнопкой, и я сразу передам."
        )


@router.callback_query(F.data.startswith("trip_meet:"))
async def want_to_meet(callback: CallbackQuery) -> None:
    from src.jobs import notify

    user_id = callback.from_user.id
    with SessionLocal.begin() as session:
        trip = session.get(Trip, _id(callback))
        friendship = get_friendship(session, user_id, trip.user_id) if trip else None
        me = session.get(User, user_id)
        if friendship is None or friendship.status != "mutual" or me is None:
            await callback.answer("Эта поездка уже неактуальна.", show_alert=True)
            return
        traveller = session.get(User, trip.user_id)
        traveller_id = trip.user_id
        text = f"👋 {_name(session, traveller_id, me)} хочет увидеться! Твоя поездка: {_short(session, trip)}."
        mine = _write_button(me, name_for(session, traveller_id, me))
        theirs = _write_button(traveller, name_for(session, user_id, traveller))
        name = _name(session, user_id, traveller)
        track(session, "trip_meet", user_id)
    await notify(callback.bot, traveller_id, text, _kb([mine]) if mine else None)
    await callback.answer("Передал!")
    if callback.message is not None:
        # Кнопка своё отработала: второй раз передавать не нужно.
        try:
            await callback.message.edit_reply_markup(
                reply_markup=_kb([theirs]) if theirs else None
            )
        except TelegramBadRequest:
            pass
        await callback.message.answer(f"👋 Передал: {name} знает, что ты за встречу.")


# --- Напоминания и отмена ---


@router.callback_query(F.data.startswith("trip_here:"))
async def arrived(callback: CallbackQuery) -> None:
    await _move(callback, home=False)


@router.callback_query(F.data.startswith("trip_home:"))
async def came_home(callback: CallbackQuery) -> None:
    await _move(callback, home=True)


async def _move(callback: CallbackQuery, home: bool) -> None:
    """Обновить город одной кнопкой: приехал или вернулся."""
    user_id = callback.from_user.id

    def destination(session):
        trip = own_trip(session, user_id, _id(callback))
        city_id = (trip.home_city_id if home else trip.city_id) if trip else None
        return trip, session.get(City, city_id) if city_id else None

    with SessionLocal() as session:
        _, city = destination(session)
        country_code = city.country_code if city else None
    prepare_move(user_id, country_code)
    with SessionLocal.begin() as session:
        trip, city = destination(session)
        if city is None:
            await callback.answer("Этот вопрос уже неактуален.", show_alert=True)
            return
        moved = set_location(session, user_id, city)
        track(session, "location_updated", user_id, {"moved": moved, "via": "trip"})
        if home:
            session.delete(trip)
        session.flush()
        text = f"✅ Отметил: {city_label(session, city)}."
        around = who_is_here(session, user_id, city)
        if around:
            text = f"{text}\n\n{around}"
    await _replace(callback, text)
    await callback.answer("Готово!")


@router.callback_query(F.data.startswith("trip_later:"))
async def not_yet(callback: CallbackQuery) -> None:
    await _replace(callback, "Хорошо. Когда доедешь, нажми «📍 Мой город».")
    await callback.answer()


@router.callback_query(F.data.startswith("trip_stay:"))
async def staying(callback: CallbackQuery) -> None:
    with SessionLocal.begin() as session:
        trip = own_trip(session, callback.from_user.id, _id(callback))
        if trip is not None:
            session.delete(trip)
    await _replace(callback, "📍 Понял, город не меняю.")
    await callback.answer()


# "trip_del_yes:" не начинается с "trip_del:", обработчики не конфликтуют.
@router.callback_query(F.data.startswith("trip_del:"))
async def confirm_cancel(callback: CallbackQuery) -> None:
    """Отменённую поездку не вернуть, поэтому переспрашиваем на том же месте."""
    trip_id = _id(callback)
    with SessionLocal() as session:
        exists = own_trip(session, callback.from_user.id, trip_id) is not None
    if not exists:
        await callback.answer("Этой поездки уже нет.", show_alert=True)
        return
    await callback.answer()
    await _swap_buttons(
        callback,
        _kb(
            [
                _button("🗑 Да, отменить поездку", f"trip_del_yes:{trip_id}"),
                _button("Оставить", f"trip_keep:{trip_id}"),
            ]
        ),
    )


@router.callback_query(F.data.startswith("trip_keep:"))
async def keep_trip(callback: CallbackQuery) -> None:
    with SessionLocal() as session:
        trip = own_trip(session, callback.from_user.id, _id(callback))
        kb = _trip_kb(session, trip) if trip is not None else None
    await callback.answer("Поездка в силе" if kb else "Этой поездки уже нет.")
    await _swap_buttons(callback, kb)


async def _swap_buttons(callback: CallbackQuery, kb: InlineKeyboardMarkup | None) -> None:
    if callback.message is None:
        return
    try:
        await callback.message.edit_reply_markup(reply_markup=kb)
    except TelegramBadRequest:
        pass


@router.callback_query(F.data.startswith("trip_del_yes:"))
async def cancel_trip(callback: CallbackQuery) -> None:
    with SessionLocal.begin() as session:
        trip = own_trip(session, callback.from_user.id, _id(callback))
        if trip is None:
            await callback.answer("Этой поездки уже нет.", show_alert=True)
            return
        text = f"🗑 Поездка отменена: {_short(session, trip)}."
        if trip.announced_at_utc is not None:
            text += " Друзьям об отмене я не пишу, лучше сказать им лично."
        session.delete(trip)
        track(session, "trip_cancelled", callback.from_user.id)
    await _replace(callback, text)
    await callback.answer()


def _id(callback: CallbackQuery) -> int:
    return int((callback.data or ":0").split(":")[1])


async def _replace(callback: CallbackQuery, text: str) -> None:
    """Заменить сообщение с кнопками; картинку или старое — новым сообщением."""
    message = callback.message
    if message is None:
        return
    try:
        if getattr(message, "photo", None):
            await message.edit_reply_markup(reply_markup=None)
        else:
            await message.edit_text(text, reply_markup=MAIN_MENU_KB)
            return
    except TelegramBadRequest:
        pass
    await message.answer(text, reply_markup=MAIN_MENU_KB)
