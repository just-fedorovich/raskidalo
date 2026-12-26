from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from src.db.base import SessionLocal
from src.handlers.menu import show_screen
from src.keyboards import AUTHOR_ROW, BACK_ROW, MAIN_MENU_KB, STATS_ROWS, is_author
from src.services.analytics import track
from src.services.settings import get_see, get_settings, set_see

router = Router()

SEE_LABELS = {"city": "страну и город", "country": "только страну", "none": "ничего"}
NEXT_SEE = {"city": "country", "country": "none", "none": "city"}


def _on(value: bool) -> str:
    return "вкл" if value else "выкл"


def _menu(settings, user) -> tuple[str, InlineKeyboardMarkup]:
    see = SEE_LABELS[get_see(settings)]
    now = "ничего, включена невидимка" if settings.invisible_mode else see
    text = (
        "⚙️ Настройки\n\n"
        f"Сейчас взаимные друзья видят: {now}. "
        "Остальные не видят ничего, а точного адреса не знаю даже я.\n\n"
        "Нажми на пункт, чтобы переключить."
    )
    rows = (
        (f"👀 Друзья видят: {see}", "st_see"),
        (f"🕶 Невидимка: {_on(settings.invisible_mode)}", "st_invis"),
        (f"🔔 Сообщать, если друг рядом: {_on(settings.notify_nearby)}", "st_nearby"),
        (f"🗓 Раз в месяц спрашивать город: {_on(settings.ask_city)}", "st_ask"),
        (f"🔎 Меня можно найти: {'да' if settings.findable else 'нет'}", "st_find"),
        (f"🖼 Показывать моё фото: {'да' if settings.show_photo else 'нет'}", "st_photo"),
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            *([InlineKeyboardButton(text=t, callback_data=d)] for t, d in rows),
            *(STATS_ROWS if is_author(user) else []),
            AUTHOR_ROW,
            BACK_ROW,
        ]
    )
    return text, kb


@router.callback_query(F.data == "settings")
async def show_settings(callback: CallbackQuery) -> None:
    with SessionLocal.begin() as session:
        text, kb = _menu(get_settings(session, callback.from_user.id), callback.from_user)
    await show_screen(callback, text, kb)
    await callback.answer()


async def _switch(callback: CallbackQuery, field: str) -> None:
    with SessionLocal.begin() as session:
        settings = get_settings(session, callback.from_user.id)
        if field == "granularity":
            set_see(settings, NEXT_SEE[get_see(settings)])
        else:
            setattr(settings, field, not getattr(settings, field))
        track(session, "settings_changed", callback.from_user.id, {"field": field})
        text, kb = _menu(settings, callback.from_user)
    if callback.message is not None:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except Exception:
            # Сообщение слишком старое для редактирования — шлём новое.
            await callback.message.answer(text, reply_markup=kb)
    await callback.answer("Сохранено ✅")


# st_level и st_gran — из старых сообщений: там это были две кнопки.
@router.callback_query(F.data.in_({"st_see", "st_level", "st_gran"}))
async def switch_see(callback: CallbackQuery) -> None:
    await _switch(callback, "granularity")


@router.callback_query(F.data == "st_invis")
async def switch_invisible(callback: CallbackQuery) -> None:
    await _switch(callback, "invisible_mode")


@router.callback_query(F.data == "st_nearby")
async def switch_nearby(callback: CallbackQuery) -> None:
    await _switch(callback, "notify_nearby")


@router.callback_query(F.data == "st_ask")
async def switch_ask(callback: CallbackQuery) -> None:
    await _switch(callback, "ask_city")


@router.callback_query(F.data == "st_find")
async def switch_findable(callback: CallbackQuery) -> None:
    await _switch(callback, "findable")


@router.callback_query(F.data == "st_photo")
async def switch_photo(callback: CallbackQuery) -> None:
    await _switch(callback, "show_photo")


@router.callback_query(F.data == "st_back")
async def back_to_menu(callback: CallbackQuery) -> None:
    """«В меню» под билетом: сам билет остаётся в чате."""
    if callback.message is not None:
        await callback.message.answer("Что дальше?", reply_markup=MAIN_MENU_KB)
    await callback.answer()
