"""Фоновые задачи в процессе бота (Этап 10).

Раз в минуту по очереди выполняются все задачи из JOBS. Чтобы добавить
свою, достаточно дописать туда async-функцию с аргументом bot.
"""

import asyncio
import logging
from datetime import date

import sentry_sdk
from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import InlineKeyboardMarkup

from src.db import split
from src.db.base import SessionLocal
from src.handlers.nearby import arrival_message, check_message
from src.handlers.trips import coming_message, match_message, prompt_message
from src.services.analytics import track
from src.services.backup import backup_if_due
from src.services.clock import utcnow
from src.services.nearby import (
    LOUD_HOURS,
    local_hour,
    take_arrivals,
    take_city_checks,
    wants_nearby,
)
from src.services.photos import purge_photos
from src.services.residence import daily
from src.services.rolls import purge_old
from src.services.trips import purge_past, take_matches, take_prompts
from src.services.viewing import seen_by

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
            silent = local_hour(arrival.city) not in LOUD_HOURS
            for user_id in arrival.recipient_ids:
                view = seen_by(session, arrival.view, user_id)
                outgoing.append((user_id, *arrival_message(session, view, arrival.city), silent))
            for user_id, first, last in arrival.travellers:
                view = seen_by(session, arrival.view, user_id)
                text, kb = coming_message(session, view, arrival.city, first, last)
                outgoing.append((user_id, text, kb, silent))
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


async def announce_matches(bot: Bot) -> None:
    """«Вы пересечётесь в Тбилиси» — обоим путешественникам (Этап 12)."""
    with SessionLocal.begin() as session:
        outgoing = []
        for match in take_matches(session):
            for mine, theirs in (
                (match.trip, match.other),
                (match.other, match.trip),
            ):
                if wants_nearby(session, mine.user_id):
                    outgoing.append(
                        (
                            mine.user_id,
                            *match_message(
                                session, mine.user_id, theirs, match.first, match.last
                            ),
                        )
                    )
    for user_id, text, kb in outgoing:
        if await notify(bot, user_id, text, kb):
            _track(user_id, "trip_match_notified")


async def remind_trips(bot: Bot) -> None:
    """Перед поездкой, в день приезда и после возвращения (Этап 12)."""
    with SessionLocal.begin() as session:
        purge_past(session)
        outgoing = [
            (trip.user_id, kind, *prompt_message(session, kind, trip))
            for kind, trip in take_prompts(session)
        ]
    for user_id, kind, text, kb in outgoing:
        if await notify(bot, user_id, text, kb):
            _track(user_id, f"trip_prompt_{kind}")


async def backup_database(bot: Bot) -> None:
    """Раз в сутки — копия базы в хранилище Railway (ADR-22)."""
    # В потоке: выгрузка не должна задерживать ответы бота.
    await asyncio.to_thread(backup_if_due)


async def forget_rolls(bot: Bot) -> None:
    """Отметки в чатах живут 30 дней (Этап 14)."""
    with SessionLocal.begin() as session:
        purge_old(session)


async def forget_photos(bot: Bot) -> None:
    """Фото с карты держим в памяти не дольше часа."""
    purge_photos()


_counted: date | None = None


async def keep_regions(bot: Bot) -> None:
    """Разделённая база (ADR-23): связь с РФ и раз в сутки, кто где хранится."""
    global _counted
    split.resume()
    today = utcnow().date()
    if not split.suspended() and _counted != today:
        daily(today)
        _counted = today


# keep_regions первым: после сбоя остальным нужна уже проверенная база.
JOBS = [
    keep_regions,
    announce_arrivals,
    ask_cities,
    announce_matches,
    remind_trips,
    forget_rolls,
    forget_photos,
    backup_database,
]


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
