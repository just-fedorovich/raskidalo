"""Поездки (Этап 12): разбор фраз и сценарии через диспетчер, без сети."""

import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests.test_return_loop import FakeTelegram  # isort: skip

from aiogram import Bot, Dispatcher
from aiogram.methods import SendMessage, SendPhoto
from aiogram.types import CallbackQuery, Chat, Message, Update, User as TgUser
from alembic import command
from alembic.config import Config

from src import jobs
from src.db.base import SessionLocal
from src.db.models import (
    City,
    Country,
    Friendship,
    Location,
    Trip,
    User,
    VisibilitySettings,
)
from src.handlers import trips as handlers
from src.services import cities, trips
from src.services.account import delete_account
from src.services.clock import utcnow
from src.services.trip_parse import parse_trip, place_candidates

ANYA, BORYA, VIKA, GLEB = 1, 2, 3, 4
NAMES = {ANYA: "Аня", BORYA: "Боря", VIKA: "Вика", GLEB: "Глеб"}
# id — настоящие, из GeoNames: по ним работают население и прозвища городов.
HAIFA, TBILISI, RUSTAVI, BATUMI = 294801, 611717, 612287, 615532
MOSCOW, MOSCOW_US, PITER, ROME, YEREVAN = 524901, 5601538, 498817, 3169070, 616052
CITIES = (
    (HAIFA, "IL", "Хайфа", "Haifa", 32.81, 34.99, "Asia/Jerusalem"),
    (TBILISI, "GE", "Тбилиси", "Tbilisi", 41.69, 44.83, "Asia/Tbilisi"),
    (RUSTAVI, "GE", "Рустави", "Rustavi", 41.55, 44.99, "Asia/Tbilisi"),
    (BATUMI, "GE", "Батуми", "Batumi", 41.64, 41.64, "Asia/Tbilisi"),
    (MOSCOW, "RU", "Москва", "Moscow", 55.75, 37.62, "Europe/Moscow"),
    (MOSCOW_US, "US", "Москва", "Moscow", 46.73, -117.0, "America/Los_Angeles"),
    (PITER, "RU", "Санкт-Петербург", "Saint Petersburg", 59.94, 30.31, "Europe/Moscow"),
    (ROME, "IT", "Рим", "Rome", 41.89, 12.51, "Europe/Rome"),
    (YEREVAN, "AM", "Ереван", "Yerevan", 40.18, 44.51, "Asia/Yerevan"),
)
TODAY = date(2026, 12, 26)  # суббота


class ParseTest(unittest.TestCase):
    def test_dates(self) -> None:
        cases = {
            "лечу в Тбилиси 3–7 января": ((2027, 1, 3), (2027, 1, 7)),
            "в Москву с 28 декабря по 3 января": ((2026, 12, 28), (2027, 1, 3)),
            "Рим, 28-3 января": ((2026, 12, 28), (2027, 1, 3)),
            "24-28 декабря Рим": ((2026, 12, 24), (2026, 12, 28)),
            "1-5 декабря Рим": ((2027, 12, 1), (2027, 12, 5)),
            "03.01-07.01 Хайфа": ((2027, 1, 3), (2027, 1, 7)),
            "Рим 3-7.01.2027": ((2027, 1, 3), (2027, 1, 7)),
            "лечу 3 января в Рим до 7 января": ((2027, 1, 3), (2027, 1, 7)),
            "буду в Риме завтра на неделю": ((2026, 12, 27), (2027, 1, 2)),
            "в Рим через неделю на 5 дней": ((2027, 1, 2), (2027, 1, 6)),
            "в Рим на выходные": ((2026, 12, 26), (2026, 12, 27)),
            "в Рим на следующие выходные": ((2027, 1, 2), (2027, 1, 3)),
            "в Рим на новый год": ((2026, 12, 31), (2027, 1, 1)),
            "на Бали в феврале": ((2027, 2, 1), (2027, 2, 28)),
        }
        for text, (first, last) in cases.items():
            with self.subTest(text):
                parsed = parse_trip(text, TODAY)
                self.assertEqual(
                    (parsed.date_from, parsed.date_to), (date(*first), date(*last))
                )

    def test_open_end_and_problems(self) -> None:
        parsed = parse_trip("в Рим 5 февраля", TODAY)
        self.assertEqual((parsed.date_from, parsed.date_to), (date(2027, 2, 5), None))
        for text, problem in {
            "31 февраля Рим": "invalid",
            "1.01.2020-3.01.2020 Рим": "past",
            "Рим 1 марта 2029": "far",
            "с 1 января по 1 сентября Рим": "long",
        }.items():
            with self.subTest(text):
                self.assertEqual(parse_trip(text, TODAY).problem, problem)


class TripsTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with patch("logging.config.fileConfig"):
            config = Config("alembic.ini")
            command.upgrade(config, "head")
            command.downgrade(config, "c4e7a1b92d30")
            command.upgrade(config, "head")
        cls.dp = Dispatcher()
        cls.dp.include_router(handlers.router)

    def setUp(self) -> None:
        cities._index = cities._loose_index = cities._coords = None
        with SessionLocal.begin() as s:
            for model in (
                Trip, Friendship, VisibilitySettings, Location, User, City, Country,
            ):
                s.query(model).delete()
        with SessionLocal.begin() as s:
            for code, name in (
                ("IL", "Израиль"), ("GE", "Грузия"), ("RU", "Россия"),
                ("US", "США"), ("IT", "Италия"), ("AM", "Армения"),
            ):
                s.add(Country(code=code, name_ru=name, name_en=code))
            s.flush()
            for city_id, code, name, name_en, lat, lon, tz in CITIES:
                s.add(
                    City(
                        id=city_id, country_code=code, name_ru=name, name_en=name_en,
                        latitude=lat, longitude=lon, timezone_iana=tz,
                    )
                )
            for user_id, name in NAMES.items():
                s.add(
                    User(
                        telegram_id=user_id, first_name=name,
                        username=f"user{user_id}", created_at_utc=utcnow(),
                    )
                )
                s.add(VisibilitySettings(user_id=user_id))
            s.flush()
            for friend in (BORYA, VIKA, GLEB):
                s.add(
                    Friendship(
                        user_a_id=ANYA, user_b_id=friend, status="mutual",
                        created_at_utc=utcnow(),
                    )
                )
        self.tg = FakeTelegram()
        self.bot = Bot("1:test", session=self.tg)
        self.today = utcnow().date()
        self.first = self.today + timedelta(days=30)
        self.last = self.first + timedelta(days=4)
        self.dates = f"{self.first:%d.%m.%Y}-{self.last:%d.%m.%Y}"
        # Напоминания и вопросы зависят от часа — держим полдень.
        noon = patch.object(
            trips, "city_now",
            lambda city: datetime.combine(self.today, datetime.min.time()).replace(hour=12),
        )
        noon.start()
        self.addCleanup(noon.stop)

    # --- помощники ---

    def live(self, user_id: int, city_id: int) -> None:
        with SessionLocal.begin() as s:
            code = s.get(City, city_id).country_code
            s.merge(
                Location(
                    user_id=user_id, country_code=code, city_id=city_id,
                    updated_at_utc=utcnow(),
                )
            )

    def add_trip(self, user_id: int, city_id: int, shift: int = 0, days: int = 5) -> int:
        first = self.first + timedelta(days=shift)
        with SessionLocal.begin() as s:
            trip, _ = trips.create_trip(
                s, user_id, s.get(City, city_id), first, first + timedelta(days=days - 1)
            )
            return trip.id

    def hide(self, user_id: int, **values) -> None:
        with SessionLocal.begin() as s:
            for key, value in values.items():
                setattr(s.get(VisibilitySettings, user_id), key, value)

    async def say(self, user_id: int, text: str) -> None:
        user = TgUser(id=user_id, is_bot=False, first_name=NAMES[user_id])
        message = Message(
            message_id=1, date=utcnow(), text=text, from_user=user,
            chat=Chat(id=user_id, type="private"),
        )
        await self.dp.feed_update(self.bot, Update(update_id=1, message=message))

    async def press(self, user_id: int, data: str) -> None:
        user = TgUser(id=user_id, is_bot=False, first_name=NAMES[user_id])
        message = Message(
            message_id=1, date=utcnow(), text="x",
            chat=Chat(id=user_id, type="private"),
        )
        query = CallbackQuery(
            id="1", from_user=user, chat_instance="1", data=data, message=message
        )
        await self.dp.feed_update(self.bot, Update(update_id=1, callback_query=query))

    def photos(self) -> list[SendPhoto]:
        return [c for c in self.tg.calls if isinstance(c, SendPhoto)]

    def said(self, user_id: int) -> str:
        return "\n".join(
            c.text for c in self.tg.calls
            if isinstance(c, SendMessage) and c.chat_id == user_id
        )

    def count(self) -> int:
        with SessionLocal() as s:
            return s.query(Trip).count()

    # --- сценарии ---

    def test_places(self) -> None:
        cases = {
            "лечу в москву": [MOSCOW], "буду в риме": [ROME], "еду в питер": [PITER],
            "в санкт-петербурге": [PITER], "из хайфы в тбилиси": [TBILISI],
            "тбилисси": [TBILISI], "в ереване с друзьями": [YEREVAN],
        }
        with SessionLocal() as s:
            for text, expected in cases.items():
                with self.subTest(text):
                    found, _ = cities.find_places(s, place_candidates(text))
                    self.assertEqual([c.id for c in found], expected)
            _, country = cities.find_places(s, place_candidates("в грузию"))
            self.assertEqual(country.code, "GE")

    async def test_one_phrase_gives_full_answer(self) -> None:
        self.live(ANYA, HAIFA)
        self.live(BORYA, TBILISI)
        self.live(VIKA, RUSTAVI)
        self.live(GLEB, MOSCOW)
        self.add_trip(GLEB, TBILISI, shift=2)
        await self.say(ANYA, f"лечу в Тбилиси {self.dates}")
        (photo,) = self.photos()
        self.assertIn("Уже там:\n• Боря", photo.caption)
        self.assertIn("вы совпадаете:\n• Глеб", photo.caption)
        self.assertIn("Рядом:\n• Вика (@user3) — Рустави, 20 км", photo.caption)
        self.assertEqual(photo.message_effect_id, handlers.CONFETTI)
        self.assertTrue(photo.photo.data.startswith(b"\x89PNG"))
        await self.say(ANYA, f"лечу в Тбилиси {self.dates}")
        self.assertEqual(self.count(), 2)  # повтор фразы дубля не создаёт

    async def test_asks_only_what_is_missing(self) -> None:
        await self.say(ANYA, "еду в Грузию")
        self.assertIn("Грузия", self.said(ANYA))
        await self.press(ANYA, f"trip_city:{BATUMI}")
        self.assertIn("Батуми, Грузия. Когда?", self.said(ANYA))
        await self.say(ANYA, f"{self.first:%d.%m.%Y}")
        self.assertIn("Надолго?", self.said(ANYA))
        await self.press(ANYA, f"trip_when:{self.first}:{self.last}")
        self.assertEqual(len(self.photos()), 1)
        self.assertEqual(self.count(), 1)

    async def test_dates_first_then_city(self) -> None:
        await self.say(ANYA, self.dates)
        self.assertIn("в какой город", self.said(ANYA))
        await self.say(ANYA, "Рим")
        self.assertEqual(self.count(), 1)

    async def test_small_talk_is_not_a_trip(self) -> None:
        await self.say(ANYA, "спасибо, круто")
        self.assertIn("Не понял", self.said(ANYA))
        self.assertEqual(self.count(), 0)

    def test_privacy(self) -> None:
        trip_id = self.add_trip(ANYA, TBILISI)
        self.live(BORYA, TBILISI)
        self.add_trip(VIKA, TBILISI)
        for hidden in (
            {"invisible_mode": True}, {"level": "none"}, {"granularity": "nothing"},
        ):
            with self.subTest(hidden):
                self.hide(BORYA, **hidden)
                self.hide(VIKA, **hidden)
                with SessionLocal() as s:
                    self.assertEqual(trips.radar(s, s.get(Trip, trip_id)).found, 0)
                    self.assertEqual(trips.visible_trips_of(s, VIKA), [])
                for user in (BORYA, VIKA):
                    self.hide(
                        user, invisible_mode=False, level="friends",
                        granularity="country_city",
                    )
        self.hide(VIKA, granularity="country_only")
        with SessionLocal() as s:
            found = trips.radar(s, s.get(Trip, trip_id))
            self.assertEqual([m.city_name for m in found.country], [None])
            self.assertEqual(trips.visible_trips_of(s, VIKA)[0][1], "Грузия")

    def test_friend_who_leaves_is_not_listed(self) -> None:
        trip_id = self.add_trip(ANYA, TBILISI)
        self.live(BORYA, TBILISI)
        self.add_trip(BORYA, ROME, shift=-1, days=10)
        with SessionLocal() as s:
            found = trips.radar(s, s.get(Trip, trip_id))
        self.assertEqual(found.found, 0)
        self.assertEqual(found.nearest.city_name, "Рим")

    async def test_tell_and_meet(self) -> None:
        self.live(BORYA, TBILISI)
        trip_id = self.add_trip(ANYA, TBILISI)
        await self.press(ANYA, f"trip_tell:{trip_id}")
        await self.press(ANYA, f"trip_tell:{trip_id}")
        self.assertEqual(self.said(BORYA).count("едет к тебе"), 1)
        await self.press(BORYA, f"trip_meet:{trip_id}")
        self.assertIn("Боря (@user2) хочет увидеться", self.said(ANYA))
        # Чужой с угаданным номером поездки ничего не узнаёт.
        with SessionLocal.begin() as s:
            s.query(Friendship).filter(Friendship.user_b_id == VIKA).delete()
        await self.press(VIKA, f"trip_meet:{trip_id}")
        self.assertNotIn("Вика", self.said(ANYA))
        await self.press(VIKA, f"trip_del:{trip_id}")
        await self.press(VIKA, f"trip_show:{trip_id}")
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.photos(), [])

    async def test_share_has_no_names(self) -> None:
        self.live(BORYA, TBILISI)
        trip_id = self.add_trip(ANYA, TBILISI)
        with patch.object(handlers, "create_start_link", return_value="https://t.me/x"):
            await self.press(ANYA, f"trip_share:{trip_id}")
        caption = self.photos()[0].caption
        self.assertIn("Тбилиси", caption)
        self.assertIn("https://t.me/x", caption)
        self.assertNotIn("Боря", caption)

    async def ripen(self) -> None:
        with SessionLocal.begin() as s:
            for trip in s.query(Trip):
                if trip.match_at_utc:
                    trip.match_at_utc = utcnow()
            for location in s.query(Location):
                if location.announce_at_utc:
                    location.announce_at_utc = utcnow()
        await jobs.announce_matches(self.bot)
        await jobs.announce_arrivals(self.bot)

    async def test_both_travellers_learn_once(self) -> None:
        self.add_trip(BORYA, TBILISI)
        self.add_trip(ANYA, TBILISI, shift=2)
        await self.ripen()
        await self.ripen()
        self.assertEqual(self.said(ANYA).count("Вы пересечётесь"), 1)
        self.assertEqual(self.said(BORYA).count("Вы пересечётесь"), 1)

    async def test_hidden_trip_is_not_announced(self) -> None:
        self.add_trip(BORYA, TBILISI)
        self.hide(BORYA, invisible_mode=True)
        self.add_trip(ANYA, TBILISI)
        await self.ripen()
        self.assertEqual(self.tg.calls, [])

    async def test_friend_moves_to_trip_city(self) -> None:
        self.add_trip(ANYA, TBILISI)
        with SessionLocal.begin() as s:
            from src.services.locations import set_location

            set_location(s, BORYA, s.get(City, TBILISI))
        await self.ripen()
        self.assertIn("Боря (@user2) теперь там, куда ты едешь", self.said(ANYA))

    async def test_reminders_and_city_updates(self) -> None:
        self.live(ANYA, HAIFA)
        trip_id = self.add_trip(ANYA, TBILISI)
        real_today = self.today
        with SessionLocal.begin() as s:
            s.get(Trip, trip_id).created_at_utc = utcnow() - timedelta(days=2)
        for day, expected in (
            (self.first - timedelta(days=2), "Скоро в путь"),
            (self.first, "Ты уже на месте"),
        ):
            self.today = day
            await jobs.remind_trips(self.bot)
            await jobs.remind_trips(self.bot)
            self.assertEqual(self.said(ANYA).count(expected), 1)
        await self.press(ANYA, f"trip_here:{trip_id}")
        with SessionLocal() as s:
            self.assertEqual(s.get(Location, ANYA).city_id, TBILISI)
            self.assertTrue(trips.is_travelling(s, ANYA))
        self.today = self.last + timedelta(days=1)
        with patch.object(trips, "purge_past"), patch.object(jobs, "purge_past"):
            await jobs.remind_trips(self.bot)
        self.assertIn("Ты снова дома: Хайфа", self.said(ANYA))
        await self.press(ANYA, f"trip_home:{trip_id}")
        with SessionLocal() as s:
            self.assertEqual(s.get(Location, ANYA).city_id, HAIFA)
        self.assertEqual(self.count(), 0)
        self.today = real_today

    def test_past_trips_and_deleted_account_leave_no_trace(self) -> None:
        self.add_trip(ANYA, TBILISI)
        old = self.add_trip(BORYA, TBILISI)
        with SessionLocal.begin() as s:
            trip = s.get(Trip, old)
            trip.date_from = trip.date_to = self.today - timedelta(days=5)
        with SessionLocal.begin() as s:
            trips.purge_past(s)
            delete_account(s, ANYA)
        self.assertEqual(self.count(), 0)


if __name__ == "__main__":
    unittest.main()
