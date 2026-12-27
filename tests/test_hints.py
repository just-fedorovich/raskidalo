"""Подсказка знакомых, сообщение новичку и «Вопросы и ответы» (ADR-46), без сети."""

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests.test_return_loop import FakeTelegram  # isort: skip

from aiogram import Bot, Dispatcher
from aiogram.methods import DeleteMessage, EditMessageText, GetMe, SendMessage, SendPhoto
from aiogram.types import CallbackQuery, Chat, Message, Update, User as TgUser
from alembic import command
from alembic.config import Config

from src import jobs
from src.db.base import Base, SessionLocal
from src.db.models import AnalyticsEvent, City, Country, Location, User, VisibilitySettings
from src.handlers import faq, friends, hints, invites, menu, rolls, settings, start
from src.services import nudge, rolls as roll_service
from src.services.analytics import track
from src.services.clock import utcnow
from src.services.friends import add_link, get_friendship

ME, MASHA, OLEG, ANYA, NEW = 1, 2, 3, 4, 50
NAMES = {ME: "Саша", MASHA: "Маша", OLEG: "Олег", ANYA: "Аня"}
HAIFA = 10
CHAT = "chat-one"


class Telegram(FakeTelegram):
    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, GetMe):
            return TgUser(id=7, is_bot=True, first_name="R", username="TestBot")
        return await super().make_request(bot, method, timeout)


dp = Dispatcher()
for router in (
    start.router, menu.router, friends.router, invites.router,
    rolls.router, hints.router, faq.router, settings.router,
):
    router._parent_router = None  # роутеры уже подключены в других тестах
    dp.include_router(router)


def buttons(markup) -> list[str]:
    return [b.callback_data or b.url for row in markup.inline_keyboard for b in row]


class HintsCase(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with patch("logging.config.fileConfig"):
            command.upgrade(Config("alembic.ini"), "head")

    def setUp(self) -> None:
        self.clean()
        self.addCleanup(self.clean)
        with SessionLocal.begin() as s:
            s.add(Country(code="IL", name_ru="Израиль", name_en="Israel"))
            s.add(City(id=HAIFA, country_code="IL", name_ru="Хайфа", name_en="Haifa",
                       latitude=32.8, longitude=35.0, timezone_iana="Asia/Jerusalem"))
        for user_id in NAMES:
            self.person(user_id)
        self.tg = Telegram()
        self.bot = Bot("1:test", session=self.tg)

    def clean(self) -> None:
        with SessionLocal.begin() as s:
            for table in reversed(Base.metadata.sorted_tables):
                s.execute(table.delete())

    def person(self, user_id: int, created: datetime | None = None, city: bool = True) -> None:
        with SessionLocal.begin() as s:
            s.add(User(telegram_id=user_id, first_name=NAMES.get(user_id, "Гость"),
                       username=f"user{user_id}", created_at_utc=created or utcnow() - timedelta(days=9)))
            s.flush()
            s.add(VisibilitySettings(user_id=user_id))
            if city:
                s.add(Location(user_id=user_id, country_code="IL", city_id=HAIFA,
                               updated_at_utc=utcnow()))

    def mark(self, *user_ids: int, chat: str = CHAT) -> None:
        with SessionLocal.begin() as s:
            for user_id in user_ids:
                roll_service.mark(s, chat, user_id)

    async def tap(self, user_id: int, value: str) -> None:
        user = TgUser(id=user_id, is_bot=False, first_name=NAMES[user_id], username=f"user{user_id}")
        message = Message(message_id=1, date=utcnow(), chat=Chat(id=user_id, type="private"))
        callback = CallbackQuery(id="1", from_user=user, chat_instance="1", data=value, message=message)
        await dp.feed_update(self.bot, Update(update_id=1, callback_query=callback))

    def sent(self, user_id: int) -> list[SendMessage]:
        return [m for m in self.tg.calls if isinstance(m, SendMessage) and m.chat_id == user_id]

    def hint(self, user_id: int) -> SendMessage | None:
        found = [m for m in self.sent(user_id) if m.text.startswith("Из вашего чата")]
        return found[-1] if found else None


class FriendsHintTest(HintsCase):
    async def test_hint_lists_only_those_not_linked_yet(self) -> None:
        self.mark(ME, MASHA, OLEG, ANYA)
        with SessionLocal.begin() as s:
            add_link(s, ME, ANYA, "mutual")
        await self.tap(ME, "my_friends")
        hint = self.hint(ME)
        self.assertIn("Олег", hint.text)
        self.assertIn("Маша", hint.text)
        self.assertNotIn("Аня", hint.text)
        self.assertTrue(hint.disable_notification)
        self.assertEqual(
            sorted(buttons(hint.reply_markup)),
            sorted([f"hint_add:{MASHA}", f"hint_add:{OLEG}", "hint_hide"]),
        )
        # Уведомлений другим подсказка не шлёт.
        self.assertEqual(self.sent(MASHA), [])

    async def test_no_hint_without_shared_chat(self) -> None:
        self.mark(ME)
        self.mark(MASHA, chat="chat-two")
        await self.tap(ME, "my_friends")
        self.assertIsNone(self.hint(ME))

    async def test_add_sends_request_and_updates_hint(self) -> None:
        self.mark(ME, MASHA, OLEG)
        await self.tap(ME, f"hint_add:{MASHA}")
        with SessionLocal() as s:
            self.assertEqual(get_friendship(s, ME, MASHA).status, "pending")
        self.assertIn("хочет добавить тебя", self.sent(MASHA)[-1].text)
        edited = [m for m in self.tg.calls if isinstance(m, EditMessageText)][-1]
        self.assertIn("Олег", edited.text)
        self.assertNotIn("Маша", edited.text)
        await self.tap(ME, f"hint_add:{OLEG}")
        edited = [m for m in self.tg.calls if isinstance(m, EditMessageText)][-1]
        self.assertIsNone(edited.reply_markup)

    async def test_add_refuses_stranger(self) -> None:
        self.mark(ME)
        await self.tap(ME, f"hint_add:{MASHA}")
        with SessionLocal() as s:
            self.assertIsNone(get_friendship(s, ME, MASHA))

    async def test_hide_until_someone_new(self) -> None:
        self.mark(ME, MASHA)
        await self.tap(ME, "hint_hide")
        self.assertTrue(any(isinstance(m, DeleteMessage) for m in self.tg.calls))
        self.mark(ME, MASHA)  # повторное «Я тут» не считается новым человеком
        await self.tap(ME, "my_friends")
        self.assertIsNone(self.hint(ME))
        self.mark(OLEG)
        await self.tap(ME, "my_friends")
        self.assertIn("Олег", self.hint(ME).text)
        self.assertNotIn("Маша", self.hint(ME).text)


class NewcomerNudgeTest(HintsCase):
    def setUp(self) -> None:
        super().setUp()
        # Завтра в 10:00 UTC: в Хайфе полдень, новичок пришёл «вчера».
        self.now = (utcnow() + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        for name, value in (
            ("src.services.nudge.utcnow", lambda: self.now),
            ("src.services.nudge.SINCE", self.now - timedelta(days=2)),
        ):
            patcher = patch(name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def newcomer(self, **kw) -> None:
        self.person(NEW, created=self.now - timedelta(days=1), **kw)

    def request_from(self, user_id: int) -> None:
        with SessionLocal.begin() as s:
            add_link(s, user_id, NEW)

    async def test_waiting_request_once(self) -> None:
        self.newcomer()
        self.request_from(MASHA)
        await jobs.nudge_newcomers(self.bot)
        await jobs.nudge_newcomers(self.bot)
        (message,) = self.sent(NEW)
        self.assertEqual(
            message.text, "Маша ждёт ответа. Примешь заявку, и вы увидите города друг друга."
        )
        self.assertTrue(message.disable_notification)
        self.assertEqual(buttons(message.reply_markup), [f"fr_accept:{MASHA}", f"fr_decline:{MASHA}"])

    async def test_neighbours_from_roll(self) -> None:
        self.newcomer()
        self.mark(NEW, MASHA)
        await jobs.nudge_newcomers(self.bot)
        (message,) = self.sent(NEW)
        self.assertEqual(message.text, "Из вашего чата отметились ещё: Маша. Добавить?")
        self.assertEqual(buttons(message.reply_markup), [f"hint_add:{MASHA}"])

    async def test_silent_when_nobody_waits(self) -> None:
        self.newcomer()
        await jobs.nudge_newcomers(self.bot)
        self.assertEqual(self.sent(NEW), [])

    async def test_not_the_same_day_and_not_at_night(self) -> None:
        self.newcomer()
        self.request_from(MASHA)
        noon = self.now
        for moment in (noon - timedelta(days=1), noon.replace(hour=23), noon + timedelta(days=1)):
            self.now = moment
            await jobs.nudge_newcomers(self.bot)
        self.assertEqual(self.sent(NEW), [])

    async def test_old_users_get_nothing(self) -> None:
        self.newcomer()
        self.request_from(MASHA)
        with patch("src.services.nudge.SINCE", self.now - timedelta(hours=1)):
            await jobs.nudge_newcomers(self.bot)
        self.assertEqual(self.sent(NEW), [])

    async def test_quiet_after_another_notification(self) -> None:
        self.newcomer()
        self.request_from(MASHA)
        with SessionLocal.begin() as s:
            track(s, "nearby_notified", NEW)
        await jobs.nudge_newcomers(self.bot)
        self.assertEqual(self.sent(NEW), [])

    async def test_switches_off_after_two_blocks(self) -> None:
        with SessionLocal.begin() as s:
            for user_id in (MASHA, OLEG):
                track(s, nudge.SENT, user_id)
                track(s, "bot_blocked", user_id)
        self.newcomer()
        self.request_from(ANYA)
        await jobs.nudge_newcomers(self.bot)
        self.assertEqual(self.sent(NEW), [])


class FaqTest(HintsCase):
    async def test_settings_lead_to_answers_not_to_author(self) -> None:
        await self.tap(ME, "settings")
        shown = buttons(self.sent(ME)[-1].reply_markup)
        self.assertIn("faq", shown)
        self.assertFalse(any(value.startswith("https://t.me/") for value in shown))
        await self.tap(ME, "faq")
        answers = self.sent(ME)[-1]
        self.assertIn("/deleteme", answers.text)
        self.assertEqual(answers.reply_markup.inline_keyboard[0][0].text, "✍️ Не нашёл ответа")

    async def test_site_link_opens_answers_before_city_question(self) -> None:
        user = TgUser(id=NEW, is_bot=False, first_name="Гость", username="user50")
        message = Message(message_id=1, date=utcnow(), chat=Chat(id=NEW, type="private"),
                          from_user=user, text="/start src_site_faq")
        await dp.feed_update(self.bot, Update(update_id=1, message=message))
        texts = [
            m.text if isinstance(m, SendMessage) else m.caption
            for m in self.tg.calls
            if isinstance(m, (SendMessage, SendPhoto))
        ]
        self.assertTrue(any(t and t.startswith("❓ Вопросы и ответы") for t in texts))
        self.assertIn("Шаг 1 из 2", texts[-1])
        with SessionLocal() as s:
            events = [e for e in s.query(AnalyticsEvent) if e.event_type == "user_registered"]
        self.assertEqual(events[0].payload_json, {"src": "link", "label": "site_faq"})


if __name__ == "__main__":
    unittest.main()
