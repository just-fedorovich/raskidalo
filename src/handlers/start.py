from aiogram import Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from src.db.base import SessionLocal
from src.db.models import City, Location
from src.handlers.invites import OPENED_LINES, notify_inviter
from src.handlers.rolls import show_roll
from src.keyboards import MAIN_MENU_KB, NEW_USER_KB
from src.services.analytics import track
from src.services.cities import city_label
from src.services.clock import time_ago
from src.services.invites import open_invite
from src.services.rolls import is_payload
from src.services.users import register_user

router = Router()


@router.message(CommandStart())
async def cmd_start(
    message: Message, command: CommandObject, state: FSMContext
) -> None:
    tg_user = message.from_user
    if tg_user is None:
        return
    # /start всегда выводит из режима ввода (@username, город, поиск).
    await state.clear()

    token = (command.args or "").strip()
    roll = token if is_payload(token) else None
    if roll:
        token = ""
    result = None
    inviter_id = None
    with SessionLocal.begin() as session:
        is_new = register_user(
            session, tg_user.id, tg_user.first_name, tg_user.username
        )
        if is_new:
            track(session, "user_registered", tg_user.id)
        if token:
            # Пользователь должен попасть в БД раньше заявки (FK).
            session.flush()
            result, inviter_id = open_invite(session, tg_user.id, token)
        city_line = "Город пока не указан."
        location = session.get(Location, tg_user.id)
        if location is not None:
            city = session.get(City, location.city_id)
            if city is not None:
                city_line = (
                    f"Твой город: {city_label(session, city)}, "
                    f"обновлено {time_ago(location.updated_at_utc)}."
                )

    if is_new:
        name = tg_user.first_name or "друг"
        text = (
            f"Привет, {name}! Это Раскидало — я показываю, в каких городах "
            "сейчас твои друзья, и подсказываю, с кем пересечься в поездке. "
            "Чтобы начать, укажи свой текущий город."
        )
        kb = NEW_USER_KB
    else:
        text = (
            f"С возвращением! {city_line}\n\n"
            "Едешь куда-то? Так и напиши: «лечу в Тбилиси 3–7 января»."
        )
        kb = MAIN_MENU_KB
    if result is not None:
        text = f"{text}\n\n{OPENED_LINES[result]}"
    if is_new or not roll:  # знакомому хватит списка отметившихся
        await message.answer(text, reply_markup=kb)
    if roll:
        await show_roll(message.bot, tg_user.id, roll)
    if result is not None:
        await notify_inviter(message.bot, result, inviter_id, tg_user)
