"""Меню и путь новичка (Этап 16): через диспетчер, без сети."""

import unittest
from datetime import timedelta
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests import test_return_loop as base  # isort: skip

from aiogram import Dispatcher
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import EditMessageReplyMarkup, EditMessageText, GetMe, SendMessage, SendPhoto, SetMyCommands
from aiogram.types import (
    CallbackQuery, Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update,
    User as TgUser, WebAppInfo,
)

from alembic import command
from alembic.config import Config

from src import main
from src.db.base import Base, SessionLocal
from src.db.models import City, Location, Trip, VisibilitySettings
from src.handlers import (
    account, friends, invites, location, menu, nearby, rolls, settings, start, trips, viewing,
)
from src.keyboards import ADD_KB, BACK, MAIN_MENU_KB
from src.services import cities
from src.services.clock import time_ago, utcnow
from src.services.friends import get_friendship
from src.services.invites import get_or_create_token
from tests.test_return_loop import ANYA, BORYA, HAIFA, MOSCOW, VIKA, FakeTelegram

NEW = 50


class Telegram(FakeTelegram):
    no_photos = False

    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, GetMe):
            return TgUser(id=7, is_bot=True, first_name="R", username="TestBot")
        if self.no_photos and isinstance(method, SendPhoto):
            raise TelegramBadRequest(method=method, message="wrong file")
        return await super().make_request(bot, method, timeout)


dp = Dispatcher()
# Тот же порядок, что в src/main.py.
for module in (
    start, menu, account, location, friends, invites, rolls, viewing, nearby, settings, trips,
):
    module.router._parent_router = None
    dp.include_router(module.router)


def data(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


class MenuTest(unittest.IsolatedAsyncioTestCase):
    befriend = base.ReturnLoopTest.befriend
    live_in = base.ReturnLoopTest.live_in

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
        base.ReturnLoopTest.setUp(self)  # Аня, Боря, Вика и три города
        self.addCleanup(self.clean)
        with SessionLocal.begin() as s:
            s.get(City, MOSCOW).name_en, s.get(City, HAIFA).name_en = "Moscow", "Haifa"
        cities._index = cities._loose_index = cities._coords = None
        self.tg = Telegram()
        self.bot.session = self.tg
        self.addCleanup(dp.storage.storage.clear)

    async def send(self, user_id: int, text: str) -> None:
        user = TgUser(id=user_id, is_bot=False, first_name="Гость", username=f"user{user_id}")
        message = Message(message_id=1, date=0, chat=Chat(id=user_id, type="private"),
                          from_user=user, text=text)
        await dp.feed_update(self.bot, Update(update_id=1, message=message))

    async def tap(self, user_id: int, value: str, text: str | None = None) -> None:
        """text — что написано в сообщении, под которым нажали кнопку."""
        user = TgUser(id=user_id, is_bot=False, first_name="Гость", username=f"user{user_id}")
        message = Message(message_id=1, date=1, chat=Chat(id=user_id, type="private"), text=text)
        callback = CallbackQuery(id="1", from_user=user, chat_instance="1", data=value, message=message)
        await dp.feed_update(self.bot, Update(update_id=1, callback_query=callback))

    def last(self, user_id: int) -> SendMessage:
        return [m for m in self.tg.calls
                if isinstance(m, (SendMessage, SendPhoto, EditMessageText)) and m.chat_id == user_id][-1]

    def city_of(self, user_id: int) -> int | None:
        with SessionLocal() as s:
            place = s.get(Location, user_id)
            return place.city_id if place else None

    async def test_newcomer_types_city_right_after_start(self) -> None:
        await self.send(NEW, "/start")
        self.assertEqual(len(self.tg.texts(NEW)), 1)
        self.assertIn("Шаг 1 из 2", self.tg.texts(NEW)[-1])
        self.assertTrue(self.last(NEW).reply_markup.keyboard[0][0].request_location)
        await self.send(NEW, "Хайфа")
        await self.tap(NEW, data(self.last(NEW).reply_markup)[0])
        self.assertEqual(self.city_of(NEW), HAIFA)
        self.assertIn("Шаг 2 из 2", self.last(NEW).text)
        self.assertEqual(self.last(NEW).reply_markup, ADD_KB)

    async def test_welcome_picture_opens_the_map(self) -> None:
        opens = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Начать", web_app=WebAppInfo(url="https://x.y"))]])
        with patch.object(location, "WELCOME_KB", opens):
            await self.send(NEW, "/start")
        hello = self.last(NEW)
        self.assertEqual(hello.photo.filename, "welcome_hello.png")
        self.assertTrue(hello.photo.path.is_file())
        self.assertEqual(hello.reply_markup, opens)
        self.assertIn("Нажми «Начать»", hello.caption)
        await self.send(NEW, "Хайфа")  # город по-прежнему можно написать
        self.assertIn(f"pick_city:{HAIFA}", data(self.last(NEW).reply_markup))

    async def test_question_survives_a_broken_picture(self) -> None:
        self.tg.no_photos = True
        await self.send(NEW, "/start")
        self.assertIsInstance(self.last(NEW), SendMessage)
        self.assertIn("Шаг 1 из 2", self.last(NEW).text)

    async def test_city_inside_a_sentence(self) -> None:
        await self.send(NEW, "/start")
        await self.send(NEW, "я в Хайфе")
        self.assertIn(f"pick_city:{HAIFA}", data(self.last(NEW).reply_markup))

    async def test_newcomer_can_write_about_a_trip(self) -> None:
        await self.send(NEW, "/start")
        await self.send(NEW, "лечу в Москву завтра на неделю")
        with SessionLocal() as s:
            self.assertEqual([t.city_id for t in s.query(Trip)], [MOSCOW])
        self.assertIsNone(self.city_of(NEW))

    async def test_commands_work_while_bot_waits_for_city(self) -> None:
        for slash, answer in (("/deleteme", "УДАЛИТЬ"), ("/help", "Раскидало показывает"),
                                ("/menu", "Что дальше?")):
            with self.subTest(slash):
                await self.send(NEW, "/start")
                await self.send(NEW, slash)
                self.assertIn(answer, self.last(NEW).text)

    async def test_start_repeats_the_unfinished_step(self) -> None:
        await self.send(ANYA, "/start")
        self.assertIn("Шаг 1 из 2", self.tg.texts(ANYA)[-1])
        self.live_in(ANYA, HAIFA)
        await self.send(ANYA, "/start")
        self.assertIn("Шаг 2 из 2", self.last(ANYA).text)
        self.befriend(BORYA, ANYA, "pending")
        await self.send(ANYA, "/start")
        self.assertIn("Заявок в друзья: 1", self.last(ANYA).text)
        with SessionLocal.begin() as s:
            get_friendship(s, ANYA, BORYA).status = "mutual"
            get_friendship(s, BORYA, ANYA).status = "mutual"
        await self.send(ANYA, "/start")
        self.assertIn("Твой город: Хайфа", self.last(ANYA).text)
        self.assertEqual(self.last(ANYA).reply_markup, MAIN_MENU_KB)

    async def test_invited_newcomer(self) -> None:
        with SessionLocal.begin() as s:
            token = get_or_create_token(s, ANYA)
        await self.send(NEW, f"/start {token}")
        self.assertIn("Заявка в друзья ушла", self.tg.texts(NEW)[-1])
        self.assertEqual(self.last(NEW).photo.filename, "welcome_invited.png")
        self.assertIn("Шаг 1 из 2", self.tg.texts(NEW)[-1])
        self.assertIn(f"fr_accept:{NEW}", data(self.last(ANYA).reply_markup))
        await self.tap(NEW, f"pick_city:{HAIFA}")
        self.assertIn("Заявка другу уже ушла", self.last(NEW).text)

    async def test_friends_screen_shows_places_within_privacy(self) -> None:
        self.befriend(ANYA, BORYA)
        self.live_in(BORYA, HAIFA)
        await self.tap(ANYA, "my_friends")
        self.assertIn("Хайфа, Израиль", self.last(ANYA).text)
        self.assertNotIn(f"fr_remove:{BORYA}", data(self.last(ANYA).reply_markup))
        await self.tap(ANYA, "fr_list")
        self.assertIn(f"fr_remove:{BORYA}", data(self.last(ANYA).reply_markup))
        for see, seen, hidden in (("country_only", "Израиль", "Хайфа"),
                                  ("nothing", "город не показывает", "Израиль")):
            with SessionLocal.begin() as s:
                s.get(VisibilitySettings, BORYA).granularity = see
            await self.tap(ANYA, "my_friends")
            self.assertIn(seen, self.last(ANYA).text)
            self.assertNotIn(hidden, self.last(ANYA).text)

    async def test_one_button_for_what_friends_see(self) -> None:
        def stored():
            with SessionLocal() as s:
                row = s.get(VisibilitySettings, ANYA)
                return row.level, row.granularity

        # st_level и st_gran — кнопки из старых сообщений.
        for button, expected in (("st_see", "country_only"), ("st_level", "nothing"),
                                 ("st_gran", "country_city")):
            await self.tap(ANYA, button)
            self.assertEqual(stored(), ("friends", expected))
        with SessionLocal.begin() as s:
            s.get(VisibilitySettings, ANYA).level = "none"
        await self.tap(ANYA, "settings")
        self.assertIn("друзья видят: ничего", self.last(ANYA).text)

    async def test_every_menu_button_is_answered(self) -> None:
        self.live_in(ANYA, HAIFA)
        self.assertLessEqual(len(MAIN_MENU_KB.inline_keyboard), 4)
        old = ["st_back", "find_friend", "friends_in_city", "fic_mine", "roll", "invite"]
        for button in [*data(MAIN_MENU_KB), *data(ADD_KB), *old]:
            with self.subTest(button):
                self.tg.calls.clear()
                await self.tap(ANYA, button)
                self.assertTrue(self.last(ANYA).text)

    async def test_screens_replace_each_other(self) -> None:
        for button in ("my_friends", "add", "settings", "fr_list"):
            with self.subTest(button):
                await self.tap(ANYA, button, text=menu.WHAT_NEXT)
                self.assertIsInstance(self.last(ANYA), EditMessageText)
                self.assertTrue(self.last(ANYA).text.startswith(menu.SCREENS))
                # Под обычным сообщением экран приходит новым: текст не пропадёт.
                await self.tap(ANYA, button, text="🤝 Вы теперь друзья!")
                self.assertIsInstance(self.last(ANYA), SendMessage)

    async def test_answered_request_loses_its_buttons(self) -> None:
        self.befriend(BORYA, ANYA, "pending")
        await self.tap(ANYA, f"fr_decline:{BORYA}", text="Боря зовёт")
        self.assertEqual(self.last(ANYA).text, "Боря зовёт\n\n❌ Заявка отклонена.")
        self.assertIsNone(self.last(ANYA).reply_markup)
        self.befriend(VIKA, ANYA, "pending")
        await self.tap(ANYA, "my_friends")
        shown = self.last(ANYA).text
        await self.tap(ANYA, f"fr_decline:{VIKA}", text=shown)
        self.assertIsInstance(self.last(ANYA), EditMessageText)
        self.assertNotIn(f"fr_decline:{VIKA}", data(self.last(ANYA).reply_markup))

    async def test_friend_is_removed_only_after_confirmation(self) -> None:
        self.befriend(ANYA, BORYA)
        await self.tap(ANYA, f"fr_remove:{BORYA}", text="🗑 Кого убрать из друзей?")
        asked = self.last(ANYA)
        self.assertIsInstance(asked, EditMessageText)
        with SessionLocal() as s:
            self.assertIsNotNone(get_friendship(s, ANYA, BORYA))
        await self.tap(ANYA, f"fr_remove_yes:{BORYA}", text=asked.text)
        self.assertIn("Друзей пока нет", self.last(ANYA).text)
        with SessionLocal() as s:
            self.assertIsNone(get_friendship(s, ANYA, BORYA))

    async def test_question_can_be_left(self) -> None:
        self.live_in(ANYA, HAIFA)
        for button in ("set_city", "add_friend"):
            with self.subTest(button):
                await self.tap(ANYA, button)
                self.assertEqual(self.last(ANYA).reply_markup.keyboard[-1][0].text, BACK)
                await self.send(ANYA, BACK)
                self.assertEqual(self.last(ANYA).reply_markup, MAIN_MENU_KB)
        self.assertEqual(self.city_of(ANYA), HAIFA)
        for button in ("find_friend", "fic_other", "trip"):
            with self.subTest(button):
                await self.tap(ANYA, button)
                self.assertIn("menu", data(self.last(ANYA).reply_markup))

    async def test_trip_is_cancelled_only_after_confirmation(self) -> None:
        self.live_in(ANYA, HAIFA)
        await self.send(ANYA, "лечу в Москву завтра на неделю")
        with SessionLocal() as s:
            trip_id = s.query(Trip).one().id

        def buttons():
            return data([m for m in self.tg.calls if isinstance(m, EditMessageReplyMarkup)][-1].reply_markup)

        await self.tap(ANYA, f"trip_del:{trip_id}")
        self.assertEqual(buttons(), [f"trip_del_yes:{trip_id}", f"trip_keep:{trip_id}"])
        await self.tap(ANYA, f"trip_keep:{trip_id}")
        self.assertIn(f"trip_del:{trip_id}", buttons())
        with SessionLocal() as s:
            self.assertEqual(s.query(Trip).count(), 1)
        await self.tap(ANYA, f"trip_del_yes:{trip_id}")
        with SessionLocal() as s:
            self.assertEqual(s.query(Trip).count(), 0)

    def test_time_ago_in_plain_russian(self) -> None:
        for days, text in ((0, "только что"), (1, "вчера"), (2, "2 дня назад"), (5, "5 дней назад"),
                           (21, "21 день назад"), (30, "месяц назад"), (75, "2 месяца назад"),
                           (364, "12 месяцев назад"), (400, "больше года назад")):
            with self.subTest(days):
                self.assertEqual(time_ago(utcnow() - timedelta(days=days)), text)

    async def test_commands_are_registered(self) -> None:
        await main.set_commands(self.bot)
        sent = [m for m in self.tg.calls if isinstance(m, SetMyCommands)]
        self.assertEqual([c.command for c in sent[0].commands], ["menu", "help"])


if __name__ == "__main__":
    unittest.main()
