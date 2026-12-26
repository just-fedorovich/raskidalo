"""Фоновые задачи в процессе бота (Этап 10).

Раз в минуту по очереди выполняются все задачи из JOBS. Чтобы добавить
свою, достаточно дописать туда async-функцию с аргументом bot.
"""

import asyncio
import logging

import sentry_sdk
from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import InlineKeyboardMarkup

from src.db.base import SessionLocal
from src.handlers.nearby import arrival_message, check_message
from src.services.analytics import track
from src.services.nearby import (
    LOUD_HOURS,
    local_hour,
    take_arrivals,
    take_city_checks,
)

TICK_SECONDS = 60
# Лимит Telegram — около 30 сообщений в секунду на бота, берём с запасом.
SEND_PAUSE_SECONDS = 0.05

log = logging.getLogger(__name__)


async def notify(
    bot: Bot,
    user_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    silent: bool = False,
) -> bool:
    """Отправить уведомление. False — не доставлено (например, бот заблокирован)."""
    await asyncio.sleep(SEND_PAUSE_SECONDS)
    for attempt in range(2):
        try:
            await bot.send_message(
                user_id, text, reply_markup=reply_markup, disable_notification=silent
            )
            return True
        except TelegramRetryAfter as error:
            if attempt:
                break
            await asyncio.sleep(error.retry_after)
        except (TelegramForbiddenError, TelegramBadRequest) as error:
            # Заблокировал бота или удалил чат — штатная ситуация.
            log.info("Уведомление не доставлено: %s", error)
            return False
        except Exception as error:
            sentry_sdk.capture_exception(error)
            return False
    return False


async def announce_arrivals(bot: Bot) -> None:
    """«Вася теперь в одном городе с тобой»."""
    with SessionLocal.begin() as session:
        outgoing = []
        for arrival in take_arrivals(session):
            text, kb = arrival_message(session, arrival.view, arrival.city)
            silent = local_hour(arrival.city) not in LOUD_HOURS
            outgoing += [(user_id, text, kb, silent) for user_id in arrival.recipient_ids]
    for user_id, text, kb, silent in outgoing:
        if await notify(bot, user_id, text, kb, silent):
            _track(user_id, "nearby_notified")


async def ask_cities(bot: Bot) -> None:
    """«Ты всё ещё в X?»"""
    with SessionLocal.begin() as session:
        outgoing = [
            (user_id, *check_message(session, city))
            for user_id, city in take_city_checks(session)
        ]
    for user_id, text, kb in outgoing:
        if await notify(bot, user_id, text, kb):
            _track(user_id, "city_check_sent")


def _track(user_id: int, event_type: str) -> None:
    with SessionLocal.begin() as session:
        track(session, event_type, user_id)


JOBS = [announce_arrivals, ask_cities]


async def run_jobs(bot: Bot) -> None:
    """Бесконечный цикл. Ошибка одной задачи не останавливает остальные."""
    while True:
        for job in JOBS:
            try:
                await job(bot)
            except Exception as error:
                log.exception("Фоновая задача %s упала", job.__name__)
                sentry_sdk.capture_exception(error)
        await asyncio.sleep(TICK_SECONDS)
