"""Петля возврата (Этап 10): сценарии через настоящий диспетчер, без сети.

Запуск: python -m unittest discover -s tests -t .
"""

import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

_tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_tmp.name).as_posix()}/test.sqlite"
os.environ["RASKIDALO_ENV_PATH"] = str(Path(_tmp.name) / "none.env")

from aiogram import Bot, Dispatcher  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.exceptions import TelegramForbiddenError  # noqa: E402
from aiogram.methods import AnswerCallbackQuery, SendMessage  # noqa: E402
from aiogram.types import CallbackQuery, Chat, Message, Update, User as TgUser  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from sqlalchemy import text  # noqa: E402

from src import jobs  # noqa: E402
from src.db.base import SessionLocal, engine  # noqa: E402
from src.db.models import (  # noqa: E402
    City,
    Country,
    FriendLink,
    Location,
    User,
    VisibilitySettings,
)
from src.handlers import friends, location, nearby, settings, viewing  # noqa: E402
from src.services.clock import utcnow  # noqa: E402
from src.services.friends import add_link  # noqa: E402
from src.services.locations import set_location  # noqa: E402
from src.services.nearby import take_arrivals, take_city_checks  # noqa: E402

ANYA, BORYA, VIKA = 1, 2, 3
HAIFA, MOSCOW, EILAT = 10, 20, 30
NAMES = {ANYA: "Аня", BORYA: "Боря", VIKA: "Вика"}


class FakeTelegram(BaseSession):
    """Запоминает исходящие вызовы вместо отправки в Telegram."""

    def __init__(self) -> None:
        super().__init__()
        self.calls = []
        self.blocked: set[int] = set()

    async def close(self) -> None: ...

    async def stream_content(self, *args, **kwargs):
        yield b""

    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, SendMessage) and method.chat_id in self.blocked:
            raise TelegramForbiddenError(method=method, message="bot was blocked")
        self.calls.append(method)
        if isinstance(method, AnswerCallbackQuery):
            return True
        return Message(message_id=1, date=0, chat=Chat(id=1, type="private"))

    def texts(self, chat_id: int) -> list[str]:
        return [
            text
            for m in self.calls
            if getattr(m, "chat_id", None) == chat_id
            and (text := getattr(m, "text", None) or getattr(m, "caption", None))
        ]


dp = Dispatcher()
for module in (location, friends, viewing, nearby, settings):
    dp.include_router(module.router)


class ReturnLoopTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with patch("logging.config.fileConfig"):
            config = Config("alembic.ini")
            command.upgrade(config, "head")
            command.downgrade(config, "8a0c5e1d2f47")
            with engine.begin() as c:
                c.execute(text("INSERT INTO countries VALUES ('IL', 'Израиль', 'Israel')"))
                c.execute(text("INSERT INTO cities VALUES (1, 'IL', 'Х', 'H', NULL, 0, 0, 'UTC')"))
                c.execute(text("INSERT INTO users (telegram_id, created_at_utc)"
                               " VALUES (9, '2026-08-01 00:00:00.000000')"))
                c.execute(text("INSERT INTO locations VALUES (9, 'IL', 1,"
                               " '2026-08-01 00:00:00.000000')"))
            command.upgrade(config, "head")
        with SessionLocal() as s, patch("src.services.nearby.local_hour", return_value=12):
            cls.after_migration = (take_arrivals(s), take_city_checks(s))

    @classmethod
    def tearDownClass(cls) -> None:
        engine.dispose()

    def setUp(self) -> None:
        with SessionLocal.begin() as s:
            for model in (FriendLink, VisibilitySettings, Location, User, City, Country):
                s.query(model).delete()
        with SessionLocal.begin() as s:
            s.add_all(
                [
                    Country(code="IL", name_ru="Израиль", name_en="Israel"),
                    Country(code="RU", name_ru="Россия", name_en="Russia"),
                ]
            )
            s.flush()
            for city_id, code, name, tz in (
                (HAIFA, "IL", "Хайфа", "Asia/Jerusalem"),
                (EILAT, "IL", "Эйлат", "Asia/Jerusalem"),
                (MOSCOW, "RU", "Москва", "Europe/Moscow"),
            ):
                s.add(
                    City(
                        id=city_id, country_code=code, name_ru=name, name_en=name,
                        latitude=0, longitude=0, timezone_iana=tz,
                    )
                )
            for user_id, name in NAMES.items():
                s.add(User(telegram_id=user_id, first_name=name, username=f"user{user_id}",
                           created_at_utc=utcnow()))
            s.flush()
            for user_id in NAMES:
                s.add(VisibilitySettings(user_id=user_id))
        self.tg = FakeTelegram()
        self.bot = Bot("123456:" + "a" * 35, session=self.tg)

    def befriend(self, a: int, b: int, status: str = "mutual") -> None:
        with SessionLocal.begin() as s:
            add_link(s, a, b, status)

    def live_in(self, user_id: int, city_id: int, days_ago: int = 0) -> None:
        """Город, о котором друзья уже знают."""
        with SessionLocal.begin() as s:
            set_location(s, user_id, s.get(City, city_id))
            loc = s.get(Location, user_id)
            loc.announce_at_utc = None
            loc.announced_city_id = city_id
            loc.updated_at_utc = utcnow() - timedelta(days=days_ago)

    def settings(self, user_id: int, **values) -> None:
        with SessionLocal.begin() as s:
            for key, value in values.items():
                setattr(s.get(VisibilitySettings, user_id), key, value)

    async def tap(self, user_id: int, data: str) -> None:
        user = TgUser(id=user_id, is_bot=False, first_name=NAMES[user_id],
                      username=f"user{user_id}")
        message = Message(message_id=1, date=0, chat=Chat(id=user_id, type="private"), text="x")
        callback = CallbackQuery(id="1", from_user=user, chat_instance="1", data=data,
                                 message=message)
        await dp.feed_update(self.bot, Update(update_id=1, callback_query=callback))

    async def pass_delay(self) -> None:
        with SessionLocal.begin() as s:
            for loc in s.query(Location).filter(Location.announce_at_utc.is_not(None)):
                loc.announce_at_utc = utcnow() - timedelta(seconds=1)
        self.tg.calls.clear()
        await jobs.announce_arrivals(self.bot)

    async def test_release_day_is_quiet(self) -> None:
        self.assertEqual(self.after_migration, ([], []))

    async def test_arrival_reaches_only_friends_in_same_city(self) -> None:
        self.befriend(ANYA, BORYA)
        self.befriend(VIKA, ANYA)
        self.live_in(BORYA, HAIFA)
        self.live_in(VIKA, MOSCOW)
        await self.tap(ANYA, f"pick_city:{HAIFA}")
        shown = "\n".join(self.tg.texts(ANYA))
        self.assertIn("Здесь уже есть свои — 1", shown)
        self.assertIn("Минут через пять", shown)

        self.tg.calls.clear()
        await jobs.announce_arrivals(self.bot)
        self.assertEqual(self.tg.calls, [], "до истечения 5 минут молчим")

        await self.pass_delay()
        self.assertIn("Аня (@user1) теперь в одном городе с тобой", self.tg.texts(BORYA)[0])
        self.assertEqual(self.tg.texts(VIKA), [])
        await self.pass_delay()
        self.assertEqual(self.tg.calls, [], "второй раз не присылаем")

    async def test_strangers_and_pending_get_nothing(self) -> None:
        self.befriend(ANYA, BORYA, status="pending")
        self.live_in(BORYA, HAIFA)
        self.live_in(VIKA, HAIFA)
        await self.tap(ANYA, f"pick_city:{HAIFA}")
        shown = "\n".join(self.tg.texts(ANYA))
        for secret in ("уже есть свои", "Боря", "Вика"):
            self.assertNotIn(secret, shown)
        await self.pass_delay()
        self.assertEqual(self.tg.calls, [])

    async def test_hidden_city_is_never_announced(self) -> None:
        self.befriend(ANYA, BORYA)
        self.live_in(BORYA, HAIFA)
        for hidden in (
            {"invisible_mode": True},
            {"level": "none"},
            {"granularity": "country_only"},
            {"granularity": "nothing"},
        ):
            with self.subTest(hidden):
                self.live_in(ANYA, MOSCOW)
                self.settings(ANYA, invisible_mode=False, level="friends",
                              granularity="country_city")
                await self.tap(ANYA, f"pick_city:{HAIFA}")
                # Скрылся уже после выбора города — успел за 5 минут.
                self.settings(ANYA, **hidden)
                await self.pass_delay()
                self.assertEqual(self.tg.calls, [])

    async def test_corrected_city_is_not_announced(self) -> None:
        self.befriend(ANYA, BORYA)
        self.live_in(BORYA, HAIFA)
        self.live_in(ANYA, HAIFA)
        await self.tap(ANYA, f"pick_city:{MOSCOW}")
        await self.tap(ANYA, f"pick_city:{HAIFA}")
        await self.pass_delay()
        self.assertEqual(self.tg.calls, [])

    async def test_switch_off_nearby(self) -> None:
        self.befriend(ANYA, BORYA)
        self.live_in(BORYA, HAIFA)
        await self.tap(BORYA, "st_nearby")
        await self.tap(ANYA, f"pick_city:{HAIFA}")
        self.assertNotIn("Минут через пять", "\n".join(self.tg.texts(ANYA)))
        await self.pass_delay()
        self.assertEqual(self.tg.calls, [])

    async def test_new_friendship_shows_city_and_is_not_repeated(self) -> None:
        self.befriend(ANYA, BORYA, status="pending")
        self.live_in(BORYA, HAIFA)
        await self.tap(ANYA, f"pick_city:{HAIFA}")
        self.tg.calls.clear()
        await self.tap(BORYA, f"fr_accept:{ANYA}")
        self.assertIn("Вы в одном городе: Хайфа, Израиль!", self.tg.texts(BORYA)[0])
        self.assertIn("Вы в одном городе: Хайфа, Израиль!", self.tg.texts(ANYA)[0])
        await self.pass_delay()
        self.assertEqual(self.tg.calls, [])

    async def test_new_friendship_respects_privacy(self) -> None:
        self.befriend(ANYA, BORYA, status="pending")
        self.live_in(ANYA, HAIFA)
        self.settings(ANYA, invisible_mode=True)
        await self.tap(BORYA, f"fr_accept:{ANYA}")
        self.assertEqual(self.tg.texts(BORYA), ["Вы теперь друзья 🤝"])

    async def test_city_check(self) -> None:
        self.live_in(ANYA, HAIFA, days_ago=26)
        self.live_in(BORYA, HAIFA, days_ago=20)
        self.live_in(VIKA, HAIFA, days_ago=26)
        self.settings(VIKA, ask_city=False)
        with patch("src.services.nearby.local_hour", return_value=3):
            await jobs.ask_cities(self.bot)
        self.assertEqual(self.tg.calls, [], "ночью не спрашиваем")
        with patch("src.services.nearby.local_hour", return_value=12):
            await jobs.ask_cities(self.bot)
            await jobs.ask_cities(self.bot)
        self.assertEqual(len(self.tg.calls), 1)
        self.assertIn("Ты всё ещё здесь: Хайфа, Израиль?", self.tg.texts(ANYA)[0])

        await self.tap(ANYA, f"still_here:{HAIFA}")
        with SessionLocal() as s:
            loc = s.get(Location, ANYA)
            self.assertLess(utcnow() - loc.updated_at_utc, timedelta(minutes=1))
            self.assertIsNone(loc.announce_at_utc)

    async def test_outdated_check_does_not_confirm(self) -> None:
        self.live_in(ANYA, MOSCOW, days_ago=5)
        await self.tap(ANYA, f"still_here:{HAIFA}")
        with SessionLocal() as s:
            self.assertGreater(utcnow() - s.get(Location, ANYA).updated_at_utc, timedelta(days=4))

    async def test_check_off(self) -> None:
        await self.tap(ANYA, "check_off")
        with SessionLocal() as s:
            self.assertFalse(s.get(VisibilitySettings, ANYA).ask_city)

    async def test_blocked_bot_does_not_stop_others(self) -> None:
        self.befriend(ANYA, BORYA)
        self.befriend(ANYA, VIKA)
        self.live_in(BORYA, HAIFA)
        self.live_in(VIKA, HAIFA)
        await self.tap(ANYA, f"pick_city:{HAIFA}")
        self.tg.blocked = {BORYA}
        await self.pass_delay()
        self.assertEqual(len(self.tg.texts(VIKA)), 1)

    async def test_empty_city_falls_back_to_country(self) -> None:
        self.befriend(ANYA, BORYA)
        self.live_in(BORYA, EILAT)
        await self.tap(ANYA, f"fic_city:{HAIFA}")
        text = self.tg.texts(ANYA)[0]
        self.assertIn("не видно", text)
        self.assertIn('<a href="https://t.me/user2">Боря</a>, Эйлат', text)


if __name__ == "__main__":
    unittest.main()
