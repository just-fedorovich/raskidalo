"""Минимальный антиспам (Этап 7): не чаще одного апдейта в секунду.

Слишком частые сообщения и нажатия тихо игнорируются.
Счётчики живут в памяти процесса, БД не трогается.
"""

import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.types import TelegramObject
from sqlalchemy.exc import DBAPIError

from src.db import split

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
