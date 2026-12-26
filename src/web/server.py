"""Веб-сервер webapp (Этап 15): страница и её запросы к данным.

Живёт в процессе бота: второй процесс не смог бы открыть SQLite на томе
Railway. Включается переменной WEBAPP_URL; без неё сервера и кнопок нет.
"""

import logging
import mimetypes
import time
from collections import deque
from pathlib import Path

import sentry_sdk
from aiogram import Bot
from aiogram.fsm.storage.base import BaseStorage
from aiogram.types import MenuButtonDefault, MenuButtonWebApp, WebAppInfo
from aiohttp import web
from sqlalchemy.exc import DBAPIError

from src.config.settings import PORT, WEBAPP_URL
from src.db import split
from src.db.base import SessionLocal
from src.db.models import User
from src.middlewares import UNAVAILABLE
from src.services.presence import touch
from src.web import api
from src.web.api import BOT, STORAGE
from src.web.auth import read_user

log = logging.getLogger(__name__)

STATIC = Path(__file__).resolve().parent / "static"
TYPES = {".woff2": "font/woff2", ".js": "text/javascript", ".txt": "text/plain"}
# Не больше стольких запросов за столько секунд от одного человека.
LIMIT, WINDOW = 40, 10.0

HEADERS = {
    # Страница ходит только к себе; встроить её может только веб-версия Telegram.
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self' https://telegram.org; "
        "style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors https://web.telegram.org https://*.web.telegram.org"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

RECENT = web.AppKey("recent", dict)


def failure(status: int, code: str, text: str) -> web.Response:
    return web.json_response({"error": code, "text": text}, status=status)


def _too_often(recent: dict[int, deque], user_id: int) -> bool:
    now = time.monotonic()
    calls = recent.setdefault(user_id, deque())
    while calls and now - calls[0] > WINDOW:
        calls.popleft()
    if len(calls) >= LIMIT:
        return True
    calls.append(now)
    return False


@web.middleware
async def guard(request: web.Request, handler) -> web.StreamResponse:
    """Подпись, частота, доступность базы и понятный ответ на любую ошибку."""
    if not request.path.startswith("/api/"):
        return await handler(request)
    bot = request.app[BOT]
    user = read_user(bot.token, request.headers.get("Authorization", ""))
    if user is None:
        return failure(401, "auth", "Открой карту заново из чата с ботом.")
    if _too_often(request.app[RECENT], user.id):
        return failure(429, "often", "Слишком быстро. Подожди пару секунд.")
    request["user"] = user
    try:
        if split.ru_engine is not None and not split.is_available(user.id):
            return failure(503, "unavailable", UNAVAILABLE)
        with SessionLocal() as session:
            known = session.get(User, user.id)
            if known is None or known.deleted_at_utc is not None:
                return failure(403, "start", "Сначала нажми Start в чате с ботом.")
        touch(user.id)
        return await handler(request)
    except api.Refusal as refusal:
        return failure(refusal.status, refusal.code, refusal.text)
    except web.HTTPException:
        raise
    except Exception as error:
        if split.ru_engine is not None and (
            isinstance(error, split.RegionUnavailable)
            or (isinstance(error, DBAPIError) and split.suspended())
        ):
            return failure(503, "unavailable", UNAVAILABLE)
        log.exception("Ошибка webapp")
        sentry_sdk.capture_exception(error)
        return failure(500, "broken", "Что-то сломалось. Попробуй ещё раз.")


async def _headers(request: web.Request, response: web.StreamResponse) -> None:
    response.headers.update(HEADERS)
    if request.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"


def _static_handler(path: Path):
    body = path.read_bytes()
    kind = TYPES.get(path.suffix) or mimetypes.guess_type(path.name)[0]
    font = path.suffix == ".woff2"
    etag = f"{hash(body) & 0xFFFFFFFFFFFF:x}"

    async def handler(request: web.Request) -> web.Response:
        known = request.if_none_match
        if known and any(tag.value == etag for tag in known):
            response = web.Response(status=304)
        else:
            response = web.Response(
                body=body, content_type=kind, charset=None if font else "utf-8"
            )
            if not font:
                response.enable_compression()
        response.etag = etag
        # Код и страница меняются с выкладкой, шрифты нет.
        response.headers["Cache-Control"] = (
            "public, max-age=2592000" if font else "no-cache"
        )
        return response

    return handler


async def _healthz(request: web.Request) -> web.Response:
    return web.Response(text="ok")


def create_app(bot: Bot, storage: BaseStorage) -> web.Application:
    app = web.Application(middlewares=[guard], client_max_size=16 * 1024)
    app[BOT] = bot
    app[STORAGE] = storage
    app[RECENT] = {}
    app.on_response_prepare.append(_headers)
    app.router.add_get("/healthz", _healthz)
    for path in sorted(STATIC.iterdir()):
        handler = _static_handler(path)
        app.router.add_get(f"/{path.name}", handler)
        if path.name == "index.html":
            app.router.add_get("/", handler)
    app.add_routes(api.routes)
    return app


async def _set_menu_button(bot: Bot) -> None:
    """Кнопка у поля ввода. Webapp выключили — вернуть обычную."""
    if WEBAPP_URL:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(
                text="Карта", web_app=WebAppInfo(url=WEBAPP_URL)
            )
        )
    elif isinstance(await bot.get_chat_menu_button(), MenuButtonWebApp):
        await bot.set_chat_menu_button(menu_button=MenuButtonDefault())


async def start_webapp(bot: Bot, storage: BaseStorage) -> web.AppRunner | None:
    """Поднять сервер, если он включён. Его поломка не должна ронять бота."""
    runner = None
    try:
        if WEBAPP_URL:
            # Адреса запросов в журнал не пишем: в них города.
            runner = web.AppRunner(create_app(bot, storage), access_log=None)
            await runner.setup()
            await web.TCPSite(runner, "0.0.0.0", PORT).start()
        await _set_menu_button(bot)
    except Exception as error:
        log.exception("Webapp не запустился")
        sentry_sdk.capture_exception(error)
    return runner
