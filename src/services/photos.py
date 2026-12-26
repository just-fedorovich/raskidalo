"""Фото профиля из Telegram для карты.

В базу и на диск фото не попадают: берём у Telegram, когда кто-то открыл
карту, и держим в памяти не дольше часа. Кому можно видеть фото, решает
visible_photos.
"""

import asyncio
import logging
import time
from collections import OrderedDict

from aiogram import Bot
from aiogram.exceptions import AiogramError
from aiohttp import ClientError
from sqlalchemy.orm import Session

from src.db.models import VisibilitySettings
from src.services.friends import friend_ids, incoming_requests

KEEP = 3600.0
RETRY = 60.0  # Telegram не ответил: через минуту спросим снова
MAX_KEPT = 500
SIDE = 160  # пикселей: хватает на самый крупный кружок
TIMEOUT = 5

log = logging.getLogger(__name__)

_kept: OrderedDict[int, tuple[float, bytes | None]] = OrderedDict()


def visible_photos(session: Session, viewer_id: int, wanted: list[int]) -> list[int]:
    """Чьи фото можно показать: взаимных друзей и тех, кто сам прислал заявку."""
    known = set(friend_ids(session, viewer_id))
    known |= {user.telegram_id for user in incoming_requests(session, viewer_id)}
    allowed = []
    for user_id in dict.fromkeys(wanted):
        if user_id in known:
            settings = session.get(VisibilitySettings, user_id)
            if settings is None or settings.show_photo:
                allowed.append(user_id)
    return allowed


async def _fetch(bot: Bot, user_id: int) -> bytes | None:
    found = await bot.get_user_profile_photos(user_id, limit=1, request_timeout=TIMEOUT)
    if not found.photos:
        return None  # фото нет или оно скрыто от бота
    sizes = sorted(found.photos[0], key=lambda size: size.width)
    size = next((s for s in sizes if s.width >= SIDE), sizes[-1])
    body = await bot.download(size.file_id, timeout=TIMEOUT)
    return body.read() if body else None


async def get_photo(bot: Bot, user_id: int) -> bytes | None:
    purge_photos()
    if user_id in _kept:
        return _kept[user_id][1]
    photo, keep = None, KEEP
    try:
        photo = await _fetch(bot, user_id)
    except (AiogramError, ClientError, asyncio.TimeoutError, OSError) as error:
        # Текст ошибки не пишем: в адресе файла есть токен бота.
        log.info("Фото не получено: %s", type(error).__name__)
        keep = RETRY
    _kept[user_id] = (time.monotonic() + keep, photo)
    while len(_kept) > MAX_KEPT:
        _kept.popitem(last=False)
    return photo


def forget_photo(user_id: int) -> None:
    _kept.pop(user_id, None)


def purge_photos() -> None:
    now = time.monotonic()
    for user_id in [u for u, (until, _) in _kept.items() if until <= now]:
        del _kept[user_id]
