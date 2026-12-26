"""Друзья из Telegram и перекличка (Этап 14): через диспетчер, без сети."""

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests.test_return_loop import FakeTelegram  # isort: skip

from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, GetMe, SendMessage
from aiogram.types import (
    CallbackQuery,
    Chat,
    Contact,
    Message,
    SharedUser,
    Update,
    User as TgUser,
    UsersShared,
)
from alembic import command
from alembic.config import Config

from src.db.base import Base, SessionLocal
from src.db.models import FriendLink, RollMark, User, VisibilitySettings
from src.handlers import friends as friends_handlers, invites, rolls as handlers, settings, start
from src.middlewares import ThrottleMiddleware
from src.services import rolls
from src.services.account import delete_account
from src.services.clock import utcnow
from src.services.friends import (
    add_link,
    block_requests,
    circle_stats,
    friend_ids,
    get_friendship,
    request_by_id,
    send_request,
)

ANYA, BORYA, VIKA, GHOST = 1, 2, 3, 99
NAMES = {ANYA: "Аня", BORYA: "Боря", VIKA: "Вика"}
CHAT = -100500


class Telegram(FakeTelegram):
    async def make_request(self, bot, method, timeout=None):
        if isinstance(method, GetMe):
            return TgUser(id=7, is_bot=True, first_name="R", username="TestBot")
        return await super().make_request(bot, method, timeout)


dp = Dispatcher()
antispam = ThrottleMiddleware()
dp.update.middleware(antispam)
for router in (
    handlers.group_router, start.router, friends_handlers.router,
    invites.router, handlers.router, settings.router,
):
    router._parent_router = None  # роутеры уже подключены в test_return_loop
    dp.include_router(router)


class ContactsTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with patch("logging.config.fileConfig"):
            config = Config("alembic.ini")
            command.upgrade(config, "head")
            command.downgrade(config, "f1c6d9a4b027")
            command.upgrade(config, "head")

    def setUp(self) -> None:
        self.clean()
        self.addCleanup(self.clean)
        antispam._last.clear()
        with SessionLocal.begin() as s:
            for user_id, name in NAMES.items():
                s.add(User(telegram_id=user_id, first_name=name, username=f"user{user_id}",
                           created_at_utc=utcnow()))
            s.flush()
            for user_id in NAMES:
                s.add(VisibilitySettings(user_id=user_id))
        self.tg = Telegram()
        self.bot = Bot("1:test", session=self.tg)
        throttle = patch("src.middlewares.WINDOW_SECONDS", 0)
        throttle.start()
        self.addCleanup(throttle.stop)

    def test_circle_stats_leave_the_author_out(self) -> None:
        with SessionLocal.begin() as s:
            # Аня — автор: дружит со всеми и сама их позвала.
            add_link(s, BORYA, ANYA, "mutual", source="invite")
            add_link(s, VIKA, ANYA, "mutual", source="invite")
            # Вика пришла к Боре по его ссылке, но он ещё не ответил.
            add_link(s, VIKA, BORYA, source="invite")
        with SessionLocal() as s:
            friends, inviters = circle_stats(s, {BORYA, VIKA}, ANYA)
            self.assertEqual((friends[BORYA], friends[VIKA]), (0, 0))
            self.assertEqual(inviters, {BORYA})
            friends, _ = circle_stats(s, {BORYA, VIKA}, None)
            self.assertEqual((friends[BORYA], friends[VIKA]), (1, 1))

    def clean(self) -> None:
        with SessionLocal.begin() as s:
            for table in reversed(Base.metadata.sorted_tables):
                s.execute(table.delete())

    def person(self, user_id: int) -> TgUser:
        return TgUser(id=user_id, is_bot=False, first_name=NAMES.get(user_id, "Гость"),
                      username=f"user{user_id}")

    async def send(self, user_id: int, chat: Chat | None = None, **fields) -> None:
        await dp.feed_update(
            self.bot,
            Update(
                update_id=1,
                message=Message(
                    message_id=1, date=utcnow(), from_user=self.person(user_id),
                    chat=chat or Chat(id=user_id, type="private"), **fields,
                ),
            ),
        )

    async def tap(self, user_id: int, data: str, chat_id: int | None = None) -> None:
        chat = Chat(id=chat_id or user_id, type="supergroup" if chat_id else "private")
        await dp.feed_update(
            self.bot,
            Update(
                update_id=1,
                callback_query=CallbackQuery(
                    id="1", from_user=self.person(user_id), chat_instance="1", data=data,
                    message=Message(message_id=1, date=utcnow(), chat=chat),
                ),
            ),
        )

    async def pick(self, user_id: int, *ids: int) -> None:
        users = [SharedUser(user_id=i, first_name=NAMES.get(i, "Петя")) for i in ids]
        await self.send(user_id, users_shared=UsersShared(request_id=1, users=users))

    async def enter_from_chat(self, user_id: int) -> None:
        """Нажать «Я тут» в чате и открыть ссылку, которую вернул бот."""
        await self.tap(user_id, "roll_in", chat_id=CHAT)
        answer = [m for m in self.tg.calls if isinstance(m, AnswerCallbackQuery)][-1]
        await self.send(user_id, text=f"/start {answer.url.split('start=')[1]}")

    def buttons(self, user_id: int) -> list[str]:
        found = []
        for m in self.tg.calls:
            markup = getattr(m, "reply_markup", None)
            if isinstance(m, SendMessage) and m.chat_id == user_id and markup:
                rows = getattr(markup, "inline_keyboard", [])
                found += [b.callback_data for row in rows for b in row if b.callback_data]
        return found

    def link(self, me: int, other: int) -> FriendLink | None:
        with SessionLocal() as s:
            return get_friendship(s, me, other)

    def hide(self, user_id: int) -> None:
        with SessionLocal.begin() as s:
            s.get(VisibilitySettings, user_id).findable = False

    # --- Своё имя для друга ---

    async def test_name_friend_in_chat(self) -> None:
        with SessionLocal.begin() as s:
            add_link(s, ANYA, BORYA, "mutual")
        await self.tap(ANYA, "fr_names")
        self.assertIn(f"fr_name:{BORYA}", self.buttons(ANYA))
        await self.tap(ANYA, f"fr_name:{BORYA}")
        await self.send(ANYA, text="Боря <3 & Ко")
        self.assertIn("Запомнил", self.tg.texts(ANYA)[-1])
        await self.tap(ANYA, "my_friends")
        self.assertIn(
            '<a href="https://t.me/user2">Боря &lt;3 &amp; Ко</a>', self.tg.texts(ANYA)[-1]
        )
        await self.tap(BORYA, "my_friends")
        self.assertNotIn("Ко", self.tg.texts(BORYA)[-1])
        await self.tap(ANYA, f"fr_name_off:{BORYA}")
        self.assertIn(">Боря</a>", self.tg.texts(ANYA)[-1])

    async def test_cannot_name_a_stranger(self) -> None:
        await self.tap(ANYA, f"fr_name:{VIKA}")
        self.assertEqual(self.tg.texts(ANYA), [])

    def test_long_list_is_cut_by_lines(self) -> None:
        lines = [f'<a href="https://t.me/u">{"я" * 60}</a>'] * 100
        text = friends_handlers._fit(lines)
        self.assertTrue(text.endswith("</a>"))
        self.assertEqual(text.count("<a "), 4096 // 61)

    # --- Выбор из Telegram ---

    async def test_pick_sends_requests_and_forgets_strangers(self) -> None:
        await self.pick(ANYA, BORYA, VIKA, GHOST)
        text = "\n".join(self.tg.texts(ANYA))
        self.assertIn("Заявка ушла: Боря, Вика.", text)
        self.assertIn("пока не видно: Петя.", text)
        self.assertIn(f"fr_accept:{ANYA}", self.buttons(BORYA))
        self.assertEqual(self.link(ANYA, BORYA).source, "picker")
        self.assertEqual(self.tg.texts(GHOST), [])
        with SessionLocal() as s:
            self.assertIsNone(s.get(User, GHOST))

        await self.pick(BORYA, ANYA)
        self.assertEqual(self.link(ANYA, BORYA).status, "mutual")

    async def test_contact_card(self) -> None:
        with patch("src.middlewares.WINDOW_SECONDS", 60):
            for user_id in (BORYA, VIKA):
                await self.send(ANYA, contact=Contact(
                    phone_number="+100", first_name="Из книжки", user_id=user_id))
        self.assertIsNotNone(self.link(ANYA, BORYA))
        self.assertIsNotNone(self.link(ANYA, VIKA), "вторая карточка не теряется")
        await self.send(ANYA, contact=Contact(phone_number="+100", first_name="Дед"))
        self.assertIn("нет аккаунта", self.tg.texts(ANYA)[-1])

    async def test_hidden_person_looks_absent(self) -> None:
        self.hide(BORYA)
        await self.pick(ANYA, BORYA)
        self.assertIn("не видно: Боря", self.tg.texts(ANYA)[0])
        await self.tap(ANYA, "add_friend")
        await self.send(ANYA, text="@user2")
        by_name = self.tg.texts(ANYA)[-1]
        await self.send(ANYA, text="@nobody")
        self.assertEqual(self.tg.texts(ANYA)[-1], by_name)
        self.assertIsNone(self.link(ANYA, BORYA))
        self.assertEqual(self.tg.texts(BORYA), [])
        # Сам Боря звать может, и ответить ему можно.
        await self.pick(BORYA, ANYA)
        await self.pick(ANYA, BORYA)
        self.assertEqual(self.link(ANYA, BORYA).status, "mutual")

    async def test_username_and_switch(self) -> None:
        await self.tap(ANYA, "add_friend")
        await self.send(ANYA, text="@USER2")
        self.assertEqual(self.link(ANYA, BORYA).status, "pending")
        await self.tap(ANYA, "st_find")
        with SessionLocal() as s:
            self.assertFalse(s.get(VisibilitySettings, ANYA).findable)

    async def test_unregistered_person_cannot_pick(self) -> None:
        await self.pick(GHOST, BORYA)
        self.assertEqual(self.tg.texts(GHOST), ["Сначала нажми /start."])
        self.assertEqual(self.tg.texts(BORYA), [])

    async def test_daily_limit(self) -> None:
        with patch("src.services.friends.MAX_REQUESTS_PER_DAY", 1):
            await self.pick(ANYA, BORYA, VIKA)
        self.assertIn("заявок хватит, продолжи завтра: Вика", self.tg.texts(ANYA)[0])
        self.assertIsNone(self.link(ANYA, VIKA))

    # --- Ответы на заявки ---

    async def test_block_is_silent_and_reversible(self) -> None:
        await self.pick(ANYA, BORYA)
        await self.tap(BORYA, f"fr_block:{ANYA}")
        self.tg.calls.clear()
        await self.pick(ANYA, BORYA)
        self.assertIn("ждём ответа: Боря", self.tg.texts(ANYA)[0])
        self.assertEqual(self.tg.texts(BORYA), [])
        await self.tap(BORYA, f"fr_accept:{ANYA}")
        self.assertEqual(self.link(ANYA, BORYA).status, "blocked")
        with SessionLocal() as s:
            self.assertEqual(friend_ids(s, ANYA), [])
        await self.pick(BORYA, ANYA)
        self.assertIn(f"fr_accept:{BORYA}", self.buttons(ANYA))
        await self.tap(ANYA, f"fr_accept:{BORYA}")
        self.assertEqual(self.link(ANYA, BORYA).status, "mutual")

    async def test_accept_all_takes_only_what_was_shown(self) -> None:
        with SessionLocal.begin() as s:
            s.add(User(telegram_id=4, first_name="Глеб", created_at_utc=utcnow()))
            s.flush()
            add_link(s, BORYA, ANYA)
            add_link(s, VIKA, ANYA)
            s.flush()
            s.query(FriendLink).update({"created_at_utc": utcnow() - timedelta(minutes=1)})
        await self.tap(ANYA, "my_friends")
        accept_all = next(b for b in self.buttons(ANYA) if b.startswith("fr_all:"))
        shown = datetime(1970, 1, 1) + timedelta(microseconds=int(accept_all.split(":")[1]))
        with SessionLocal.begin() as s, patch("src.services.friends.utcnow", return_value=shown):
            add_link(s, 4, ANYA)  # та же метка времени, что у показанного списка
        await self.tap(ANYA, accept_all)
        self.assertEqual(self.link(ANYA, BORYA).status, "mutual")
        self.assertEqual(self.link(ANYA, VIKA).status, "mutual")
        self.assertEqual(self.link(ANYA, 4).status, "pending")
        self.assertIn("Аня", self.tg.texts(BORYA)[0])

    # --- Перекличка ---

    async def test_roll(self) -> None:
        await self.enter_from_chat(ANYA)
        self.assertIn("пока первый", self.tg.texts(ANYA)[0], "без второго приветствия")
        self.assertIn("Шаг 1 из 2", self.tg.texts(ANYA)[1], "города нет, вопрос последним")
        self.assertEqual(len(self.tg.texts(ANYA)), 2)
        await self.enter_from_chat(GHOST)  # новичок: заодно регистрируется
        hello, shown, step = self.tg.texts(GHOST)
        self.assertIn("Привет", hello)
        self.assertIn("Шаг 1 из 2", step)
        self.assertIn("Аня", shown)
        self.assertNotIn("Боря", shown)
        add = next(b for b in self.buttons(GHOST) if b.startswith("roll_add:"))
        self.assertLessEqual(len(add.encode()), 64)
        await self.tap(GHOST, add)
        self.assertEqual(self.link(GHOST, ANYA).source, "chat")
        self.assertIn(f"fr_accept:{GHOST}", self.buttons(ANYA))
        with SessionLocal.begin() as s:
            self.assertNotIn(str(CHAT), s.query(RollMark).all()[0].chat_key)
            delete_account(s, GHOST)
            self.assertEqual([m.user_id for m in s.query(RollMark)], [ANYA])

    async def test_roll_shows_latest_first(self) -> None:
        for minutes, user_id in ((3, BORYA), (1, VIKA), (2, ANYA)):
            moment = utcnow() - timedelta(minutes=minutes)
            with patch("src.services.rolls.utcnow", return_value=moment), SessionLocal.begin() as s:
                rolls.mark(s, rolls.chat_key(CHAT), user_id)
        with SessionLocal() as s:
            found = rolls.others(s, rolls.chat_key(CHAT), GHOST)
            self.assertEqual([u.telegram_id for u in found], [VIKA, ANYA, BORYA])

    async def test_roll_needs_own_fresh_pass(self) -> None:
        await self.enter_from_chat(ANYA)
        stolen = rolls.make_payload(CHAT, ANYA)
        await self.send(BORYA, text=f"/start {stolen}")
        self.assertIn("устарела", self.tg.texts(BORYA)[0])
        key = rolls.chat_key(CHAT)
        await self.tap(BORYA, f"roll_add:{ANYA}:{key}")
        self.assertIsNone(self.link(BORYA, ANYA))
        mine = rolls.make_payload(CHAT, BORYA)
        with patch("src.services.rolls.utcnow", return_value=utcnow() + timedelta(days=2)):
            self.assertIsNone(rolls.read_payload(mine, BORYA))
        self.assertEqual(rolls.read_payload(mine, BORYA), key)

    async def test_old_marks_disappear_and_chat_can_move(self) -> None:
        with SessionLocal.begin() as s:
            rolls.mark(s, rolls.chat_key(CHAT), ANYA)
        await self.send(BORYA, chat=Chat(id=CHAT, type="group"), migrate_to_chat_id=-777)
        with SessionLocal.begin() as s:
            self.assertTrue(rolls.is_marked(s, rolls.chat_key(-777), ANYA))
            s.query(RollMark).one().created_at_utc = utcnow() - timedelta(days=31)
            s.flush()
            self.assertEqual(rolls.others(s, rolls.chat_key(-777), BORYA), [])
            rolls.purge_old(s)
            self.assertEqual(s.query(RollMark).all(), [])

    async def test_group_hears_only_the_roll(self) -> None:
        group = Chat(id=CHAT, type="supergroup")
        for text in ("лечу в Рим", "/deleteme", "@user2"):
            await self.send(ANYA, chat=group, text=text)
        self.assertEqual(self.tg.calls, [])
        await self.send(GHOST, chat=group, text="/start@TestBot roll")
        self.assertEqual(len(self.tg.texts(CHAT)), 1)
        with SessionLocal() as s:
            self.assertIsNone(s.get(User, GHOST), "в чате никого не регистрируем")

    async def test_start_is_heard_right_after_bot_was_added(self) -> None:
        group = Chat(id=CHAT, type="group")
        with patch("src.middlewares.WINDOW_SECONDS", 60):
            await self.send(ANYA, chat=group, new_chat_members=[
                TgUser(id=7, is_bot=True, first_name="R", username="TestBot")])
            await self.send(ANYA, chat=group, text="/start@TestBot roll")
            await self.send(ANYA, chat=group, text="/start@TestBot roll")
        self.assertEqual(len(self.tg.texts(CHAT)), 1)

    async def test_menu_and_share_buttons(self) -> None:
        await self.tap(ANYA, "roll")
        await self.tap(ANYA, "invite")
        urls = [
            b.url
            for m in self.tg.calls
            if isinstance(m, SendMessage)
            for row in m.reply_markup.inline_keyboard
            for b in row if b.url
        ]
        self.assertIn("startgroup=roll", urls[0])
        self.assertEqual(len(urls), 6)
        self.assertTrue(all("TestBot" in u for u in urls))

    async def test_invite_code_is_not_a_roll(self) -> None:
        self.assertFalse(rolls.is_payload("roll_" + "a" * 17))
        self.assertLessEqual(len(rolls.make_payload(CHAT, 2**52)), 64)

    def test_downgrade_drops_bans(self) -> None:
        with SessionLocal.begin() as s:
            send_request(s, ANYA, BORYA)
            s.flush()
            block_requests(s, BORYA, ANYA)
            self.assertEqual(request_by_id(s, ANYA, BORYA, "picker"), "already_pending")
        with patch("logging.config.fileConfig"):
            command.downgrade(Config("alembic.ini"), "f1c6d9a4b027")
            command.upgrade(Config("alembic.ini"), "head")
        self.assertIsNone(self.link(ANYA, BORYA))


if __name__ == "__main__":
    unittest.main()
