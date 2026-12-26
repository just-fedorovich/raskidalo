"""Минимальный антиспам (Этап 7): не чаще одного апдейта в секунду.

Слишком частые сообщения и нажатия тихо игнорируются.
Счётчики живут в памяти процесса, БД не трогается.
"""

import time
from datetime import datetime
from typing import Any, Awaitable, Callable

import sentry_sdk
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject, User as TgUser
from sqlalchemy.exc import DBAPIError

from src.db import split
from src.db.base import SessionLocal
from src.db.models import User
from src.services.analytics import track
from src.services.clock import utcnow
from src.services.presence import touch
from src.services.users import refresh_name

WINDOW_SECONDS = 1.0


class ThrottleMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        self._last: dict[int, float] = {}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if getattr(event, "my_chat_member", None) is not None:
            # Разблокировка приходит вместе со /start и не должна его съесть.
            return await handler(event, data)
        message = getattr(event, "message", None)
        if message is not None and message.contact is not None:
            # Несколько карточек контактов приходят разом (Этап 14).
            return await handler(event, data)
        if (
            message is not None
            and message.chat.type != "private"
            and not (message.text or "").startswith("/")
        ):
            # «Бота добавили» приходит вместе с /start и не должно его съесть.
            # На сами сообщения чата бот не отвечает.
            return await handler(event, data)
        user = data.get("event_from_user")
        if user is not None:
            now = time.monotonic()
            if now - self._last.get(user.id, float("-inf")) < WINDOW_SECONDS:
                return None
            self._last[user.id] = now
        return await handler(event, data)


class ActivityMiddleware(BaseMiddleware):
    """Отмечает, что человек пользуется ботом: не чаще раза в час (Этап 17).
    Заодно освежает его имя из Telegram.

    После ответа, а не до: /start сначала должен завести человека, а после
    /deleteme отмечать уже некого. Кто уже отмечен, помним в памяти;
    лишняя отметка после перезапуска счёту не мешает.
    """

    def __init__(self) -> None:
        self._hour: datetime | None = None
        self._seen: set[int] = set()

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        result = await handler(event, data)
        user, chat = data.get("event_from_user"), data.get("event_chat")
        if (
            user is not None
            and chat is not None
            and chat.type == "private"
            and getattr(event, "my_chat_member", None) is None
        ):
            try:
                self._mark(user)
            except Exception as error:  # статистика не должна мешать боту
                sentry_sdk.capture_exception(error)
        return result

    def _mark(self, tg_user: TgUser) -> None:
        user_id = tg_user.id
        touch(user_id)
        hour = utcnow().replace(minute=0, second=0, microsecond=0)
        if self._hour != hour:
            self._hour, self._seen = hour, set()
        if user_id in self._seen:
            return
        with SessionLocal.begin() as session:
            user = session.get(User, user_id)
            if user is None or user.deleted_at_utc is not None:
                return
            track(session, "active", user_id)
            refresh_name(session, tg_user)
        self._seen.add(user_id)


UNAVAILABLE = "Сейчас не могу открыть твои данные. Попробуй через несколько минут."


class RegionMiddleware(BaseMiddleware):
    """Если база РФ не отвечает (ADR-23), остальные работают как обычно."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if split.ru_engine is None or user is None:
            return await handler(event, data)
        was_down = split.suspended()
        try:
            if split.is_available(user.id):
                return await handler(event, data)
        except split.RegionUnavailable:
            pass
        except DBAPIError:
            if was_down or not split.suspended():
                raise
            # База РФ пропала на этом запросе. Повторяем уже без неё.
            try:
                if split.is_available(user.id):
                    return await handler(event, data)
            except split.RegionUnavailable:
                pass
        callback = getattr(event, "callback_query", None)
        if callback is not None:
            return await callback.answer(UNAVAILABLE, show_alert=True)
        message = getattr(event, "message", None)
        if message is not None and message.chat.type == "private":
            return await message.answer(UNAVAILABLE)
        return None
