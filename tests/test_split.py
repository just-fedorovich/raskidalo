"""Разделение базы одной кнопкой и бот с двумя базами (ADR-23).

По умолчанию вторая база тоже SQLite. В CI и перед разделением проверяем
на PostgreSQL: RU_TEST_DATABASE_URL=postgresql://... (база будет очищена).
"""

import os
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests import (  # isort: skip
    test_contacts,
    test_regions,
    test_return_loop,
    test_trips,
    test_webapp,
)
from tests.test_regions import DAVID, IVAN, MAYA, NAMES, OLGA, RU  # isort: skip

import unittest

from aiogram import Dispatcher
from aiogram.types import CallbackQuery, Chat, Message, Update, User as TgUser
from alembic import command
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError

import src.db.models as models
from scripts import split_regions
from src import jobs
from src.db import split
from src.db.base import Base, SessionLocal, engine
from src.middlewares import UNAVAILABLE, RegionMiddleware
from src.services import account, analytics, friends, residence, users, viewing
from src.services.clock import utcnow

_tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
RU_URL = os.getenv("RU_TEST_DATABASE_URL") or (
    f"sqlite:///{Path(_tmp.name).as_posix()}/ru.sqlite"
)
HAIFA, MOSCOW = 1, 2


def wipe(ru) -> None:
    split.deactivate()
    Base.metadata.drop_all(ru)
    with ru.begin() as c:
        c.execute(text("DROP TABLE IF EXISTS alembic_version"))
    with SessionLocal.begin() as s:
        for table in reversed(Base.metadata.sorted_tables):
            s.execute(table.delete())


def dump(bind) -> dict[str, list]:
    with bind.connect() as c:
        return {
            name: sorted(map(repr, c.execute(select(table)).tuples()))
            for name, table in Base.metadata.tables.items()
        }


class SplitCase(unittest.TestCase):
    """Выдуманные люди: двое в Москве, двое в Хайфе, дружбы через границу."""

    def setUp(self) -> None:
        test_regions.alembic(command.upgrade, "head")
        self.ru = split.make_ru_engine(RU_URL)
        for target, name, value in (
            (analytics, "ANALYTICS_SALT", "salt"),
            (split.settings, "ANALYTICS_SALT", "salt"),
            (split.settings, "RU_DATABASE_URL", RU_URL),
            (split.settings, "SPLIT_REGIONS", "on"),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        wipe(self.ru)
        self.addCleanup(self.ru.dispose)
        self.addCleanup(wipe, self.ru)
        with SessionLocal.begin() as s:
            test_regions.fill(s)
        self.before = dump(engine)

    def press(self, action: str = "on") -> None:
        with patch.object(split.settings, "SPLIT_REGIONS", action):
            split_regions.run()

    def split_and_start(self) -> None:
        self.press()
        split.start_regions()
        self.assertIsNotNone(split.ru_engine)
        self.assertFalse(split.suspended())

    def people(self, bind) -> set[int]:
        with bind.connect() as c:
            return set(c.scalars(select(models.User.telegram_id)))


class ButtonTest(SplitCase):
    def test_nothing_is_left_on_the_wrong_side(self) -> None:
        self.split_and_start()
        self.assertEqual(self.people(self.ru), RU)
        self.assertEqual(self.people(engine), set(NAMES) - RU)
        raw = Path(engine.url.database).read_bytes()
        in_ru = repr(dump(self.ru))
        for user_id, name in NAMES.items():
            found = name.encode() in raw or user_id.to_bytes(6, "big") in raw
            self.assertEqual(found, user_id not in RU, f"{name} в основной базе")
            self.assertEqual(name in in_ru, user_id in RU, f"{name} в базе РФ")
            self.assertEqual(str(user_id) in in_ru, user_id in RU, f"{name} в базе РФ")
            self.assertEqual(analytics.anon_user_id(user_id) in in_ru, user_id in RU)
        self.assertEqual(dump(self.ru)["region_people"], [])
        # Второе нажатие и обычный перезапуск ничего не меняют.
        state = dump(engine), dump(self.ru)
        split.deactivate()
        self.press()
        self.press("")
        self.assertEqual((dump(engine), dump(self.ru)), state)

    def test_friends_see_each_other_across_the_border(self) -> None:
        self.split_and_start()
        with SessionLocal.begin() as s:
            self.assertCountEqual(friends.friend_ids(s, DAVID), [IVAN, MAYA])
            self.assertCountEqual(friends.friend_ids(s, IVAN), [OLGA, DAVID])
            self.assertEqual(
                [v.user.telegram_id for v in viewing.find_friends(s, DAVID, "ivan")], [IVAN]
            )
            self.assertEqual(friends.find_user_by_username(s, "nick_Olga_ru").telegram_id, OLGA)
            self.assertTrue(friends.accept_request(s, OLGA, MAYA))
        with SessionLocal.begin() as s:
            self.assertIn(OLGA, friends.friend_ids(s, MAYA))
            self.assertTrue(friends.remove_friend(s, DAVID, IVAN))
            self.assertTrue(account.delete_account(s, OLGA))
        with SessionLocal() as s:
            self.assertEqual(friends.friend_ids(s, IVAN), [])
            self.assertEqual(friends.friend_ids(s, MAYA), [DAVID])
        self.assertEqual(dump(self.ru)["friend_links"], [])
        self.assertEqual(len(dump(self.ru)["ru_stays"]), 1)

    def test_undo_brings_everything_back(self) -> None:
        self.split_and_start()
        split.deactivate()
        self.press("undo")
        self.assertFalse(split.is_split(engine))
        self.assertEqual(dump(engine), self.before)
        self.assertEqual(self.people(self.ru), set())
        split.deactivate()
        self.split_and_start()  # и можно разделить снова
        self.assertEqual(self.people(self.ru), RU)

    def test_check_changes_nothing(self) -> None:
        self.press("")
        self.assertEqual(dump(engine), self.before)
        self.assertFalse(split.is_split(engine))

    def test_failure_leaves_one_working_base(self) -> None:
        with self.subTest("сервер РФ оборвался при копировании"):
            with patch.object(split, "sync_shared", side_effect=OSError), self.assertRaises(OSError):
                self.press()
        with self.subTest("скопировалось не то"):
            real = split_regions._read

            def spoiled(connection, table, condition):
                rows = real(connection, table, condition)
                if connection.engine is not engine and table.name == "trips":
                    rows = rows[1:]
                return rows

            with patch.object(split_regions, "_read", spoiled), self.assertRaises(RuntimeError):
                self.press()
        with self.subTest("сбой на последнем шаге"):
            with patch.object(split, "person_hash", side_effect=OSError), self.assertRaises(OSError):
                self.press()
        self.assertEqual(dump(engine), self.before)
        self.assertFalse(split.connect_regions())
        self.split_and_start()  # следующая попытка начинается с чистого листа
        self.assertEqual(self.people(self.ru), RU)

    def test_foreign_people_in_ru_base_stop_the_button(self) -> None:
        with patch.object(split_regions, "_read", side_effect=OSError), self.assertRaises(OSError):
            self.press()
        Base.metadata.create_all(self.ru)
        with self.ru.begin() as c:
            c.execute(models.User.__table__.insert().values(telegram_id=5, created_at_utc=utcnow()))
        with self.assertRaises(RuntimeError):
            self.press()
        self.assertEqual(self.people(self.ru), {5})
        self.assertEqual(dump(engine), self.before)

    def test_wrong_settings_do_not_start_the_bot(self) -> None:
        self.press()
        with patch.object(split.settings, "RU_DATABASE_URL", ""), self.assertRaises(RuntimeError):
            split.connect_regions()
        with patch.object(split.settings, "ANALYTICS_SALT", "other"), self.assertRaises(RuntimeError):
            split.connect_regions()
        with self.assertRaises(RuntimeError):
            split.make_ru_engine("postgresql://u:p@db.example.ru/raskidalo")

    def test_migrations_reach_both_bases(self) -> None:
        self.press()
        with self.ru.begin() as c:
            c.execute(text("UPDATE alembic_version SET version_num = 'f1b6d94a7c02'"))
            for name in ("friend_links", "ru_stays", "region_people", "roll_marks"):
                c.execute(text(f"DROP TABLE {name}"))
            c.execute(text("ALTER TABLE visibility_settings DROP COLUMN findable"))
            c.execute(text(
                "CREATE TABLE friendships (user_a_id BIGINT, user_b_id BIGINT, status VARCHAR(16),"
                " created_at_utc TIMESTAMP, source VARCHAR(16), mutual_at_utc TIMESTAMP)"
            ))
        test_regions.alembic(command.upgrade, "head")
        self.assertEqual(split.version_of(self.ru), split.version_of(engine))
        with self.assertRaises(RuntimeError):  # откат схемы стёр бы список людей РФ
            test_regions.alembic(command.downgrade, "f1b6d94a7c02")
        test_regions.alembic(command.upgrade, "head")  # отказ был на второй миграции из двух


class MovingTest(SplitCase):
    def setUp(self) -> None:
        super().setUp()
        self.split_and_start()

    def go(self, user_id: int, city_id: int) -> None:
        from src.services.locations import set_location

        code = {HAIFA: "IL", MOSCOW: "RU"}[city_id]
        residence.prepare_move(user_id, code)
        with SessionLocal.begin() as s:
            set_location(s, user_id, s.get(models.City, city_id))

    def test_city_decides_the_base(self) -> None:
        self.go(DAVID, MOSCOW)
        self.go(IVAN, HAIFA)
        self.assertEqual(self.people(self.ru), {OLGA, DAVID})
        self.assertEqual(self.people(engine), {IVAN, MAYA})
        with SessionLocal() as s:
            self.assertCountEqual(friends.friend_ids(s, DAVID), [IVAN, MAYA])
            self.assertEqual(s.get(models.Location, DAVID).city_id, MOSCOW)
            # Поездка и статистика уехали вместе с человеком.
            self.assertEqual(len(s.scalars(select(models.Trip)).all()), 4)
        self.assertNotIn(str(IVAN), repr(dump(self.ru)))
        self.assertNotIn(str(DAVID), repr(dump(engine)))
        self.go(IVAN, MOSCOW)
        self.go(DAVID, HAIFA)
        self.assertEqual(self.people(self.ru), RU)

    def test_newcomer_name_waits_for_the_city(self) -> None:
        with SessionLocal.begin() as s:
            self.assertTrue(users.register_user(s, 5, "Newcomer", "nick5"))
        self.assertNotIn("Newcomer", repr(dump(engine)))
        self.go(5, MOSCOW)
        with SessionLocal.begin() as s:
            users.update_name(s, 5, "Newcomer", "nick5")
        self.assertIn("Newcomer", repr(dump(self.ru)))
        self.assertNotIn("Newcomer", repr(dump(engine)))

    def test_forgotten_move_is_an_error(self) -> None:
        from src.services.locations import set_location

        with self.assertRaises(RuntimeError), SessionLocal.begin() as s:
            set_location(s, DAVID, s.get(models.City, MOSCOW))

    def test_broken_move_keeps_a_person_in_one_base(self) -> None:
        for person, city in ((DAVID, MOSCOW), (IVAN, HAIFA)):
            for step in ("_copy", "_erase", "_note"):
                for call in (1, 2, 3):
                    with self.subTest(person=NAMES[person], step=step, call=call):
                        real, seen = getattr(split, step), []

                        def broken(*args, real=real, seen=seen, call=call):
                            seen.append(1)
                            if len(seen) == call:
                                raise OSError
                            return real(*args)

                        with patch.object(split, step, broken):
                            try:
                                self.go(person, city)
                            except OSError:
                                pass
                        split.start_regions()  # перезапуск после сбоя
                        ru, main = self.people(self.ru), self.people(engine)
                        self.assertEqual(ru & main, set())
                        self.assertEqual(ru | main, set(NAMES))
                        with SessionLocal() as s:
                            self.assertEqual(len(friends.friend_ids(s, person)), 2)
                        self.go(person, {DAVID: HAIFA, IVAN: MOSCOW}[person])

    def test_main_base_restored_from_older_copy(self) -> None:
        with SessionLocal() as s:
            old = {t: [dict(r) for r in s.connection(bind_arguments={"shard_id": "main"})
                       .execute(select(t)).mappings()] for t in Base.metadata.sorted_tables}
        self.go(DAVID, MOSCOW)
        with engine.begin() as c:
            for table in reversed(Base.metadata.sorted_tables):
                c.execute(table.delete())
            for table, rows in old.items():
                if rows:
                    c.execute(table.insert(), rows)
        split.start_regions()
        self.assertEqual(self.people(self.ru), {*RU, DAVID})
        self.assertEqual(self.people(engine), {MAYA})
        with SessionLocal() as s:
            self.assertCountEqual(friends.friend_ids(s, DAVID), [IVAN, MAYA])

    def test_half_a_year_keeps_a_person_in_ru(self) -> None:
        today = utcnow().date()
        with SessionLocal.begin() as s:
            stay = s.scalar(select(models.RuStay).where(models.RuStay.user_id == IVAN))
            s.delete(stay)
            s.add(models.RuStay(user_id=IVAN, started_on=today - timedelta(days=184)))
        self.go(IVAN, HAIFA)
        self.assertEqual(split.region_of(IVAN), split.RU)
        self.assertEqual(residence.reconsider(today), 0)
        with patch.object(residence, "utcnow", lambda: utcnow() + timedelta(days=185)):
            self.assertEqual(residence.reconsider(today + timedelta(days=185)), 1)
        self.assertEqual(self.people(self.ru), {OLGA})

    def test_half_changed_friendship_is_repaired(self) -> None:
        link = models.FriendLink.__table__
        with engine.begin() as c:
            # Майя и Ольга: принятие дошло только до основной базы.
            c.execute(link.update().where(link.c.owner_id == MAYA, link.c.status == "pending")
                      .values(status="mutual", mutual_at_utc=utcnow()))
            # Давид и Иван: удаление дошло только до основной базы.
            with self.ru.connect() as ru:
                ids = ru.scalars(select(link.c.link_id).where(link.c.owner_id == IVAN)).all()
            c.execute(link.delete().where(link.c.owner_id == DAVID, link.c.link_id.in_(ids)))
        split.settle()
        with SessionLocal() as s:
            self.assertIn(MAYA, friends.friend_ids(s, OLGA))
            self.assertEqual(friends.friend_ids(s, IVAN), [OLGA])
        self.assertEqual(len(dump(self.ru)["friend_links"]), 3)

    def test_total_over_both_bases_is_refused(self) -> None:
        with SessionLocal() as s:
            with self.assertRaises(RuntimeError):
                s.scalar(select(func.count(models.User.telegram_id)))
            with self.assertRaises(RuntimeError):
                s.scalars(select(models.User).limit(1))
            mine = select(func.count(models.Trip.id)).where(models.Trip.user_id == IVAN)
            self.assertEqual(s.scalar(mine), 1)


class OutageTest(MovingTest, unittest.IsolatedAsyncioTestCase):
    """Сервер РФ пропал: остальные работают, люди из РФ видят объяснение."""

    test_city_decides_the_base = None
    test_forgotten_move_is_an_error = None
    test_newcomer_name_waits_for_the_city = None
    test_broken_move_keeps_a_person_in_one_base = None
    test_half_a_year_keeps_a_person_in_ru = None
    test_main_base_restored_from_older_copy = None
    test_half_changed_friendship_is_repaired = None
    test_total_over_both_bases_is_refused = None

    async def tap(self, user_id: int, data: str) -> list[str]:
        self.tg.calls.clear()
        message = Message(message_id=1, date=0, chat=Chat(id=user_id, type="private"), text="x")
        callback = CallbackQuery(
            id="1", chat_instance="1", data=data, message=message,
            from_user=TgUser(id=user_id, is_bot=False, first_name="x"),
        )
        await self.dp.feed_update(self.bot, Update(update_id=1, callback_query=callback))
        return [c.text for c in self.tg.calls if getattr(c, "text", None)]

    async def test_outage(self) -> None:
        self.tg = test_return_loop.FakeTelegram()
        self.bot = test_return_loop.Bot("1:test", session=self.tg)
        self.dp = Dispatcher()
        self.dp.update.middleware(RegionMiddleware())

        @self.dp.callback_query()
        async def names(callback: CallbackQuery) -> None:
            with SessionLocal() as s:
                found = friends.list_friends(s, callback.from_user.id)
                await callback.answer(", ".join(sorted(u.first_name for u in found)))

        self.assertEqual(await self.tap(DAVID, "x"), ["Ivan_ru, Maya_il"])
        self.assertEqual(await self.tap(IVAN, "x"), ["David_il, Olga_ru"])

        lost = OperationalError("SELECT", {}, Exception("connection lost"))

        def down(*_):
            split._suspended = True  # то же делает _on_ru_error
            raise lost

        lost_engine = split.ru_engine

        def connect(this, *args, **kwargs):
            return down() if this is lost_engine else ENGINE_CONNECT(this, *args, **kwargs)

        with patch.object(engine.__class__, "connect", connect):
            # Обрыв прямо на запросе: Давид получает ответ без людей из РФ.
            self.assertEqual(await self.tap(DAVID, "x"), ["Maya_il"])
            self.assertEqual(await self.tap(IVAN, "x"), [UNAVAILABLE])
            self.assertEqual(await self.tap(DAVID, "x"), ["Maya_il"])
            with self.assertRaises(split.RegionUnavailable):
                self.go(MAYA, MOSCOW)
            await jobs.keep_regions(self.bot)
            self.assertTrue(split.suspended())
        await jobs.keep_regions(self.bot)
        self.assertFalse(split.suspended())
        self.assertEqual(await self.tap(DAVID, "x"), ["Ivan_ru, Maya_il"])


ENGINE_CONNECT = engine.__class__.connect


class InTwoBases:
    """Все прежние сценарии бота ещё раз, но часть людей живёт в базе РФ."""

    ru_people: set[int] = set()

    @classmethod
    def setUpClass(cls) -> None:
        test_trips.handlers.router._parent_router = None  # роутер один на все классы
        super().setUpClass()

    @classmethod
    def tearDownClass(cls) -> None:
        super().tearDownClass()
        test_trips.handlers.router._parent_router = None

    def setUp(self) -> None:
        self.ru = split.make_ru_engine(RU_URL)
        self.addCleanup(self.ru.dispose)
        self.addCleanup(wipe, self.ru)
        wipe(self.ru)
        super().setUp()
        with engine.connect() as main, self.ru.begin() as ru:
            split_regions._prepare(ru, main)
        # Кто где, решает тест, а не город: так граница есть в каждом сценарии.
        rule = patch.object(residence, "home_region", lambda country, days, current: current)
        rule.start()
        self.addCleanup(rule.stop)
        split.activate(self.ru)
        for user_id in self.ru_people:
            split.move_person(user_id, split.RU)
        self.assertEqual(
            {u for u in self.ru_people if split.region_of(u) == split.RU}, self.ru_people
        )

    def count(self) -> int:
        with SessionLocal() as s:
            return len(s.scalars(select(models.Trip)).all())


class ReturnLoopFriendInRu(InTwoBases, test_return_loop.ReturnLoopTest):
    ru_people = {test_return_loop.BORYA}


class ReturnLoopMeInRu(InTwoBases, test_return_loop.ReturnLoopTest):
    ru_people = {test_return_loop.ANYA}


class TripsFriendsInRu(InTwoBases, test_trips.TripsTest):
    ru_people = {test_trips.BORYA, test_trips.VIKA}


class TripsMeInRu(InTwoBases, test_trips.TripsTest):
    ru_people = {test_trips.ANYA}


class ContactsFriendsInRu(InTwoBases, test_contacts.ContactsTest):
    ru_people = {test_contacts.BORYA}
    test_downgrade_drops_bans = None  # откат схемы, к двум базам не относится


class ContactsMeInRu(InTwoBases, test_contacts.ContactsTest):
    ru_people = {test_contacts.ANYA}
    test_downgrade_drops_bans = None


if __name__ == "__main__":
    unittest.main()


class WebappFriendsInRu(InTwoBases, test_webapp.WebappTest):
    ru_people = {test_webapp.VIKA, test_webapp.GLEB}


class WebappMeInRu(InTwoBases, test_webapp.WebappTest):
    ru_people = {test_webapp.ANYA}
