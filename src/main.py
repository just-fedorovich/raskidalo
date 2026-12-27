import asyncio

import sentry_sdk
from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand, BotCommandScopeAllPrivateChats

from src.config.settings import BOT_TOKEN, ENV, SENTRY_DSN
from src.db.split import start_regions
from src.handlers.account import router as account_router
from src.handlers.faq import router as faq_router
from src.handlers.friends import router as friends_router
from src.handlers.hints import router as hints_router
from src.handlers.invites import router as invites_router
from src.handlers.menu import router as menu_router
from src.handlers.nearby import router as nearby_router
from src.handlers.news import router as news_router
from src.handlers.viewing import router as viewing_router
from src.jobs import run_jobs
from src.middlewares import ActivityMiddleware, RegionMiddleware, ThrottleMiddleware
from src.handlers.location import router as location_router
from src.handlers.rolls import group_router, router as rolls_router
from src.handlers.settings import router as settings_router
from src.handlers.start import router as start_router
from src.handlers.stats import router as stats_router
from src.handlers.trips import router as trips_router
from src.services.notion_stats import run_notion_stats
from src.services.scrub import scrub_event
from src.web.server import start_webapp

if SENTRY_DSN:
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        environment=ENV,
        # В локальных переменных лежат имена, города и тексты сообщений людей.
        include_local_variables=False,
        # В запросах webapp — города и @username.
        max_request_body_size="never",
        # Ctrl+C — штатная остановка, не ошибка: в Sentry не репортим.
        ignore_errors=[KeyboardInterrupt],
        # Токен бота входит в URL Bot API — вырезаем его до отправки.
        before_breadcrumb=scrub_event,
        before_send=scrub_event,
        before_send_transaction=scrub_event,
    )


# Видно в пустом чате, над кнопкой Start. Ссылки нажимаются. До 512 знаков.
DESCRIPTION = (
    "Всех раскидало. Кто теперь где?\n\n"
    "Я помню, в каком городе сейчас твои друзья, и подскажу, с кем пересечься "
    "в поездке. Напиши «лечу в Тбилиси 3–7 января», и узнаешь, кто из своих уже там.\n\n"
    "Видно только страну и город, и только взаимным друзьям. "
    "Без приложений, паролей и почты.\n\n"
    "🌍 Сайт: raskidalo.org\n"
    "🗞 Что нового: raskidalo.org/news"
)
# Видно в профиле бота и рядом со ссылкой на него. До 120 знаков.
# На айфоне ссылки в профиле могут не нажиматься: так устроен Telegram.
SHORT_DESCRIPTION = (
    "Кто где из своих и с кем пересечься в поездке.\n"
    "Сайт: raskidalo.org\n"
    "Что нового: raskidalo.org/news"
)


async def set_commands(bot: Bot) -> None:
    """Список команд у поля ввода. Его сбой не должен мешать запуску."""
    try:
        await bot.set_my_commands(
            [
                BotCommand(command="menu", description="Открыть меню"),
                BotCommand(command="help", description="Как это работает"),
            ],
            scope=BotCommandScopeAllPrivateChats(),
        )
    except Exception as error:
        sentry_sdk.capture_exception(error)


async def set_profile(bot: Bot) -> None:
    """Описание бота. Правим здесь, а не в @BotFather: при запуске оно вернётся."""
    try:
        if (await bot.get_my_description()).description != DESCRIPTION:
            await bot.set_my_description(DESCRIPTION)
        if (await bot.get_my_short_description()).short_description != SHORT_DESCRIPTION:
            await bot.set_my_short_description(SHORT_DESCRIPTION)
    except Exception as error:
        sentry_sdk.capture_exception(error)


async def main() -> None:
    start_regions()
    bot = Bot(BOT_TOKEN)
    dp = Dispatcher()
    dp.update.middleware(ThrottleMiddleware())
    dp.update.middleware(ActivityMiddleware())
    dp.update.middleware(RegionMiddleware())
    # Первым: в группах работает только перекличка.
    dp.include_router(group_router)
    dp.include_router(start_router)
    # До диалогов: команды работают и тогда, когда бот ждёт город или имя.
    dp.include_router(menu_router)
    dp.include_router(stats_router)
    dp.include_router(account_router)
    dp.include_router(location_router)
    dp.include_router(friends_router)
    dp.include_router(invites_router)
    dp.include_router(rolls_router)
    dp.include_router(hints_router)
    dp.include_router(faq_router)
    dp.include_router(news_router)
    dp.include_router(viewing_router)
    dp.include_router(nearby_router)
    dp.include_router(settings_router)
    # Последним: он разбирает любой текст, который не забрали остальные.
    dp.include_router(trips_router)
    await set_commands(bot)
    await set_profile(bot)
    jobs = asyncio.create_task(run_jobs(bot))
    board = asyncio.create_task(run_notion_stats())
    webapp = await start_webapp(bot, dp.storage)
    try:
        await dp.start_polling(bot)
    finally:
        jobs.cancel()
        board.cancel()
        if webapp is not None:
            await webapp.cleanup()


if __name__ == "__main__":
    asyncio.run(main())




