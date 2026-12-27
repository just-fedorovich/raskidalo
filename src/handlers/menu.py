"""Меню, помощь и «следующий шаг» новичка (Этап 16)."""

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from sqlalchemy.orm import Session

from src.db.base import SessionLocal
from src.db.models import User
from src.handlers.news import with_news
from src.keyboards import ADD_KB, HELP_KB, MAIN_MENU_KB
from src.services.friends import friend_ids, incoming_requests, outgoing_count

router = Router()
router.message.filter(F.chat.type == "private")

WHAT_NEXT = "Что дальше?"
ADD_TEXT = (
    "📨 Как позвать своих?\n\n"
    "• Отправить ссылку: подойдёт всем, даже тем, кого в боте ещё нет.\n"
    "• Выбрать из Telegram: если друг уже в боте.\n"
    "• Кто из чата: перекличка в общем чате, сразу для всей компании."
)
HELP_TEXT = (
    "Раскидало показывает, в каких городах сейчас твои друзья.\n\n"
    "👥 Друзья: кто где, заявки, поиск по городу.\n"
    "📨 Позвать друга: ссылка, выбор из Telegram или перекличка в чате.\n"
    "✈️ Еду в город: с кем пересечься. Можно просто написать «лечу в Тбилиси 3–7 января».\n"
    "📍 Мой город: сменить, когда переехал.\n"
    "⚙️ Настройки: что видят друзья и какие уведомления приходят.\n\n"
    "📱 Карту можно поставить на экран телефона: открой её, нажми на настройки справа вверху "
    "и выбери «Ярлык на экран телефона».\n\n"
    "Город видят только взаимные друзья. Точного адреса я не знаю.\n\n"
    "/menu — открыть меню, /deleteme — удалить аккаунт."
)


def next_step(session: Session, user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    """Что предложить человеку, у которого город уже указан."""
    waiting = len(incoming_requests(session, user_id))
    if waiting:
        return (
            f"📨 Заявок в друзья: {waiting}. Ответить можно в «👥 Друзья».",
            MAIN_MENU_KB,
        )
    if friend_ids(session, user_id):
        return WHAT_NEXT, MAIN_MENU_KB
    if outgoing_count(session, user_id):
        return (
            "Шаг 2 из 2. Заявка другу уже ушла, ждём ответа. "
            "А пока позови ещё двух-трёх своих: чем больше друзей, тем полезнее карта.",
            ADD_KB,
        )
    return (
        "Шаг 2 из 2. Позови двух-трёх своих. Без друзей здесь пусто, "
        "а с ними сразу видно, кто где.\n\n"
        "Проще всего отправить ссылку: друг нажмёт Start, а ты подтвердишь заявку.",
        ADD_KB,
    )


@router.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    with SessionLocal.begin() as session:
        user = session.get(User, message.from_user.id) if message.from_user else None
        known = user is not None and user.deleted_at_utc is None
        if known:
            text, kb = with_news(session, user.telegram_id, WHAT_NEXT, MAIN_MENU_KB)
    if not known:
        await message.answer("Сначала нажми /start.")
        return
    await message.answer(text, reply_markup=kb)


@router.message(Command("help"))
async def cmd_help(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer(HELP_TEXT, reply_markup=HELP_KB)


@router.callback_query(F.data == "menu")
async def back_to_menu(callback: CallbackQuery, state: FSMContext) -> None:
    """«В меню» с экранов меню: на том же месте, без нового сообщения."""
    await state.clear()
    with SessionLocal.begin() as session:
        text, kb = with_news(session, callback.from_user.id, WHAT_NEXT, MAIN_MENU_KB)
    if callback.message is not None:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except TelegramBadRequest:
            await callback.message.answer(text, reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "add")
async def show_add(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if callback.message is not None:
        await callback.message.answer(ADD_TEXT, reply_markup=ADD_KB)
    await callback.answer()
