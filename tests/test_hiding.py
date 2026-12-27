"""Невидимка на время: выбор срока, предупреждение и выключение.

Запуск: python -m unittest discover -s tests -t .
"""

import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests import test_return_loop as base  # isort: skip

from src import jobs
from src.db.base import SessionLocal
from src.db.models import User, VisibilitySettings
from src.services import hiding
from src.services.viewing import view_user
from tests.test_return_loop import ANYA, BORYA, HAIFA

NOW = datetime(2026, 12, 27, 15, 15)  # 17:15 в Хайфе


class HidingTest(unittest.IsolatedAsyncioTestCase):
    setUpClass = classmethod(base.ReturnLoopTest.setUpClass.__func__)
    tearDownClass = classmethod(base.ReturnLoopTest.tearDownClass.__func__)
    befriend = base.ReturnLoopTest.befriend
    live_in = base.ReturnLoopTest.live_in
    settings = base.ReturnLoopTest.settings
    tap = base.ReturnLoopTest.tap

    def setUp(self) -> None:
        base.ReturnLoopTest.setUp(self)
        self.live_in(ANYA, HAIFA)
        self.at(NOW)

    def at(self, moment: datetime) -> None:
        clock = patch("src.services.hiding.utcnow", return_value=moment)
        clock.start()
        self.addCleanup(clock.stop)

    def row(self) -> VisibilitySettings:
        with SessionLocal() as s:
            return s.get(VisibilitySettings, ANYA)

    def visible(self) -> bool:
        with SessionLocal() as s:
            return view_user(s, s.get(User, ANYA)).city_id is not None

    async def test_term_is_asked_and_forever_stays_possible(self) -> None:
        await self.tap(ANYA, "st_invis")
        self.assertTrue(self.visible())  # срок ещё не выбран
        shown = str(self.tg.calls)
        for data in ("st_hide:day", "st_hide:week", "st_hide:forever", "st_menu"):
            self.assertIn(data, shown)
        await self.tap(ANYA, "st_hide:day")
        self.assertFalse(self.visible())
        self.assertIn("до 28 декабря, 17:15", str(self.tg.calls))
        await self.tap(ANYA, "st_hide:forever")
        self.assertIsNone(self.row().invisible_until_utc)
        self.at(NOW + timedelta(days=400))
        self.tg.calls.clear()
        await jobs.end_hidings(self.bot)
        self.assertEqual((self.tg.calls, self.visible()), ([], False))
        await self.tap(ANYA, "st_invis")  # включённая выключается одним нажатием
        self.assertTrue(self.visible())

    async def test_unknown_term(self) -> None:
        await self.tap(ANYA, "st_hide:year")
        self.assertTrue(self.visible())

    async def test_warned_then_shown(self) -> None:
        await self.tap(ANYA, "st_hide:day")
        self.tg.calls.clear()
        self.at(NOW + timedelta(hours=20))
        await jobs.end_hidings(self.bot)
        self.assertEqual(self.tg.calls, [])
        self.at(NOW + timedelta(hours=21))
        for _ in range(2):  # предупреждаем один раз
            await jobs.end_hidings(self.bot)
        (text,) = self.tg.texts(ANYA)
        self.assertIn("28 декабря, 17:15", text)
        self.assertIn("страну и город", text)
        self.assertNotIn("Хайфа", text)
        self.assertFalse(self.visible())
        self.at(NOW + timedelta(hours=24))
        await jobs.end_hidings(self.bot)
        self.assertTrue(self.visible())
        self.assertIsNone(self.row().invisible_until_utc)

    async def test_extended_from_the_warning(self) -> None:
        await self.tap(ANYA, "st_hide:day")
        self.at(NOW + timedelta(hours=22))
        await jobs.end_hidings(self.bot)
        await self.tap(ANYA, "st_hide:week")
        self.at(NOW + timedelta(hours=30))
        await jobs.end_hidings(self.bot)
        self.assertFalse(self.visible())
        self.assertFalse(self.row().invisible_warned)  # предупредим и о новом сроке

    async def test_never_shown_without_a_warning(self) -> None:
        """Бот лежал и проспал срок: сначала предупредить, показать через час."""
        await self.tap(ANYA, "st_hide:day")
        self.tg.calls.clear()
        late = NOW + timedelta(days=2)
        self.at(late)
        for _ in range(2):
            await jobs.end_hidings(self.bot)
        self.assertEqual(len(self.tg.texts(ANYA)), 1)
        self.assertFalse(self.visible())
        self.at(late + timedelta(hours=1))
        await jobs.end_hidings(self.bot)
        self.assertTrue(self.visible())

    async def test_blocked_bot_does_not_break_the_job(self) -> None:
        await self.tap(ANYA, "st_hide:day")
        self.tg.blocked = {ANYA}
        self.at(NOW + timedelta(hours=22))
        await jobs.end_hidings(self.bot)
        self.at(NOW + timedelta(hours=24))
        await jobs.end_hidings(self.bot)
        self.assertTrue(self.visible())

    async def test_others_are_untouched(self) -> None:
        self.settings(BORYA, invisible_mode=True)  # включил ещё до обновления
        await self.tap(ANYA, "st_hide:day")
        self.at(NOW + timedelta(days=3))
        await jobs.end_hidings(self.bot)
        self.assertEqual(self.tg.texts(BORYA), [])
        with SessionLocal() as s:
            self.assertTrue(s.get(VisibilitySettings, BORYA).invisible_mode)

    def test_ends_by_day(self) -> None:
        zone = ZoneInfo("Asia/Jerusalem")
        for hour in range(24):
            now = datetime(2026, 12, 27, hour, 40)
            for term in (timedelta(days=1), timedelta(days=7)):
                with self.subTest(hour=hour, term=term):
                    end = hiding._end(now, term, zone)
                    self.assertTrue(timedelta() <= end - now - term + timedelta(minutes=1))
                    self.assertLess(end - now - term, timedelta(hours=16))
                    local = end.replace(tzinfo=timezone.utc).astimezone(zone)
                    self.assertIn(local.hour, range(12, 21))


if __name__ == "__main__":
    unittest.main()
