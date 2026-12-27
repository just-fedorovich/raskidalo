"""Webapp (Этап 15): вход по подписи Telegram, данные и приватность. Без сети."""

import hashlib
import hmac
import json
import time
import unittest
from io import BytesIO
from datetime import date, timedelta
from unittest.mock import AsyncMock, patch
from datetime import date, datetime, timedelta
from unittest.mock import patch
from urllib.parse import urlencode

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests.test_return_loop import FakeTelegram  # isort: skip

from aiogram import Bot
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.methods import (
    GetChatMenuButton,
    GetMe,
    SavePreparedInlineMessage,
    SendMessage,
    SendPhoto,
    SetChatMenuButton,
)
from aiogram.types import (
    Chat,
    MenuButtonDefault,
    MenuButtonWebApp,
    Message,
    PhotoSize,
    PreparedInlineMessage,
    User as TgUser,
    UserProfilePhotos,
    WebAppInfo,
)
from aiohttp.test_utils import TestClient, TestServer
from alembic import command
from alembic.config import Config

from src.db.base import SessionLocal
from src.db.models import City, Country, FriendLink, Location, Trip, User, VisibilitySettings
from src.handlers.location import SetCity
from src.services import cities, photos
from src.services.account import delete_account
from src.services import cities, news
from src.services.clock import utcnow
from src.services.friends import add_link, aliases, get_friendship
from src.web import server
from src.web.server import create_app
from tests.test_trips import CITIES, HAIFA, MOSCOW, PITER, ROME, RUSTAVI, TBILISI

TOKEN = "1:test"
ANYA, BORYA, VIKA, GLEB = 1, 2, 3, 4
NAMES = {ANYA: "Аня", BORYA: "Боря", VIKA: "Вика", GLEB: "Глеб"}


def sign(user_id: int, token: str = TOKEN, age: int = 0, **extra) -> str:
    """То, что Telegram кладёт в initData. Подпись считаем сами, по документации."""
    data = {
        "auth_date": str(int(time.time()) - age),
        "query_id": "q",
        "user": json.dumps({"id": user_id, "first_name": NAMES.get(user_id, "Кто-то"),
                            "username": f"user{user_id}"}),
        **extra,
    }
    text = "\n".join(f"{k}={data[k]}" for k in sorted(data))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    data["hash"] = hmac.new(secret, text.encode(), hashlib.sha256).hexdigest()
    return "tma " + urlencode(data)


class Telegram(FakeTelegram):
    menu = MenuButtonDefault()

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, GetMe):
            return TgUser(id=7, is_bot=True, first_name="R", username="TestBot")
        if isinstance(method, GetChatMenuButton):
            return self.menu
        if isinstance(method, SetChatMenuButton):
            return True
        if isinstance(method, SavePreparedInlineMessage):
            return PreparedInlineMessage(id="prepared", expiration_date=0)
        photo = None
        if isinstance(method, SendPhoto):
            photo = [PhotoSize(file_id="f", file_unique_id="u", width=1, height=1)]
        return Message(message_id=1, date=0, chat=Chat(id=1, type="private"), photo=photo)


class WebappTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with patch("logging.config.fileConfig"):
            command.upgrade(Config("alembic.ini"), "head")

    def setUp(self) -> None:
        photos._kept.clear()
        self.clean()
        self.addCleanup(self.clean)
        with SessionLocal.begin() as s:
            for code, name in (("IL", "Израиль"), ("GE", "Грузия"), ("RU", "Россия"),
                               ("US", "США"), ("IT", "Италия"), ("AM", "Армения")):
                s.add(Country(code=code, name_ru=name, name_en=code))
            s.flush()
            for city_id, code, name, name_en, lat, lon, tz in CITIES:
                s.add(City(id=city_id, country_code=code, name_ru=name, name_en=name_en,
                           latitude=lat, longitude=lon, timezone_iana=tz))
            for user_id, name in NAMES.items():
                s.add(User(telegram_id=user_id, first_name=name, username=f"user{user_id}",
                           created_at_utc=utcnow()))
            s.flush()
            for user_id in NAMES:
                s.add(VisibilitySettings(user_id=user_id))
        self.live(ANYA, HAIFA)
        self.live(BORYA, TBILISI)
        self.live(VIKA, MOSCOW)
        self.live(GLEB, ROME)  # Глеб всем чужой
        self.befriend(ANYA, BORYA)
        self.befriend(ANYA, VIKA)

    async def asyncSetUp(self) -> None:
        self.tg = Telegram()
        self.bot = Bot(TOKEN, session=self.tg)
        self.storage = MemoryStorage()
        self.client = TestClient(TestServer(create_app(self.bot, self.storage)))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        pause = patch("src.jobs.SEND_PAUSE_SECONDS", 0)
        pause.start()
        self.addCleanup(pause.stop)

    def clean(self) -> None:
        cities._index = cities._loose_index = cities._coords = None
        cities._country_points.clear()
        for model in (Trip, FriendLink, VisibilitySettings, Location, User, City, Country):
            with SessionLocal.begin() as s:
                for row in s.query(model).all():
                    s.delete(row)

    def live(self, user_id: int, city_id: int) -> None:
        with SessionLocal.begin() as s:
            s.add(Location(user_id=user_id, city_id=city_id, updated_at_utc=utcnow(),
                           country_code=s.get(City, city_id).country_code))

    def befriend(self, a: int, b: int, status: str = "mutual") -> None:
        with SessionLocal.begin() as s:
            add_link(s, a, b, status)

    def hide(self, user_id: int, **fields) -> None:
        with SessionLocal.begin() as s:
            for field, value in fields.items():
                setattr(s.get(VisibilitySettings, user_id), field, value)

    async def call(self, method: str, path: str, who: int = ANYA, status: int = 200, **body):
        response = await self.client.request(
            method, path, headers={"Authorization": sign(who)}, json=body or None
        )
        data = await response.json()
        self.assertEqual(response.status, status, data)
        return data

    # --- Вход ---

    async def test_only_telegram_signature_opens_the_door(self) -> None:
        good = sign(ANYA)
        fakes = {
            "нет подписи": "",
            "чужой бот": sign(ANYA, token="2:other"),
            "подменили человека": good.replace("%22id%22%3A+1", "%22id%22%3A+2"),
            "устарела": sign(ANYA, age=13 * 3600),
            "не та схема": good.replace("tma ", "Bearer "),
            "мусор": "tma абв",
            "без хеша": good.split("&hash=")[0],
            "без человека": sign(ANYA, user="null"),
            "дата не дата": sign(ANYA, auth_date="x"),
        }
        self.assertNotEqual(fakes["подменили человека"], good)
        for name, header in fakes.items():
            with self.subTest(name):
                r = await self.client.get("/api/home", headers={"Authorization": header})
                self.assertEqual(r.status, 401)
                self.assertNotIn("Хайфа", await r.text())

    async def test_every_api_route_asks_for_signature(self) -> None:
        routes = [r for r in self.client.server.app.router.routes()
                  if r.resource.canonical.startswith("/api/")]
        self.assertGreater(len(routes), 10)
        for route in routes:
            path = route.resource.canonical.replace("{id}", "1")
            with self.subTest(f"{route.method} {path}"):
                r = await self.client.request(route.method, path)
                self.assertEqual(r.status, 401)

    async def test_stranger_and_deleted_must_press_start(self) -> None:
        self.assertEqual((await self.call("GET", "/api/home", 99, 403))["error"], "start")
        with SessionLocal.begin() as s:
            s.get(User, GLEB).deleted_at_utc = utcnow()
        await self.call("GET", "/api/home", GLEB, 403)

    async def test_too_many_requests(self) -> None:
        with patch.object(server, "LIMIT", 2):
            await self.call("GET", "/api/home")
            await self.call("GET", "/api/home")
            await self.call("GET", "/api/home", status=429)
            await self.call("GET", "/api/home", BORYA)  # другим не мешает

    # --- Карта ---

    async def test_map_shows_only_friends(self) -> None:
        home = await self.call("GET", "/api/home?open=1")
        self.assertEqual(home["city"]["name"], "Хайфа")
        self.assertEqual({p["name"]: [x["name"] for x in p["people"]] for p in home["pins"]},
                         {"Тбилиси": ["Боря"], "Москва": ["Вика"]})
        self.assertEqual((home["friends"], home["hidden"]), (2, 0))
        self.assertNotIn("Глеб", json.dumps(home, ensure_ascii=False))

    async def test_privacy_on_the_map(self) -> None:
        self.hide(BORYA, granularity="country_only")
        self.hide(VIKA, invisible_mode=True)
        home = await self.call("GET", "/api/home")
        ((pin),) = home["pins"]
        self.assertEqual((pin["id"], pin["name"], pin["country"]), (None, None, "Грузия"))
        self.assertEqual(home["hidden"], 1)
        text = json.dumps(home, ensure_ascii=False)
        self.assertNotIn("Тбилиси", text)
        self.assertNotIn("Москва", text)
        self.assertNotIn("Россия", text)

    async def test_country_pin_does_not_depend_on_the_city(self) -> None:
        self.hide(BORYA, granularity="country_only")
        points = set()
        for city_id in (TBILISI, RUSTAVI):
            with SessionLocal.begin() as s:
                s.get(Location, BORYA).city_id = city_id
            pins = (await self.call("GET", "/api/home"))["pins"]
            points |= {(p["lat"], p["lon"]) for p in pins if p["country"] == "Грузия"}
        self.assertEqual(len(points), 1)

    async def test_city(self) -> None:
        found = await self.call("POST", "/api/cities", q="питер")
        self.assertEqual(found["cities"][0]["id"], PITER)
        self.assertEqual((await self.call("POST", "/api/cities", q="x"))["cities"], [])
        names = [c["country"] for c in (await self.call("POST", "/api/cities", q="моск"))["cities"]]
        self.assertEqual(names, ["Россия", "США"])
        home = await self.call("POST", "/api/city", city_id=TBILISI)
        self.assertEqual(home["city"]["name"], "Тбилиси")
        await self.call("POST", "/api/city", status=404, city_id=5)
        for bad in ("1", -1, True, 2**70, None):
            await self.call("POST", "/api/city", status=400, city_id=bad)
        with SessionLocal.begin() as s:
            s.get(Location, ANYA).updated_at_utc = utcnow() - timedelta(days=5)
        self.assertEqual((await self.call("GET", "/api/home"))["ago"], "5 дней назад")
        self.assertFalse((await self.call("GET", "/api/home"))["stale"])
        home = await self.call("POST", "/api/city/confirm", city_id=TBILISI)
        self.assertEqual(home["ago"], "только что")

    async def test_first_city_closes_the_question_in_chat(self) -> None:
        with SessionLocal.begin() as s:
            s.delete(s.get(Location, GLEB))
        key = StorageKey(bot_id=self.bot.id, chat_id=GLEB, user_id=GLEB)
        await self.storage.set_state(key, SetCity.waiting_for_city)
        home = await self.call("GET", "/api/home", GLEB)
        self.assertEqual((home["city"], home["asked"]), (None, False))
        await self.call("POST", "/api/city", GLEB, city_id=ROME)
        self.assertIsNone(await self.storage.get_state(key))
        (note,) = [m for m in self.tg.calls if isinstance(m, SendMessage)]
        self.assertEqual(note.chat_id, GLEB)
        self.assertIn("Рим, Италия", note.text)
        self.assertIn("Шаг 2 из 2", note.text)
        await self.storage.set_state(key, "Other:state")
        await self.call("POST", "/api/city", GLEB, city_id=MOSCOW)
        self.assertEqual(await self.storage.get_state(key), "Other:state", "чужой диалог не трогаем")
        self.assertEqual(len([m for m in self.tg.calls if isinstance(m, SendMessage)]), 1)

    async def test_asked_is_my_own_unanswered_request(self) -> None:
        self.befriend(GLEB, ANYA, "pending")
        self.assertTrue((await self.call("GET", "/api/home", GLEB))["asked"])
        self.assertFalse((await self.call("GET", "/api/home", ANYA))["asked"])

    async def test_settings(self) -> None:
        self.hide(ANYA, level="none")
        self.assertEqual((await self.call("GET", "/api/home"))["settings"]["see"], "none")
        saved = await self.call("POST", "/api/settings", see="country")
        self.assertEqual(saved["see"], "country")
        saved = await self.call("POST", "/api/settings", invisible_mode=True)
        self.assertTrue(saved["invisible_mode"])
        self.assertIsNone(saved["invisible_until"])
        saved = await self.call("POST", "/api/settings", hide="week")
        self.assertRegex(saved["invisible_until"], r"^\d+ \w+, \d\d:\d\d$")
        saved = await self.call("POST", "/api/settings", invisible_mode=False)
        self.assertEqual((saved["invisible_mode"], saved["invisible_until"]), (False, None))
        for bad in ({"see": "all"}, {"hide": "year"}, {"hide": []}, {"see": []}, {"level": "none"}, {"user_id": 2},
                    {"ask_city": 1}, {"ask_city": True, "findable": False}, {}):
            with self.subTest(bad):
                await self.call("POST", "/api/settings", status=400, **bad)
        with SessionLocal() as s:
            mine, other = s.get(VisibilitySettings, ANYA), s.get(VisibilitySettings, BORYA)
            self.assertEqual((mine.level, mine.granularity), ("friends", "country_only"))
            self.assertFalse(other.invisible_mode)

    # --- Поездки ---

    async def trip(self, who: int = ANYA, city_id: int = TBILISI, status: int = 200,
                   start: int = 5, days: int = 5) -> dict:
        first = date.today() + timedelta(days=start)
        return await self.call(
            "POST", "/api/trips", who, status, city_id=city_id, first=first.isoformat(),
            last=(first + timedelta(days=days - 1)).isoformat(),
        )

    async def test_trip(self) -> None:
        await self.trip(VIKA, days=2)
        ticket = await self.trip()
        self.assertEqual((ticket["from"], ticket["to"], ticket["days"]), ("Хайфа", "Тбилиси", 5))
        self.assertEqual({p["name"]: p["badge"] for p in ticket["people"]},
                         {"Вика": "едет тоже", "Боря": "уже там"})
        self.assertTrue(ticket["can_tell"])
        path = f"/api/trips/{ticket['id']}"
        self.assertEqual(await self.call("GET", path), ticket)
        self.assertEqual(await self.call("POST", path + "/tell"), {"sent": 1, "total": 1})
        self.assertIn("Аня", self.tg.texts(BORYA)[-1])
        await self.call("POST", path + "/tell", status=409)
        self.assertEqual(len(self.tg.texts(BORYA)), 1)
        self.assertEqual(await self.call("POST", path + "/share"), {"prepared_id": "prepared"})
        photo = next(m for m in self.tg.calls if isinstance(m, SendPhoto))
        self.assertEqual(photo.chat_id, ANYA)
        self.assertNotIn("Боря", photo.caption)
        self.assertEqual((await self.call("DELETE", path))["trips"], [])
        await self.call("GET", path, status=404)

    async def test_someone_elses_trip_is_closed(self) -> None:
        path = f"/api/trips/{(await self.trip())['id']}"
        for method, tail in (("GET", ""), ("DELETE", ""), ("POST", "/tell"), ("POST", "/share")):
            await self.call(method, path + tail, BORYA, 404)
        await self.call("GET", path)
        self.assertFalse([m for m in self.tg.calls if isinstance(m, SendMessage)])

    async def test_hidden_friend_is_not_on_the_ticket(self) -> None:
        self.hide(BORYA, granularity="country_only")
        self.hide(VIKA, granularity="nothing")
        ticket = await self.trip()
        ((person),) = ticket["people"]
        self.assertEqual((person["badge"], person["detail"]), ("в той же стране", "город скрыт"))
        self.assertFalse(ticket["can_tell"])

    async def test_bad_dates(self) -> None:
        await self.trip(start=-9, days=2, status=400)
        await self.trip(start=500, status=400)
        await self.trip(days=300, status=400)
        await self.trip(days=0, status=400)
        await self.call("POST", "/api/trips", status=400, city_id=TBILISI, first="x", last=1)
        await self.trip(city_id=5, status=400)

    # --- Друзья ---

    # --- Имена и фото ---

    def people(self, home: dict) -> dict[int, dict]:
        return {p["id"]: p for pin in home["pins"] for p in pin["people"]}

    async def test_own_name_is_seen_only_by_its_author(self) -> None:
        self.befriend(BORYA, VIKA)
        path = f"/api/friends/{BORYA}/alias"
        home = await self.call("POST", path, alias="  Боря   с работы ")
        borya = self.people(home)[BORYA]
        self.assertEqual((borya["name"], borya["tg"]), ("Боря с работы", "Боря"))
        for other in (BORYA, VIKA):
            seen = await self.call("GET", "/api/home", other)
            self.assertNotIn("с работы", json.dumps(seen, ensure_ascii=False))
        await self.call("POST", path, GLEB, 409, alias="Чужой")
        await self.call("POST", path, status=400, alias=5)
        home = await self.call("POST", path, alias=" ")
        self.assertEqual(self.people(home)[BORYA]["name"], "Боря")

    async def test_own_name_dies_with_friendship(self) -> None:
        await self.call("POST", f"/api/friends/{BORYA}/alias", alias="Бобр")
        with SessionLocal.begin() as s:
            delete_account(s, BORYA)
        with SessionLocal() as s:
            self.assertEqual(aliases(s, ANYA), {})
            self.assertIsNone(s.get(User, BORYA).last_name)

    async def test_last_name_comes_with_the_visit(self) -> None:
        user = json.dumps({"id": BORYA, "first_name": "Боря", "last_name": "Ким"})
        response = await self.client.get(
            "/api/home?open=1", headers={"Authorization": sign(BORYA, user=user)}
        )
        self.assertEqual(response.status, 200)
        home = await self.call("GET", "/api/home")
        self.assertEqual(self.people(home)[BORYA]["name"], "Боря Ким")

    async def test_photos_only_of_friends_and_requesters(self) -> None:
        self.befriend(GLEB, ANYA, "pending")
        ids = [BORYA, GLEB, 99]
        with patch("src.services.photos._fetch", AsyncMock(return_value=b"jpg")) as fetch:
            found = await self.call("POST", "/api/photos", ids=ids)
            self.assertEqual(set(found), {str(BORYA), str(GLEB)})
            self.assertEqual(found[str(BORYA)], "data:image/jpeg;base64,anBn")
            await self.call("POST", "/api/photos", ids=ids)
            self.assertEqual(fetch.await_count, 2)  # второй раз из памяти
            self.hide(BORYA, show_photo=False)
            found = await self.call("POST", "/api/photos", ids=ids)
            self.assertEqual(set(found), {str(GLEB)})
            # Глеб ждёт ответа, а Боре он чужой: им ничего не показываем.
            self.assertEqual(await self.call("POST", "/api/photos", GLEB, ids=[ANYA]), {})
            self.assertEqual(await self.call("POST", "/api/photos", BORYA, ids=[GLEB]), {})
        await self.call("POST", "/api/photos", status=400, ids=list(range(1, 14)))
        await self.call("POST", "/api/photos", status=400, ids="1")

    async def test_photo_comes_from_telegram_and_is_forgotten(self) -> None:
        sizes = [PhotoSize(file_id=str(w), file_unique_id=str(w), width=w, height=w)
                 for w in (640, 80, 160)]
        bot = AsyncMock()
        bot.get_user_profile_photos.return_value = UserProfilePhotos(total_count=1, photos=[sizes])
        bot.download.side_effect = lambda file, timeout: BytesIO(file.encode())
        self.assertEqual(await photos.get_photo(bot, BORYA), b"160")
        with patch("src.services.photos.time.monotonic", return_value=time.monotonic() + 3601):
            photos.purge_photos()
        self.assertEqual(photos._kept, {})
        bot.get_user_profile_photos.return_value = UserProfilePhotos(total_count=0, photos=[])
        self.assertIsNone(await photos.get_photo(bot, BORYA))
        bot.get_user_profile_photos.side_effect = TimeoutError
        self.assertIsNone(await photos.get_photo(bot, VIKA))

    async def test_requests(self) -> None:
        self.befriend(GLEB, ANYA, "pending")
        home = await self.call("GET", "/api/home")
        self.assertEqual(home["requests"], [{"id": GLEB, "name": "Глеб", "username": "user4", "tg": None}])
        self.assertNotIn("Рим", json.dumps(home, ensure_ascii=False))
        await self.call("POST", f"/api/requests/{GLEB}", status=400, action="x")
        # Принять может только тот, кого зовут.
        await self.call("POST", f"/api/requests/{ANYA}", GLEB, 409, action="accept")
        home = await self.call("POST", f"/api/requests/{GLEB}", action="accept")
        self.assertIn("Рим", [p["name"] for p in home["pins"]])
        self.assertIn("теперь друзья", self.tg.texts(GLEB)[-1])
        await self.call("POST", f"/api/requests/{GLEB}", status=409, action="decline")

    async def test_add_by_username(self) -> None:
        answer = await self.call("POST", "/api/friends", username="@USER4")
        self.assertEqual(answer["result"], "sent")
        self.assertEqual(len(self.tg.texts(GLEB)), 1)
        with SessionLocal() as s:
            self.assertEqual(get_friendship(s, ANYA, GLEB).status, "pending")
        self.hide(GLEB, findable=False)
        hidden = await self.call("POST", "/api/friends", BORYA, 404, username="user4")
        missing = await self.call("POST", "/api/friends", BORYA, 404, username="nobody")
        self.assertEqual(hidden, missing)  # просил не находить — не выдаём
        await self.call("POST", "/api/friends", status=400, username=5)

    async def test_invite(self) -> None:
        invite = await self.call("POST", "/api/invite")
        self.assertTrue(invite["link"].startswith("https://t.me/TestBot?start="))
        self.assertTrue(invite["share"].startswith("https://t.me/share/url?url=https%3A"))

    # --- Ярлык на домашнем экране ---

    async def test_shortcut_needs_main_app(self) -> None:
        """Без главного приложения ярлык открыл бы чат, а не карту: не предлагаем."""
        self.assertIs((await self.call("GET", "/api/home?open=1"))["shortcut"], False)
        self.bot._me = TgUser(id=7, is_bot=True, first_name="R", username="TestBot",
                              has_main_web_app=True)
        self.assertIs((await self.call("GET", "/api/home?open=1"))["shortcut"], True)

    async def test_map_opens_when_main_app_is_unknown(self) -> None:
        with patch.object(Bot, "me", side_effect=OSError("нет связи")), self.assertLogs(
            "src.web.api", "WARNING"
        ):
            home = await self.call("GET", "/api/home?open=1")
        self.assertIs(home["shortcut"], False)
        self.assertTrue(home["pins"])

    # --- Страница и запуск ---

    async def test_page_and_headers(self) -> None:
        r = await self.client.get("/")
        page = await r.text()
        self.assertEqual(r.status, 200)
        self.assertIn("telegram-web-app.js", page)
        policy = r.headers["Content-Security-Policy"]
        self.assertIn("frame-ancestors https://web.telegram.org", policy)
        self.assertNotIn("unsafe-inline", policy.split("script-src")[1].split(";")[0])
        again = await self.client.get("/", headers={"If-None-Match": r.headers["ETag"]})
        self.assertEqual(again.status, 304)
        self.assertEqual((await self.client.get("/../auth.py")).status, 404)
        self.assertEqual((await self.client.get("/healthz")).status, 200)

    async def test_error_is_polite_and_reported(self) -> None:
        with patch("src.web.api._home", side_effect=RuntimeError("секрет")), patch.object(
            server.sentry_sdk, "capture_exception"
        ) as sentry, self.assertLogs("src.web.server", "ERROR"):
            answer = await self.call("GET", "/api/home", status=500)
        self.assertNotIn("секрет", answer["text"])
        sentry.assert_called_once()

    async def test_news_card(self) -> None:
        """Новинку отдаём при открытии карты, пока её не закрыли (ADR-50)."""
        with SessionLocal.begin() as s:
            s.get(User, ANYA).created_at_utc = datetime(2026, 1, 1)
        self.assertNotIn("news", await self.call("GET", "/api/home"))
        first, *older = [n.key for n in news.NEWS if n.line]
        self.assertEqual((await self.call("GET", "/api/home?open=1"))["news"]["key"], first)
        await self.call("POST", "/api/news", key=first, done=False)
        self.assertTrue((await self.call("GET", "/api/home?open=1"))["news"])
        for key in (first, *older):
            await self.call("POST", "/api/news", key=key, done=True)
        self.assertIsNone((await self.call("GET", "/api/home?open=1"))["news"])
        await self.call("POST", "/api/news", status=400, key="чужое", done=True)

    async def test_switch(self) -> None:
        """Без WEBAPP_URL нет ни сервера, ни кнопки; выключение убирает кнопку."""
        with patch.object(server, "WEBAPP_URL", ""):
            self.assertIsNone(await server.start_webapp(self.bot, self.storage))
            self.assertFalse([m for m in self.tg.calls if isinstance(m, SetChatMenuButton)])
            self.tg.menu = MenuButtonWebApp(text="Карта", web_app=WebAppInfo(url="https://x.y"))
            await server.start_webapp(self.bot, self.storage)
            self.assertIsInstance(self.tg.calls[-1].menu_button, MenuButtonDefault)
        with patch.object(server, "WEBAPP_URL", "https://x.y"), patch.object(server, "PORT", 0):
            runner = await server.start_webapp(self.bot, self.storage)
            self.addAsyncCleanup(runner.cleanup)
            self.assertEqual(self.tg.calls[-1].menu_button.web_app.url, "https://x.y")

    async def test_busy_port_does_not_stop_the_bot(self) -> None:
        # Настоящий занятый порт не годится: Windows пускает на него второй сервер.
        with patch.object(server, "WEBAPP_URL", "https://x.y"), patch.object(
            server.web.TCPSite, "start", side_effect=OSError("порт занят")
        ), self.assertLogs("src.web.server", "ERROR"):
            await server.start_webapp(self.bot, self.storage)
