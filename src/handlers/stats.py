"""Отметка о блокировке бота для статистики автора (Этап 17)."""

from aiogram import F, Router
from aiogram.enums import ChatMemberStatus
from aiogram.types import ChatMemberUpdated

from src.db.base import SessionLocal
from src.db.models import User
from src.services.analytics import track

router = Router()


@router.my_chat_member(F.chat.type == "private")
async def bot_blocked(event: ChatMemberUpdated) -> None:
    blocked = event.new_chat_member.status == ChatMemberStatus.KICKED
    with SessionLocal.begin() as session:
        user = session.get(User, event.from_user.id)
        if user is not None and user.deleted_at_utc is None:
            track(session, "bot_blocked" if blocked else "bot_unblocked", user.telegram_id)
