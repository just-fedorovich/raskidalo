"""Кто в боте прямо сейчас (Этап 17). Только в памяти, в базу не пишется."""

from datetime import datetime, timedelta

from src.services.clock import utcnow

ONLINE = timedelta(minutes=15)

_last: dict[int, datetime] = {}


def touch(user_id: int) -> None:
    _last[user_id] = utcnow()


def online() -> set[int]:
    """Кто делал что-нибудь за последние 15 минут."""
    edge = utcnow() - ONLINE
    for user_id in [u for u, at in _last.items() if at < edge]:
        del _last[user_id]
    return set(_last)
