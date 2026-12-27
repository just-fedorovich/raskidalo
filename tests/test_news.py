"""Новинки в меню, «Что нового» и тихое сообщение (ADR-50), без сети."""

import unittest
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests.test_hints import ANYA, MASHA, ME, NAMES, HintsCase, buttons, dp  # isort: skip

from aiogram.types import Chat, Message, Update, User as TgUser

from src import jobs
from src.db.base import SessionLocal
from src.db.models import AnalyticsEvent, User, VisibilitySettings
from src.handlers import news as news_view
from src.services import news
from src.services.analytics import anon_user_id
from src.services.clock import utcnow
from src.services.friends import add_link

news_view.router._parent_router = None
dp.include_router(news_view.router)


class NewsCase(HintsCase):
    def setUp(self) -> None:
        super().setUp()
        now = utcnow()
        self.item = replace(
            next(n for n in news.NEWS if n.key == "shortcut"), at=now - timedelta(days=8),
            letter=news.Letter(now - timedelta(hours=1), "Твоих там {friends}.", "Своих пока нет."),
        )
        self.publish(self.item)
        hour = patch("src.services.news.local_hour", return_value=12)
        self.hour = hour.start()
        self.addCleanup(hour.stop)

    def publish(self, *items: news.News) -> None:
        patcher = patch.object(news, "NEWS", list(items))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def menu(self, user_id: int = ME):
        user = TgUser(id=user_id, is_bot=False, first_name=NAMES[user_id])
        message = Message(message_id=1, date=utcnow(), chat=Chat(id=user_id, type="private"),
                          from_user=user, text="/menu")
        await dp.feed_update(self.bot, Update(update_id=1, message=message))
        return self.sent(user_id)[-1]

    def event(self, kind: str, user_id: int = ME, days: float = 0, key: str = "shortcut") -> None:
        with SessionLocal.begin() as s:
            s.add(AnalyticsEvent(
                event_type=kind, user_id_anon=anon_user_id(user_id), payload_json={"news": key},
                created_at_utc=utcnow() - timedelta(days=days)))

    def events(self, kind: str) -> int:
        with SessionLocal() as s:
            return s.query(AnalyticsEvent).filter_by(event_type=kind).count()


class MenuLineTest(NewsCase):
    async def test_line_stays_all_day_and_counts_once(self) -> None:
        for _ in range(5):
            self.assertIn("🆕", (await self.menu()).text)
        self.assertEqual(self.events(news.SHOWN), 1)

    async def test_line_goes_after_three_days(self) -> None:
        for days in (1, 2):
            self.event(news.SHOWN, days=days)
        self.assertIn("🆕", (await self.menu()).text)
        self.event(news.SHOWN, days=3)
        self.assertNotIn("🆕", (await self.menu()).text)

    async def test_line_goes_after_a_tap(self) -> None:
        self.assertIn("news", buttons((await self.menu()).reply_markup))
        await self.tap(ME, "news")
        self.assertIn(self.item.title, self.sent(ME)[-1].text)
        self.assertNotIn("🆕", (await self.menu()).text)

    async def test_tap_shows_the_news_from_the_line_even_if_it_is_old(self) -> None:
        newer = [replace(self.item, key=f"n{i}", title=f"Новое {i}", line=None) for i in range(4)]
        self.publish(*newer, self.item)
        self.assertIn(self.item.line, (await self.menu()).text)
        await self.tap(ME, "news")
        shown = [m.text for m in self.tg.calls if self.item.title in (getattr(m, "text", None) or "")]
        self.assertTrue(shown)
        self.assertNotIn("🆕", (await self.menu()).text)

    async def test_not_news_for_those_who_came_later(self) -> None:
        self.publish(replace(self.item, at=utcnow() - timedelta(days=20)))
        self.assertNotIn("🆕", (await self.menu()).text)


class LetterTest(NewsCase):
    async def run_job(self) -> None:
        await jobs.tell_news(self.bot)

    async def test_silent_once_and_fits_the_person(self) -> None:
        with SessionLocal.begin() as s:
            add_link(s, ME, MASHA, "mutual")
        await self.run_job()
        await self.run_job()
        (mine,), (alone,) = self.sent(ME), self.sent(ANYA)
        self.assertTrue(mine.disable_notification)
        self.assertEqual(mine.text, "Твоих там 1.")
        self.assertEqual(alone.text, "Своих пока нет.")
        self.assertIn("add_friend", buttons(alone.reply_markup))
        self.assertIn("news_off", buttons(alone.reply_markup))

    async def test_nobody_gets_a_letter_without_approved_text(self) -> None:
        self.publish(replace(self.item, letter=None))
        await self.run_job()
        self.assertEqual(self.tg.calls, [])

    async def test_silence(self) -> None:
        """Кому не пишем: каждому человеку своя причина."""
        cases = {
            "заходил на неделе": lambda: self.event("active", days=6),
            "уже видел": lambda: self.event(news.OPENED, days=7.5),
            "заблокировал": lambda: self.event("bot_blocked", days=8),
            "писали меньше месяца назад": lambda: self.event(news.SENT, days=29, key="old"),
            "две новости без ответа": lambda: [
                self.event(news.SENT, days=d, key=f"old{d}") for d in (31, 61)],
            "только что было другое уведомление": lambda: self.event("trip_prompt_soon", days=1),
            "выключил": self.switch_off,
            "ночь": lambda: setattr(self.hour, "return_value", 23),
        }
        for name, prepare in cases.items():
            with self.subTest(name):
                self.clean_events()
                prepare()
                await self.run_job()
                self.assertEqual(self.sent(ME), [])

    def switch_off(self) -> None:
        with SessionLocal.begin() as s:
            s.get(VisibilitySettings, ME).send_news = False

    def clean_events(self) -> None:
        self.tg.calls.clear()
        self.hour.return_value = 12
        with SessionLocal.begin() as s:
            s.query(AnalyticsEvent).delete()
            s.get(VisibilitySettings, ME).send_news = True
            s.get(User, ME).created_at_utc = utcnow() - timedelta(days=90)

    async def test_first_ten_then_the_rest(self) -> None:
        for user_id in range(100, 110):
            self.person(user_id, created=utcnow() - timedelta(days=9))
        await self.run_job()
        self.assertEqual(self.events(news.SENT), news.TRIAL)
        await self.run_job()
        self.assertEqual(self.events(news.SENT), news.TRIAL)
        with SessionLocal.begin() as s:
            for e in s.query(AnalyticsEvent).filter_by(event_type=news.SENT):
                e.created_at_utc -= news.TRIAL_WAIT
        await self.run_job()
        self.assertEqual(self.events(news.SENT), 14)

    async def test_stops_after_two_blocks(self) -> None:
        for user_id in (MASHA, ANYA):
            self.event(news.SENT, user_id, days=5)
            self.event("bot_blocked", user_id, days=4)
        await self.run_job()
        self.assertEqual(self.sent(ME), [])

    async def test_off_button(self) -> None:
        await self.tap(ME, "news_off")
        with SessionLocal() as s:
            self.assertFalse(s.get(VisibilitySettings, ME).send_news)


if __name__ == "__main__":
    unittest.main()
