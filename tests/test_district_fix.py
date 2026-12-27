"""При выкладке ADR-47 район в городе человека заменяется городом."""

import unittest
from datetime import date, timedelta
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests import test_return_loop as base  # isort: skip
from tests import test_split

from aiogram import Bot
from sqlalchemy import select

from src import jobs
from src.db import split
from src.db.base import SessionLocal
from src.db.models import AnalyticsEvent, City, Location, Trip
from src.services import cities
from src.services.clock import utcnow
from tests.test_return_loop import ANYA, BORYA, HAIFA, MOSCOW, VIKA, FakeTelegram

KUNTSEVO = 77


class DistrictFixTest(unittest.IsolatedAsyncioTestCase):
    setUpClass = base.ReturnLoopTest.__dict__["setUpClass"]
    tearDownClass = base.ReturnLoopTest.__dict__["tearDownClass"]
    befriend = base.ReturnLoopTest.befriend
    live_in = base.ReturnLoopTest.live_in
    tap = base.ReturnLoopTest.tap

    def setUp(self) -> None:
        with SessionLocal.begin() as s:
            s.query(Trip).delete()
            s.query(AnalyticsEvent).delete()
        base.ReturnLoopTest.setUp(self)
        for target, name, value in (
            (cities, "_districts", {KUNTSEVO: MOSCOW}),
            (jobs, "_districts_fixed", False),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        with SessionLocal.begin() as s:
            s.add(City(id=KUNTSEVO, country_code="RU", name_ru="Кунцево", name_en="Kuntsevo",
                       latitude=0, longitude=0, timezone_iana="Europe/Moscow"))

    def tearDown(self) -> None:
        with SessionLocal.begin() as s:
            s.query(Trip).delete()

    def place(self, user_id: int) -> Location:
        with SessionLocal() as s:
            return s.get(Location, user_id)

    async def test_city_is_fixed_and_told_once(self) -> None:
        self.befriend(ANYA, BORYA)
        self.live_in(ANYA, KUNTSEVO, days_ago=3)
        self.live_in(BORYA, MOSCOW)
        self.live_in(VIKA, HAIFA)
        before = self.place(ANYA).updated_at_utc
        await jobs.fix_districts(self.bot)
        after = self.place(ANYA)
        self.assertEqual((after.city_id, after.country_code), (MOSCOW, "RU"))
        self.assertEqual(after.updated_at_utc, before)
        (text,) = self.tg.texts(ANYA)
        self.assertIn("теперь это Москва, Россия", text)
        self.assertIn("«Кунцево»", text)
        # Человек не переезжал: друзьям и остальным ничего не пишем.
        await jobs.announce_arrivals(self.bot)
        self.assertEqual(self.tg.texts(BORYA) + self.tg.texts(VIKA), [])
        # После перезапуска второй раз не пишем.
        with patch.object(jobs, "_districts_fixed", False):
            await jobs.fix_districts(self.bot)
        self.assertEqual(len(self.tg.texts(ANYA)), 1)

    async def test_blocked_bot_does_not_stop_the_rest(self) -> None:
        self.live_in(ANYA, KUNTSEVO)
        self.live_in(BORYA, KUNTSEVO)
        self.tg.blocked = {ANYA}
        await jobs.fix_districts(self.bot)
        self.assertEqual(self.place(ANYA).city_id, MOSCOW)
        self.assertEqual(len(self.tg.texts(BORYA)), 1)

    async def test_night_message_is_silent(self) -> None:
        self.live_in(ANYA, KUNTSEVO)
        with patch.object(jobs, "local_hour", return_value=3):
            await jobs.fix_districts(self.bot)
        self.assertTrue(self.tg.calls[0].disable_notification)

    async def test_new_arrival_is_still_announced(self) -> None:
        """Приехал пять минут назад: друзья узнают про Москву, а не Кунцево."""
        self.befriend(ANYA, BORYA)
        self.live_in(BORYA, MOSCOW)
        self.live_in(ANYA, HAIFA)
        with SessionLocal.begin() as s:
            base.set_location(s, ANYA, s.get(City, KUNTSEVO))
        await jobs.fix_districts(self.bot)
        self.assertIsNotNone(self.place(ANYA).announce_at_utc)
        self.assertEqual(self.place(ANYA).announced_city_id, HAIFA)

    async def test_trips_are_fixed_silently(self) -> None:
        self.live_in(ANYA, HAIFA)
        day = date.today() + timedelta(days=10)
        with SessionLocal.begin() as s:
            for city_id, home_id in ((KUNTSEVO, HAIFA), (HAIFA, KUNTSEVO), (MOSCOW, KUNTSEVO)):
                s.add(Trip(user_id=ANYA, city_id=city_id, home_city_id=home_id, date_from=day,
                           date_to=day, created_at_utc=utcnow()))
        await jobs.fix_districts(self.bot)
        with SessionLocal() as s:
            found = [tuple(r) for r in s.execute(
                select(Trip.city_id, Trip.home_city_id).order_by(Trip.id))]
        self.assertEqual(found, [(MOSCOW, HAIFA), (HAIFA, MOSCOW), (MOSCOW, None)])
        self.assertEqual(self.tg.calls, [])

    async def test_old_button_leads_to_the_city(self) -> None:
        await self.tap(ANYA, f"pick_city:{KUNTSEVO}")
        self.assertEqual(self.place(ANYA).city_id, MOSCOW)


class SplitDistrictFixTest(test_split.SplitCase, unittest.IsolatedAsyncioTestCase):
    async def test_person_in_ru_base(self) -> None:
        with SessionLocal.begin() as s:
            s.add(City(id=KUNTSEVO, country_code="RU", name_ru="Кунцево", name_en="Kuntsevo",
                       latitude=0, longitude=0, timezone_iana="Europe/Moscow"))
            s.flush()
            s.get(Location, test_split.IVAN).city_id = KUNTSEVO
        self.split_and_start()
        tg = FakeTelegram()
        with (
            patch.object(cities, "_districts", {KUNTSEVO: test_split.MOSCOW}),
            patch.object(jobs, "_districts_fixed", False),
        ):
            await jobs.fix_districts(Bot("1:test", session=tg))
        self.assertEqual(split.region_of(test_split.IVAN), split.RU)
        with SessionLocal() as s:
            self.assertEqual(s.get(Location, test_split.IVAN).city_id, test_split.MOSCOW)
        self.assertEqual(len(tg.texts(test_split.IVAN)), 1)
        self.assertEqual(len(tg.calls), 1)


if __name__ == "__main__":
    unittest.main()
