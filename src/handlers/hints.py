"""Подсказка «из вашего чата здесь ещё…» под «Друзьями» (ADR-46)."""

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.types import CallbackQuery

from src.db.base import SessionLocal
from src.db.models import User
from src.handlers.friends import _display, request_people
from src.handlers.hint_view import hint_message
from src.handlers.rolls import VIA
from src.services import hints, rolls
from src.services.analytics import track

router = Router()

ANSWERS = {
    "sent": "Заявка ушла",
    "auto_mutual": "Вы теперь друзья",
    "already_pending": "Заявка уже отправлена",
    "already_mutual": "Вы уже друзья",
    "limit": "На сегодня заявок хватит, продолжи завтра",
}


async def show_hint(bot: Bot, user_id: int) -> None:
    """Вызывается после экрана «Друзья»: человек уже в чате, звук не нужен."""
    with SessionLocal.begin() as session:
        people = hints.candidates(session, user_id)
        if not people:
            return
        text, kb = hint_message(people)
        track(session, "friend_hint_shown", user_id, {"people": len(people)})
    await bot.send_message(user_id, text, reply_markup=kb, disable_notification=True)


@router.callback_query(F.data.startswith("hint_add:"))
async def add_from_hint(callback: CallbackQuery) -> None:
    me, target_id = callback.from_user.id, int((callback.data or "").split(":", 1)[1])
    with SessionLocal() as session:
        target = session.get(User, target_id)
        allowed = (
            target is not None
            and target.deleted_at_utc is None
            and target_id in rolls.neighbours(session, me)
        )
        name = _display(target.first_name, target.username) if allowed else ""
    if not allowed:
        await callback.answer("Отметка устарела. Нажми «Я тут» в чате ещё раз.", show_alert=True)
        return
    results = await request_people(
        callback.bot, callback.from_user, {target_id: name}, VIA, by_mark=True
    )
    await callback.answer(ANSWERS.get(results[target_id], "Не получилось"))
    with SessionLocal.begin() as session:
        if results[target_id] in ("sent", "auto_mutual"):
            track(session, "friend_hint_added", me)
        people = hints.candidates(session, me)
        text, kb = hint_message(people) if people else ("Готово, здесь все добавлены.", None)
    if callback.message is not None:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except TelegramAPIError:
            pass  # список не изменился или сообщение слишком старое


@router.callback_query(F.data == "hint_hide")
async def hide_hint(callback: CallbackQuery) -> None:
    with SessionLocal.begin() as session:
        hints.hide(session, callback.from_user.id)
        track(session, "friend_hint_hidden", callback.from_user.id)
    await callback.answer("Скрыл. Вернусь, когда отметится кто-то новый.")
    if callback.message is not None:
        try:
            await callback.message.delete()
        except TelegramAPIError:
            pass  # сообщение слишком старое
