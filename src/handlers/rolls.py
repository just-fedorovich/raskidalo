"""Перекличка в чате: «Я тут» -> кто из этого чата уже в Раскидало (Этап 14)."""

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from aiogram.utils.deep_linking import create_start_link, create_startgroup_link

from src.db.base import SessionLocal
from src.db.models import User
from src.handlers.friends import _display, request_people
from src.keyboards import BACK_ROW, MAIN_MENU_KB
from src.services import rolls
from src.services.analytics import track
from src.services.friends import get_friendship

VIA = "chat"
MAX_BUTTONS = 20

ROLL_TEXT = (
    "Нас всех раскидало. Кто из нас сейчас где?\n\n"
    "Нажми «Я тут», и я покажу, кто из этого чата уже отметился. "
    "Города здесь не появятся: их видят только взаимные друзья, "
    "в личном чате со мной."
)
ROLL_KB = InlineKeyboardMarkup(
    inline_keyboard=[[InlineKeyboardButton(text="✋ Я тут", callback_data="roll_in")]]
)

router = Router()

# Группы. Подключается первым и забирает все их сообщения: остальной бот
# отвечает только в личном чате, иначе он показал бы чужим город.
group_router = Router()
group_router.message.filter(F.chat.type.in_({"group", "supergroup"}))


@group_router.message(CommandStart())
async def start_roll(message: Message) -> None:
    try:
        await message.answer(ROLL_TEXT, reply_markup=ROLL_KB)
    except TelegramAPIError:
        return  # в этом чате боту нельзя писать
    if message.from_user is not None:
        with SessionLocal.begin() as session:
            track(session, "roll_posted", message.from_user.id)


@group_router.message(F.migrate_to_chat_id)
async def chat_moved(message: Message) -> None:
    with SessionLocal.begin() as session:
        rolls.move_chat(session, message.chat.id, message.migrate_to_chat_id)


@group_router.message()
async def ignore_group_message(message: Message) -> None:
    """Переписку чата бот не читает."""


@router.callback_query(F.data == "roll")
async def offer_roll(callback: CallbackQuery) -> None:
    if callback.message is not None:
        link = await create_startgroup_link(callback.bot, "roll")
        await callback.message.answer(
            "👥 Добавь меня в чат, где сидят свои. Я напишу там одно сообщение "
            "с кнопкой «Я тут». Кто нажмёт, увидит остальных отметившихся "
            "и сможет добавить их в друзья.\n\n"
            "Список участников я не собираю и переписку не читаю.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="👥 Выбрать чат", url=link)], BACK_ROW]
            ),
        )
    await callback.answer()


@router.callback_query(F.data == "roll_in")
async def roll_pressed(callback: CallbackQuery) -> None:
    """Кнопку в чате видят только его участники, поэтому нажатие — пропуск."""
    if callback.message is None:
        await callback.answer()
        return
    payload = rolls.make_payload(callback.message.chat.id, callback.from_user.id)
    await callback.answer(url=await create_start_link(callback.bot, payload))


def _roll_view(session, key: str, user_id: int) -> tuple[str, InlineKeyboardMarkup]:
    people = rolls.others(session, key, user_id)
    if not people:
        return (
            "✋ Отметил тебя, ты здесь пока первый человек. Остальные увидят "
            "тебя, когда отметятся, и смогут добавить в друзья.",
            MAIN_MENU_KB,
        )
    lines = [f"✋ Отметил тебя. Из этого чата уже здесь: {len(people)}."]
    new = []
    for person in people:
        link = get_friendship(session, user_id, person.telegram_id)
        note = ""
        if link is None or (link.status == "pending" and link.direction == "in"):
            new.append(person)
        elif link.status == "mutual":
            note = " — уже друзья"
        elif link.direction == "out":
            note = " — ждём ответа"
        if len(lines) <= 50:
            lines.append(f"• {_display(person.first_name, person.username)}{note}")
    if len(people) > 50:
        lines.append(f"…и ещё {len(people) - 50}")
    if not new:
        return "\n".join(lines), MAIN_MENU_KB
    lines += ["", "Добавь своих. Города увидите, когда человек подтвердит дружбу."]
    buttons = [
        [
            InlineKeyboardButton(
                text=f"➕ {_display(p.first_name, p.username)}"[:60],
                callback_data=f"roll_add:{p.telegram_id}:{key}",
            )
        ]
        for p in new[:MAX_BUTTONS]
    ]
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


async def show_roll(bot: Bot, user_id: int, payload: str, menu: bool = True) -> None:
    """Человек пришёл из чата по кнопке «Я тут». Он уже зарегистрирован."""
    with SessionLocal.begin() as session:
        key = rolls.read_payload(payload, user_id)
        if key is None:
            text, kb = "Эта кнопка устарела. Нажми «Я тут» в чате ещё раз.", MAIN_MENU_KB
        else:
            rolls.mark(session, key, user_id)
            session.flush()
            track(session, "roll_marked", user_id)
            text, kb = _roll_view(session, key, user_id)
    if not menu and kb is MAIN_MENU_KB:
        kb = None
    await bot.send_message(user_id, text, reply_markup=kb)


@router.callback_query(F.data.startswith("roll_add:"))
async def add_from_roll(callback: CallbackQuery) -> None:
    _, raw_id, key = (callback.data or "").split(":", 2)
    me, target_id = callback.from_user.id, int(raw_id)
    with SessionLocal() as session:
        target = session.get(User, target_id)
        allowed = (
            target is not None
            and rolls.is_marked(session, key, me)
            and rolls.is_marked(session, key, target_id)
        )
        name = _display(target.first_name, target.username) if allowed else ""
    if not allowed:
        await callback.answer("Отметка устарела. Нажми «Я тут» в чате ещё раз.", show_alert=True)
        return
    results = await request_people(
        callback.bot, callback.from_user, {target_id: name}, VIA, by_mark=True
    )
    answers = {
        "sent": "Заявка ушла",
        "auto_mutual": "Вы теперь друзья",
        "already_pending": "Заявка уже отправлена",
        "already_mutual": "Вы уже друзья",
        "limit": "На сегодня заявок хватит, продолжи завтра",
    }
    await callback.answer(answers.get(results[target_id], "Не получилось"))
    with SessionLocal() as session:
        text, kb = _roll_view(session, key, me)
    if callback.message is not None:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except TelegramAPIError:
            pass  # список не изменился или сообщение слишком старое
