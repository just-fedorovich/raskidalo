"""Новинки: строка в меню, раздел «Что нового» и тихое сообщение (ADR-50)."""

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from sqlalchemy.orm import Session

from src.config.settings import WEBAPP_URL
from src.db.base import SessionLocal
from src.keyboards import BACK_ROW, NEWS_ROW, menu_row
from src.services import news
from src.services.analytics import track
from src.services.settings import get_settings

router = Router()

SITE_URL = "https://raskidalo.org/news"
LIST_SIZE = 4
OFF_ROW = menu_row(("🔕 Не присылать новости", "news_off"))


def _map_row(text: str, go: str = "") -> list[list[InlineKeyboardButton]]:
    if not WEBAPP_URL:
        return []
    url = f"{WEBAPP_URL}?go={go}" if go else WEBAPP_URL
    return [[InlineKeyboardButton(text=text, web_app=WebAppInfo(url=url))]]


def with_news(
    session: Session, user_id: int, text: str, kb: InlineKeyboardMarkup
) -> tuple[str, InlineKeyboardMarkup]:
    """Меню со строкой о новинке, если человек о ней ещё не знает."""
    item = news.current(session, user_id)
    if item is None:
        return text, kb
    news.mark_shown(session, user_id, item.key)
    rows = [menu_row(("🆕 Показать", "news")), *kb.inline_keyboard]
    return f"{text}\n\n🆕 {item.line}", InlineKeyboardMarkup(inline_keyboard=rows)


def news_screen(shown: list[news.News]) -> tuple[str, InlineKeyboardMarkup]:
    text = "\n\n".join(["🗞 Что нового", *(f"• {n.title}. {n.text}" for n in shown)])
    shortcut = any(n.key == "shortcut" for n in shown)
    return text, InlineKeyboardMarkup(
        inline_keyboard=[
            *(_map_row("📱 Поставить карту на экран", "shortcut") if shortcut else []),
            [InlineKeyboardButton(text="🌍 Все обновления с картинками", url=SITE_URL)],
            BACK_ROW,
        ]
    )


def letter_kb(has_friends: bool) -> InlineKeyboardMarkup:
    first = _map_row("🗺 Посмотреть, кто где") if has_friends else []
    return InlineKeyboardMarkup(
        inline_keyboard=[
            *(first or [menu_row(("👤 Выбрать своих", "add_friend"))]),
            NEWS_ROW,
            OFF_ROW,
        ]
    )


@router.callback_query(F.data == "news")
async def show_news(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    with SessionLocal.begin() as session:
        # Первой — та, о которой говорила строка в меню: она могла уже
        # выпасть из свежих, если с тех пор вышло несколько обновлений.
        item = news.current(session, user_id)
        first = [item] if item else []
        shown = [*first, *(n for n in news.NEWS if n not in first)][:LIST_SIZE]
        for item in shown:
            if item.line:
                news.mark_opened(session, user_id, item.key)
    text, kb = news_screen(shown)
    from src.handlers.menu import show_screen  # menu сам берёт отсюда with_news

    await show_screen(callback, text, kb)
    await callback.answer()


@router.callback_query(F.data == "news_off")
async def news_off(callback: CallbackQuery) -> None:
    with SessionLocal.begin() as session:
        get_settings(session, callback.from_user.id).send_news = False
        track(session, "settings_changed", callback.from_user.id, {"field": "send_news"})
    if callback.message is not None:
        try:
            # Остальные кнопки остаются, пропадает только эта.
            rows = [r for r in callback.message.reply_markup.inline_keyboard if r != OFF_ROW]
            await callback.message.edit_reply_markup(
                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows)
            )
        except (TelegramAPIError, AttributeError):
            pass  # сообщение слишком старое, настройка уже сохранена
    await callback.answer("Больше не пришлю. Вернуть можно в «⚙️ Настройки».", show_alert=True)
