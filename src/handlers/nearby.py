"""Тексты и кнопки петли возврата (Этап 10)."""

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.orm import Session

from src.db.base import SessionLocal
from src.db.models import City, Country, User
from src.keyboards import MAIN_MENU_KB
from src.services.analytics import track
from src.services.cities import city_label
from src.services.locations import confirm_location
from src.services.names import name_link
from src.services.nearby import pending_recipients
from src.services.settings import get_settings
from src.services.trip_parse import format_dates
from src.services.trips import radar, user_trips, visible_part
from src.services.viewing import (
    FriendView,
    friends_in_city,
    friends_in_country,
    my_city,
    view_user,
)

router = Router()


def with_username(name: str, username: str | None) -> str:
    return f"{name} (@{username})" if username and username != name else name


def display(view: FriendView) -> str:
    return with_username(view.name, view.user.username)


def _seen_line(name: str, view: FriendView, with_city: bool) -> str:
    place = f", {view.city_name}" if with_city and view.city_name else ""
    return f"• {name}{place} — ⏱ обновлено {view.updated_ago}"


def friend_line(view: FriendView, with_city: bool = False) -> str:
    return _seen_line(display(view), view, with_city)


def friend_line_html(view: FriendView, with_city: bool = False) -> str:
    """То же для HTML-сообщения: имя открывает профиль."""
    return _seen_line(name_link(view.name, view.user), view, with_city)


def arrival_message(
    session: Session, view: FriendView, city: City
) -> tuple[str, InlineKeyboardMarkup]:
    """«Вася теперь в твоём городе» — для друзей в том же городе."""
    text = (
        f"🎉 {display(view)} теперь в одном городе с тобой: "
        f"{city_label(session, city)}.\n\nСамое время увидеться."
    )
    buttons = []
    if view.user.username:
        # Без @username ссылку на чат Telegram может не открыть.
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"👋 Написать: {view.name}",
                    url=f"https://t.me/{view.user.username}",
                )
            ]
        )
    buttons.append([InlineKeyboardButton(text="📍 Я уже не здесь", callback_data="set_city")])
    return text, InlineKeyboardMarkup(inline_keyboard=buttons)


def check_message(session: Session, city: City) -> tuple[str, InlineKeyboardMarkup]:
    """«Ты всё ещё в X?» — ответ одной кнопкой."""
    text = (
        f"📍 Ты всё ещё здесь: {city_label(session, city)}?\n\n"
        "Одно нажатие — и твой город снова свежий."
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Да, я здесь", callback_data=f"still_here:{city.id}")],
            [InlineKeyboardButton(text="✈️ Нет, я в другом городе", callback_data="set_city")],
            [InlineKeyboardButton(text="🔕 Больше не спрашивать", callback_data="check_off")],
        ]
    )
    return text, kb


def district_message(
    session: Session, district: City, city: City
) -> tuple[str, InlineKeyboardMarkup]:
    """Город исправил сам бот (ADR-47): человек должен об этом знать."""
    text = (
        f"🛠 Исправил твой город: теперь это {city_label(session, city)}.\n\n"
        f"Раньше было записано «{district.name_ru}». Это район, а я по ошибке "
        "считал его отдельным городом. Если ты сейчас в другом месте, "
        "нажми «📍 Мой город»."
    )
    return text, MAIN_MENU_KB


def who_is_here(session: Session, user_id: int, city: City) -> str | None:
    """Кто из друзей рядом — сразу после выбора или подтверждения города."""
    views = friends_in_city(session, user_id, city)
    if views:
        lines = [f"🎉 Здесь уже есть свои — {len(views)}:"]
        lines += [friend_line(v) for v in views]
        if pending_recipients(session, user_id):
            lines.append("")
            lines.append(
                "Минут через пять сообщу друзьям в этом городе, что ты здесь. "
                "Не хочешь — включи невидимку в «⚙️ Настройки»."
            )
        return "\n".join(lines)
    country = session.get(Country, city.country_code)
    views = friends_in_country(session, user_id, country.name_ru) if country else []
    if not views:
        return None
    lines = [f"В этом городе своих пока не видно, зато есть рядом. {country.name_ru}:"]
    lines += [friend_line(v, with_city=True) for v in views]
    return "\n".join(lines)


def new_friend_line(session: Session, viewer_id: int, friend_id: int) -> str:
    """Строки для сообщения о новой дружбе: где друг и пересечётесь ли вы."""
    return _friend_place(session, viewer_id, friend_id) + _friend_trip(
        session, viewer_id, friend_id
    )


def _friend_trip(session: Session, viewer_id: int, friend_id: int) -> str:
    """Поездка одного из двоих, в которой они могут увидеться (Этап 12)."""
    for trip in user_trips(session, viewer_id):
        found = radar(session, trip)
        if any(
            m.user.telegram_id == friend_id for m in (*found.crossing, *found.here)
        ):
            city = session.get(City, trip.city_id)
            dates = format_dates(trip.date_from, trip.date_to)
            return f"\n🎯 Вы пересечётесь в твоей поездке: {city.name_ru}, {dates}."
    mine = my_city(session, viewer_id)
    if mine is not None and visible_part(session, friend_id) == "city":
        for trip in user_trips(session, friend_id):
            if trip.city_id == mine.id:
                dates = format_dates(trip.date_from, trip.date_to)
                return f"\n🎯 Скоро в твоём городе: {dates}."
    return ""


def _friend_place(session: Session, viewer_id: int, friend_id: int) -> str:
    friend = session.get(User, friend_id)
    if friend is None:
        return ""
    view = view_user(session, friend, viewer_id)
    if view.country_name is None:
        return ""
    mine = my_city(session, viewer_id)
    name = view.name
    if view.city_id is None:
        return f"\n📍 {name} сейчас: {view.country_name}."
    place = f"{view.city_name}, {view.country_name}"
    if mine is not None and mine.id == view.city_id:
        return f"\n🎉 Вы в одном городе: {place}!"
    return f"\n📍 {name} сейчас: {place}."


@router.callback_query(F.data.startswith("still_here:"))
async def still_here(callback: CallbackQuery) -> None:
    city_id = int((callback.data or "still_here:0").split(":", 1)[1])
    with SessionLocal.begin() as session:
        city = confirm_location(session, callback.from_user.id, city_id)
        if city is not None:
            track(session, "location_confirmed", callback.from_user.id)
            text = f"✅ Отметил: {city_label(session, city)}."
            nearby = who_is_here(session, callback.from_user.id, city)
            if nearby:
                text = f"{text}\n\n{nearby}"
    if city is None:
        await callback.answer("Этот вопрос уже неактуален.", show_alert=True)
        return
    await _replace(callback, text)
    await callback.answer("Спасибо!")


@router.callback_query(F.data == "check_off")
async def check_off(callback: CallbackQuery) -> None:
    with SessionLocal.begin() as session:
        get_settings(session, callback.from_user.id).ask_city = False
        track(session, "settings_changed", callback.from_user.id, {"field": "ask_city"})
    await _replace(callback, "🔕 Больше не спрошу. Вернуть вопрос можно в «⚙️ Настройки».")
    await callback.answer()


async def _replace(callback: CallbackQuery, text: str) -> None:
    """Заменить вопрос ответом; слишком старое сообщение — прислать новое."""
    if callback.message is None:
        return
    try:
        await callback.message.edit_text(text, reply_markup=MAIN_MENU_KB)
    except Exception:
        await callback.message.answer(text, reply_markup=MAIN_MENU_KB)
