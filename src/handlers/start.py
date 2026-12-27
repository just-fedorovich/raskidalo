from aiogram import Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from src.db.base import SessionLocal
from src.db.models import Location
from src.handlers.faq import send_faq
from src.handlers.invites import OPENED_LINES, notify_inviter
from src.handlers.location import start_city_step
from src.handlers.menu import WHAT_NEXT, next_step
from src.handlers.news import with_news
from src.handlers.rolls import show_roll
from src.keyboards import MAIN_MENU_KB
from src.services.analytics import track
from src.services.cities import city_label
from src.services.clock import time_ago
from src.services.invites import find_inviter, open_invite
from src.services.rolls import is_payload
from src.services.sources import origin, read_label
from src.services.users import register_user
from src.services.viewing import my_city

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
            session, tg_user.id, tg_user.first_name, tg_user.username, tg_user.last_name
        )
        label = read_label(token)
        if label and find_inviter(session, token) is None:
            token = ""  # метка поста, а не личная ссылка с таким же началом
        else:
            label = None
        # «Задать вопрос» на сайте: метка src_site_faq или src_news_faq.
        faq = label is not None and label.split("_")[-1] == "faq"
        if token:
            # Пользователь должен попасть в БД раньше заявки (FK).
            session.flush()
            result, inviter_id = open_invite(session, tg_user.id, token)
        if is_new:
            track(
                session, "user_registered", tg_user.id, origin(label, bool(roll), result)
            )
        city = my_city(session, tg_user.id)
        if city is not None:
            location = session.get(Location, tg_user.id)
            city_line = (
                f"Твой город: {city_label(session, city)}, "
                f"обновлено {time_ago(location.updated_at_utc)}."
            )
            step, kb = next_step(session, tg_user.id)

    opened = [OPENED_LINES[result]] if result is not None else []
    if city is None:
        name = tg_user.first_name or "друг"
        hello = (
            f"Привет, {name}! Это Раскидало: показываю, в каких городах сейчас "
            "твои друзья, и подсказываю, с кем пересечься в поездке."
            if is_new
            else "С возвращением! Осталось указать город."
        )
        if roll or faq:
            # Список или ответы — до вопроса, чтобы вопрос остался последним.
            if is_new:
                await message.answer(hello)
            if roll:
                await show_roll(message.bot, tg_user.id, roll, menu=False)
            else:
                await send_faq(message)
            await start_city_step(message, state)
        else:
            # Позвал друг: на картинке не «привет», а «тебя уже ждут».
            picture = "invited" if result in ("sent", "already_pending") else "hello"
            await start_city_step(message, state, [hello, *opened], picture)
    elif roll:  # знакомому хватит списка отметившихся
        await show_roll(message.bot, tg_user.id, roll)
    elif faq:
        await send_faq(message)
    else:
        if kb is MAIN_MENU_KB and step == WHAT_NEXT:
            step = "Едешь куда-то? Так и напиши: «лечу в Тбилиси 3–7 января»."
            with SessionLocal.begin() as session:
                step, kb = with_news(session, tg_user.id, step, kb)
        parts = [f"С возвращением! {city_line}", *opened, step]
        await message.answer("\n\n".join(parts), reply_markup=kb)
    if result is not None:
        await notify_inviter(message.bot, result, inviter_id, tg_user)
