"""Статистика для автора и отметка о блокировке бота (Этап 17)."""

import asyncio

from aiogram import F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.filters import Command
from aiogram.types import (
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)

from src.config.settings import WEBAPP_URL
from src.db.base import SessionLocal
from src.db.models import User
from src.keyboards import is_author
from src.services.analytics import track
from src.services.clock import utcnow
from src.services.metrics import collect

router = Router()

STATS_KB = (
    InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📊 Открыть графики",
                    web_app=WebAppInfo(url=f"{WEBAPP_URL}/stats.html"),
                )
            ]
        ]
    )
    if WEBAPP_URL
    else None
)


def _collect() -> dict:
    with SessionLocal() as session:
        return collect(session, utcnow())


def summary(data: dict) -> str:
    now, funnel, friends = data["now"], data["funnel"], data["friends"]
    average = str(friends["average"]).replace(".", ",")
    return (
        "📊 Раскидало сейчас, без тебя\n\n"
        f"Людей: {now['people']}, за 7 дней пришло {now['new_week']}\n"
        f"Заходили за 7 дней: {now['active_week']}, за 30 дней: {now['active_month']}\n"
        f"Указали город: {funnel['city']} из {funnel['came']}\n"
        f"Друзей в среднем: {average}\n"
        f"Живых кругов: {now['circles']} (2+ друга и заходили за 30 дней)\n"
        f"Позвали кого-то сами: {now['inviters']}\n"
        f"Удалились: {now['deleted']}, заблокировали бота: {now['blocked']}"
    )


# Остальным команда не отвечает: для них её нет.
@router.message(Command("stats"), F.chat.type == "private", F.from_user.func(is_author))
async def cmd_stats(message: Message) -> None:
    data = await asyncio.to_thread(_collect)
    await message.answer(summary(data), reply_markup=STATS_KB)


@router.my_chat_member(F.chat.type == "private")
async def bot_blocked(event: ChatMemberUpdated) -> None:
    blocked = event.new_chat_member.status == ChatMemberStatus.KICKED
    with SessionLocal.begin() as session:
        user = session.get(User, event.from_user.id)
        if user is not None and user.deleted_at_utc is None:
            track(session, "bot_blocked" if blocked else "bot_unblocked", user.telegram_id)
