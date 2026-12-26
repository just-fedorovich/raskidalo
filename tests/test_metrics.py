"""Статистика (Этап 17): источники, активность, подсчёт и доступ. Без сети."""

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
import tests.test_return_loop  # noqa: F401  isort: skip

from aiogram import Bot, Dispatcher
from aiogram.types import (
    CallbackQuery, Chat, ChatMemberBanned, ChatMemberMember, ChatMemberUpdated,
    InlineKeyboardButton, Message, Update, User as TgUser,
)
from aiohttp.test_utils import TestClient, TestServer
from alembic import command
from alembic.config import Config

from src.db.base import Base, SessionLocal
from src.db.models import AnalyticsEvent, City, Country, Location, User, VisibilitySettings
from src.handlers import account, menu, settings, start, stats, trips
from src.keyboards import AUTHOR_USERNAME
from src.middlewares import ActivityMiddleware, ThrottleMiddleware
from src.services.account import delete_account
from src.services.analytics import anon_user_id, track
from src.services.clock import utcnow
from src.services.friends import add_link, friend_map
from src.services.invites import get_or_create_token
from src.services import presence
from src.services.metrics import collect, live
from src.services.sources import read_label
from src.web.server import create_app
from tests.test_menu import Telegram
from tests.test_webapp import TOKEN, sign

AUTHOR, ANYA, BORYA, VIKA, NEW = 100, 101, 102, 103, 104
NOW = datetime(2027, 1, 20, 12)  # среда

dp = Dispatcher()
throttle, activity = ThrottleMiddleware(), ActivityMiddleware()
dp.update.middleware(throttle)
dp.update.middleware(activity)
for module in (start, menu, stats, account, settings, trips):
    module.router._parent_router = None
    dp.include_router(module.router)


class MetricsCase(unittest.IsolatedAsyncioTestCase):
    """Чистая база и помощники, без проверок."""

    now = NOW

    @classmethod
    def setUpClass(cls) -> None:
        with patch("logging.config.fileConfig"):
            command.upgrade(Config("alembic.ini"), "head")

    def clean(self) -> None:
        with SessionLocal.begin() as s:
            for table in reversed(Base.metadata.sorted_tables):
                s.execute(table.delete())

    def setUp(self) -> None:
        self.clean()
        self.addCleanup(self.clean)
        with SessionLocal.begin() as s:
            s.add(Country(code="IL", name_ru="Израиль", name_en="Israel"))
            s.flush()
            s.add(City(id=1, country_code="IL", name_ru="Хайфа", name_en="Haifa",
                       latitude=0, longitude=0, timezone_iana="UTC"))
        self.tg = Telegram()
        self.bot = Bot(TOKEN, session=self.tg)
        self.addCleanup(dp.storage.storage.clear)
        # Счётчики живут в процессе: у каждого теста свои.
        throttle._last.clear()
        activity._seen.clear()
        presence._last.clear()

    def person(self, user_id: int, days_ago: int, src: dict | None = None,
               city: bool = True, username: str | None = None) -> None:
        at = self.now - timedelta(days=days_ago)
        with SessionLocal.begin() as s:
            s.add(User(telegram_id=user_id, first_name="Имя", username=username or f"u{user_id}",
                       created_at_utc=at))
            s.flush()
            s.add(VisibilitySettings(user_id=user_id))
            if city:
                s.add(Location(user_id=user_id, country_code="IL", city_id=1, updated_at_utc=at))
        self.event(user_id, "user_registered", days_ago, src)

    def event(self, user_id: int, kind: str, days_ago: int, payload: dict | None = None) -> None:
        with patch("src.services.analytics.utcnow", return_value=self.now - timedelta(days=days_ago)):
            with SessionLocal.begin() as s:
                track(s, kind, user_id, payload)

    def collect(self, days: int = 0) -> dict:
        with SessionLocal() as s:
            return collect(s, NOW, days)

    async def send(self, user_id: int, text: str, username: str | None = None) -> None:
        throttle._last.clear()
        await self.feed(user_id, text, username)

    async def feed(self, user_id: int, text: str, username: str | None = None) -> None:
        user = TgUser(id=user_id, is_bot=False, first_name="Гость", username=username)
        message = Message(message_id=1, date=0, chat=Chat(id=user_id, type="private"),
                          from_user=user, text=text)
        await dp.feed_update(self.bot, Update(update_id=1, message=message))

    async def block(self, user_id: int, blocked: bool) -> None:
        me = TgUser(id=7, is_bot=True, first_name="R")
        gone, here = ChatMemberBanned(user=me, until_date=0), ChatMemberMember(user=me)
        old, new = (here, gone) if blocked else (gone, here)
        await dp.feed_update(self.bot, Update(update_id=1, my_chat_member=ChatMemberUpdated(
            chat=Chat(id=user_id, type="private"), date=0, old_chat_member=old, new_chat_member=new,
            from_user=TgUser(id=user_id, is_bot=False, first_name="Гость"))))

    def events(self, user_id: int, kind: str) -> list:
        with SessionLocal() as s:
            return [e.payload_json for e in s.query(AnalyticsEvent).filter(
                AnalyticsEvent.user_id_anon == anon_user_id(user_id)) if e.event_type == kind]


class MetricsTest(MetricsCase):
    # --- Сбор ---

    async def test_source_of_a_newcomer(self) -> None:
        self.person(ANYA, 0)
        with SessionLocal.begin() as s:
            token = get_or_create_token(s, ANYA)
        for user_id, args, expected in (
            (201, "", {"src": "direct"}),
            (202, " src_VK_post-1", {"src": "link", "label": "vk_post-1"}),
            (203, f" {token}", {"src": "invite"}),
            (204, " broken", {"src": "direct"}),
        ):
            await self.send(user_id, f"/start{args}")
            self.assertEqual(self.events(user_id, "user_registered"), [expected])
        self.assertNotIn("больше не работает", " ".join(self.tg.texts(202)))
        await self.send(202, "/start src_other")  # знакомый: первый источник не меняется
        self.assertEqual(len(self.events(202, "user_registered")), 1)

    async def test_invite_token_may_look_like_a_label(self) -> None:
        self.person(ANYA, 0)
        with SessionLocal.begin() as s:
            s.get(User, ANYA).invite_token = "src_abcdefghijklmnopqr"
        await self.send(NEW, "/start src_abcdefghijklmnopqr")
        self.assertEqual(self.events(NEW, "user_registered"), [{"src": "invite"}])

    def test_label(self) -> None:
        self.assertEqual(read_label("src_Site"), "site")
        for bad in ("src_", "site", "src_сайт", "src_a b", "src_" + "a" * 61):
            self.assertIsNone(read_label(bad))

    async def test_active_once_an_hour_and_not_after_deletion(self) -> None:
        await self.send(NEW, "/start")
        await self.send(NEW, "/menu")
        self.assertEqual(len(self.events(NEW, "active")), 1)
        with patch("src.middlewares.utcnow", return_value=utcnow() + timedelta(hours=1)):
            await self.send(NEW, "/menu")
        self.assertEqual(len(self.events(NEW, "active")), 2)
        with patch("src.middlewares.utcnow", return_value=utcnow() + timedelta(hours=2)):
            await self.send(NEW, "/deleteme")
            await self.send(NEW, "УДАЛИТЬ")
            await self.send(NEW, "/menu")
        self.assertEqual(self.events(NEW, "active"), [])

    async def test_broken_statistics_do_not_break_the_bot(self) -> None:
        with patch("src.middlewares.track", side_effect=RuntimeError):
            await self.send(NEW, "/start")
        self.assertEqual(len(self.tg.texts(NEW)), 1)

    async def test_block_and_return(self) -> None:
        self.person(ANYA, 0)
        await self.block(ANYA, True)
        self.assertEqual(self.collect()["now"]["blocked"], 1)
        # Разблокировка и /start приходят разом: ответ не должен потеряться.
        await self.block(ANYA, False)
        await self.feed(ANYA, "/start")
        self.assertTrue(self.tg.texts(ANYA))
        self.assertEqual(self.collect()["now"]["blocked"], 0)
        await self.block(NEW, True)  # незнакомого не записываем
        self.assertEqual(self.events(NEW, "bot_blocked"), [])

    # --- Подсчёт ---

    def test_author_is_not_counted(self) -> None:
        self.person(AUTHOR, 30, username=AUTHOR_USERNAME)
        self.person(ANYA, 20)
        self.person(BORYA, 20)
        with SessionLocal.begin() as s:
            add_link(s, ANYA, AUTHOR, "mutual")
            add_link(s, BORYA, AUTHOR, "mutual")
            add_link(s, ANYA, BORYA, "mutual", source="invite")
        with SessionLocal() as s:
            self.assertEqual(friend_map(s)[AUTHOR], {ANYA, BORYA})
        data = self.collect()
        self.assertEqual(data["now"]["people"], 2)
        self.assertEqual(data["friends"]["average"], 1)
        self.assertEqual(data["now"]["circles"], 0)
        self.assertEqual(data["now"]["inviters"], 1)

    def test_live_circle(self) -> None:
        for user_id in (ANYA, BORYA, VIKA):
            self.person(user_id, 60)
        with SessionLocal.begin() as s:
            add_link(s, ANYA, BORYA, "mutual")
            add_link(s, ANYA, VIKA, "mutual")
            add_link(s, BORYA, VIKA)  # заявка ещё не дружба
        self.assertEqual(self.collect()["now"]["circles"], 0, "давно не заходили")
        self.event(ANYA, "active", 3)
        self.event(BORYA, "active", 3)
        self.assertEqual(self.collect()["now"]["circles"], 1)

    def test_funnel_sources_and_period(self) -> None:
        self.person(ANYA, 20, {"src": "link", "label": "vk"})
        self.person(BORYA, 20, {"src": "link", "label": "vk"}, city=False)
        self.person(VIKA, 2, {"src": "invite"})
        with SessionLocal.begin() as s:
            add_link(s, ANYA, VIKA, "mutual")
        self.event(ANYA, "friends_viewed", 5, {"found": 1})
        self.event(VIKA, "webapp_opened", 1, {"found": 0})
        data = self.collect()
        self.assertEqual(data["funnel"], {"came": 3, "city": 2, "friend": 2, "saw": 1,
                                          "back": 1, "back_of": 2})
        self.assertEqual([(r["name"], r["came"], r["back"], r["back_of"]) for r in data["sources"]],
                         [("vk", 2, 1, 2), ("Личная ссылка друга", 1, 0, 0)])
        week = self.collect(7)
        self.assertEqual(week["funnel"]["came"], 1)
        self.assertEqual(week["now"], data["now"], "период не меняет верхние цифры")
        self.assertEqual(sum(sum(d["new"].values()) for d in data["daily"]), 3)

    def test_notifications_are_not_activity(self) -> None:
        self.person(ANYA, 20)
        self.event(ANYA, "city_check_sent", 1)
        self.event(ANYA, "bot_blocked", 1)
        self.assertEqual(self.collect()["now"]["active_week"], 0)

    def test_cohorts(self) -> None:
        self.person(ANYA, 16)   # 4 января, понедельник
        self.person(BORYA, 14)  # 6 января
        self.event(ANYA, "active", 9)  # через 7 дней
        row = self.collect()["cohorts"][0]
        self.assertEqual((row["week"], row["size"], row["back"]), ("2027-01-04", 2, []),
                         "у Бори первая неделя возвращения ещё идёт")
        with SessionLocal() as s:
            row = collect(s, NOW + timedelta(days=5))["cohorts"][0]
        self.assertEqual(row["back"], [1])

    def test_old_newcomers_get_a_source(self) -> None:
        self.person(ANYA, 1)
        self.event(ANYA, "invite_opened", 1, {"result": "sent"})
        self.person(BORYA, 5)
        self.event(BORYA, "invite_opened", 1, {"result": "sent"})
        names = {r["name"] for r in self.collect()["sources"]}
        self.assertEqual(names, {"Личная ссылка друга", "Пришли до появления меток"})

    def test_deletion_erases_statistics(self) -> None:
        self.person(ANYA, 5, {"src": "link", "label": "vk"})
        with SessionLocal.begin() as s:
            delete_account(s, ANYA)
        data = self.collect()
        self.assertEqual((data["now"]["people"], data["now"]["deleted"], data["sources"]), (0, 1, []))

    def test_empty(self) -> None:
        self.assertEqual(self.collect()["now"]["people"], 0)

    # --- Доступ ---

    async def test_only_the_author_sees_the_button(self) -> None:
        self.person(AUTHOR, 1, username=AUTHOR_USERNAME)
        self.person(ANYA, 1)
        rows = [[InlineKeyboardButton(text="📊 Статистика", url="https://x.y")]]
        with patch.object(settings, "STATS_ROWS", rows):
            for user_id, name in ((AUTHOR, AUTHOR_USERNAME), (ANYA, "u101")):
                for data in ("settings", "st_invis"):  # и после переключения
                    throttle._last.clear()
                    user = TgUser(id=user_id, is_bot=False, first_name="Г", username=name)
                    message = Message(message_id=1, date=1, chat=Chat(id=user_id, type="private"))
                    await dp.feed_update(self.bot, Update(update_id=1, callback_query=CallbackQuery(
                        id="1", from_user=user, chat_instance="1", data=data, message=message)))
                    shown = str([m for m in self.tg.calls if getattr(m, "chat_id", None) == user_id][-1])
                    self.assertEqual("Статистика" in shown, user_id == AUTHOR)

    # --- Прямо сейчас ---

    async def test_live(self) -> None:
        self.now = utcnow()
        self.person(AUTHOR, 5, username=AUTHOR_USERNAME)
        self.person(ANYA, 5)
        with SessionLocal() as s:
            before = live(s, utcnow())
        self.assertEqual((before["people"], before["online"]), (2, 0))
        await self.send(NEW, "/start src_vk")
        await self.send(AUTHOR, "/menu", AUTHOR_USERNAME)
        with SessionLocal() as s:
            data = live(s, utcnow())
        self.assertEqual((data["people"], data["online"], data["new_hour"], data["active_day"]), (3, 1, 1, 1))
        self.assertEqual(data["hours"][-1]["new"], {"friends": 0, "links": 1, "other": 0})
        with patch("src.services.presence.utcnow", return_value=utcnow() + timedelta(minutes=16)):
            self.assertEqual(presence.online(), set())
        await self.block(NEW, True)
        with SessionLocal.begin() as s:
            delete_account(s, ANYA)
        with SessionLocal() as s:
            data = live(s, utcnow())
        self.assertEqual((data["people"], data["left_day"]), (2, 2))

    def test_days_follow_the_authors_clock(self) -> None:
        self.person(ANYA, 0)  # 12:00 UTC 20 января
        with SessionLocal() as s:
            data = collect(s, NOW, 1, timedelta(hours=13))
        self.assertEqual((data["daily"][-1]["day"], data["funnel"]["came"]), ("2027-01-21", 1))

    async def test_page_data_only_for_the_author(self) -> None:
        self.person(AUTHOR, 1, username=AUTHOR_USERNAME)
        self.person(ANYA, 1)
        async with TestClient(TestServer(create_app(self.bot, dp.storage))) as client:
            self.assertEqual((await client.get("/stats.html")).status, 200)
            self.assertEqual((await client.get("/api/stats")).status, 401)
            other = await client.get("/api/stats", headers={"Authorization": sign(ANYA)})
            self.assertEqual(other.status, 403)
            fake = {"user": f'{{"id": {AUTHOR}, "first_name": "A", "username": "{AUTHOR_USERNAME}"}}'}
            forged = await client.get("/api/stats", headers={"Authorization": sign(AUTHOR, "2:x", **fake)})
            self.assertEqual(forged.status, 401)
            mine = await client.get("/api/stats?days=7", headers={"Authorization": sign(AUTHOR, **fake)})
            data = await mine.json()
            for user_id, extra, status in ((ANYA, {}, 403), (AUTHOR, fake, 200)):
                reply = await client.get("/api/stats/live", headers={"Authorization": sign(user_id, **extra)})
                self.assertEqual(reply.status, status)
        self.assertEqual((mine.status, data["now"]["people"], data["bot"]), (200, 1, "TestBot"))
        self.assertNotIn(str(ANYA), str(data))


if __name__ == "__main__":
    unittest.main()
