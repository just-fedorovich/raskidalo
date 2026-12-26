"""Дашборд автора в Notion (Этап 17): раз в минуту бот пишет туда общие цифры.

Включается переменной NOTION_TOKEN. Одна строка таблицы — одна точка графика:
«График», «Название», «Ряд», «Значение». Уходят только итоги из metrics.py:
ни имён, ни id, ни городов.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import sentry_sdk
from sqlalchemy.orm import Session

from src.config.settings import NOTION_STATS_SOURCE, NOTION_TOKEN
from src.db import split
from src.db.base import SessionLocal
from src.db.models import City, Location
from src.keyboards import AUTHOR_USERNAME
from src.services.clock import utcnow
from src.services.friends import find_user_by_username
from src.services.metrics import collect, live

API = "https://api.notion.com/v1"
VERSION = "2025-09-03"
EVERY_SECONDS = 60
# Лимит Notion — 180 запросов в минуту на подключение.
PAUSE_SECONDS = 0.4
DAYS = 30

SERIES = {"friends": "Позвали друзья", "links": "По ссылке с меткой", "other": "Без метки"}
ALL = "Всего"
# Notion сортирует подписи как текст, поэтому числа с ведущим нулём.
SPREAD = ("00", "01", "02", "03–05", "06–10", "11+")

log = logging.getLogger(__name__)

# (График, Название, Ряд)
Key = tuple[str, str, str]


class NotionError(Exception):
    """Notion отказал. В тексте только код: заголовки с ключом сюда не попадают."""


def author_shift(session: Session, now: datetime) -> timedelta:
    """На сколько часы автора впереди UTC: по городу, который указан в боте."""
    author = find_user_by_username(session, AUTHOR_USERNAME)
    place = session.get(Location, author.telegram_id) if author else None
    city = session.get(City, place.city_id) if place else None
    if city is None:
        return timedelta()
    try:
        zone = ZoneInfo(city.timezone_iana)
    except (ZoneInfoNotFoundError, ValueError):
        return timedelta()
    return now.replace(tzinfo=timezone.utc).astimezone(zone).utcoffset()


def _new(rows: dict[Key, float], chart: str, name: str, new: dict[str, int]) -> None:
    for group, series in SERIES.items():
        # Ноль нужен только в одном ряду, чтобы час или день не пропал с оси.
        if new[group] or group == "other":
            rows[chart, name, series] = new[group]


def build(session: Session, now: datetime) -> dict[Key, float]:
    """Все точки всех графиков."""
    shift = author_shift(session, now)
    fresh = live(session, now)
    data = collect(session, now, DAYS, shift)
    rows: dict[Key, float] = {}
    for name, value in (
        ("Зарегистрировано", fresh["people"]),
        ("Сейчас в боте", fresh["online"]),
        ("Новых за час", fresh["new_hour"]),
        ("Новых за сутки", fresh["new_day"]),
        ("Заходили за сутки", fresh["active_day"]),
        ("Заходили за 7 дней", data["now"]["active_week"]),
        ("Друзей в среднем", data["friends"]["average"]),
        ("Живых кругов", data["now"]["circles"]),
    ):
        rows["Сейчас", name, ALL] = value
    for hour in fresh["hours"]:
        at = datetime.fromisoformat(hour["at"].removesuffix("Z")) + shift
        name = f"{at:%Y-%m-%d %H:%M}"
        _new(rows, "Новые по часам", name, hour["new"])
        rows["Заходили по часам", name, ALL] = hour["active"]
    for day in data["daily"]:
        _new(rows, "Новые по дням", day["day"], day["new"])
        rows["Заходили по дням", day["day"], ALL] = day["active"]
    for name, key in (
        ("1. Пришли", "came"),
        ("2. Указали город", "city"),
        ("3. Есть друг", "friend"),
        ("4. Увидели, где друг", "saw"),
    ):
        rows["Путь новичка", name, ALL] = data["funnel"][key]
    for source in data["sources"]:
        name = f"Ссылка: {source['name']}" if source["link"] else source["name"]
        rows["Источники", name, ALL] = source["came"]
        rows["Источники: есть друг", name, ALL] = source["friend"]
    cohorts = data["cohorts"]
    for week in range(max((len(c["back"]) for c in cohorts), default=0)):
        ready = [c for c in cohorts if len(c["back"]) > week]
        size = sum(c["size"] for c in ready)
        back = sum(c["back"][week] for c in ready)
        rows["Возвращаются", f"{week + 1}-я неделя", ALL] = round(100 * back / size)
    for name, item in zip(SPREAD, data["friends"]["spread"], strict=True):
        rows["Друзья", name, ALL] = item["people"]
    for feature in data["features"]:
        rows["Чем пользуются", feature["name"], ALL] = feature["people"]
    rows["Служебное", f"Обновлено {now + shift:%d.%m.%Y в %H:%M}", ALL] = 1
    return rows


def _properties(key: Key, value: float) -> dict:
    chart, name, series = key
    return {
        "График": {"select": {"name": chart}},
        "Название": {"title": [{"text": {"content": name}}]},
        "Ряд": {"select": {"name": series}},
        "Значение": {"number": value},
    }


def _read(page: dict) -> tuple[Key, float | None]:
    props = page["properties"]
    return (
        (
            (props["График"]["select"] or {}).get("name", ""),
            "".join(part["plain_text"] for part in props["Название"]["title"]),
            (props["Ряд"]["select"] or {}).get("name", ""),
        ),
        props["Значение"]["number"],
    )


class Board:
    """Таблица в Notion, по которой построены графики."""

    def __init__(self, http: aiohttp.ClientSession, token: str, source: str, api: str = API,
                 pause: float = PAUSE_SECONDS) -> None:
        self._http, self._source, self._api, self._pause = http, source, api, pause
        self._headers = {"Authorization": f"Bearer {token}", "Notion-Version": VERSION}

    async def _call(self, method: str, path: str, body: dict) -> dict:
        for attempt in range(3):
            await asyncio.sleep(self._pause)
            async with self._http.request(
                method, f"{self._api}/{path}", json=body, headers=self._headers
            ) as answer:
                if answer.status == 200:
                    return await answer.json()
                if answer.status != 429 or attempt == 2:
                    raise NotionError(f"Notion ответил {answer.status}")
                wait = float(answer.headers.get("Retry-After", 1))
            await asyncio.sleep(wait)
        raise AssertionError

    async def _load(self) -> list[tuple[str, Key, float | None]]:
        rows, cursor = [], None
        while True:
            body = {"page_size": 100} | ({"start_cursor": cursor} if cursor else {})
            answer = await self._call("POST", f"data_sources/{self._source}/query", body)
            rows += [(page["id"], *_read(page)) for page in answer["results"]]
            if not answer["has_more"]:
                return rows
            cursor = answer["next_cursor"]

    async def write(self, wanted: dict[Key, float]) -> int:
        """Привести таблицу к нужному виду. Возвращает число изменённых строк.

        Таблица читается каждый раз: так сами исправляются и ручная правка,
        и дубль после оборвавшегося запроса.
        """
        missing = dict(wanted)
        spare = []
        changed = 0
        for page_id, key, value in await self._load():
            if key not in missing:
                spare.append(page_id)
            elif missing.pop(key) != value:
                body = {"properties": {"Значение": {"number": wanted[key]}}}
                await self._call("PATCH", f"pages/{page_id}", body)
                changed += 1
        # Час прошёл — его строка становится строкой нового часа.
        for key, value in missing.items():
            body = {"properties": _properties(key, value)}
            if spare:
                await self._call("PATCH", f"pages/{spare.pop()}", body)
            else:
                parent = {"type": "data_source_id", "data_source_id": self._source}
                await self._call("POST", "pages", {"parent": parent, **body})
            changed += 1
        for page_id in spare:
            await self._call("PATCH", f"pages/{page_id}", {"in_trash": True})
            changed += 1
        return changed


def _count() -> dict[Key, float]:
    with SessionLocal() as session:
        return build(session, utcnow())


async def run_notion_stats() -> None:
    """Бесконечный цикл. Отдельно от jobs.py: медленный Notion не задержит уведомления."""
    if not NOTION_TOKEN:
        return
    broken = False
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as http:
        board = Board(http, NOTION_TOKEN, NOTION_STATS_SOURCE)
        while True:
            try:
                # Без связи с базой РФ цифры были бы неполными.
                if not split.suspended():
                    # В потоке: подсчёт не должен задерживать ответы бота.
                    await board.write(await asyncio.to_thread(_count))
                    broken = False
            except Exception as error:
                log.warning("Статистика не записалась в Notion: %s", error)
                # Одна поломка — одно сообщение, а не по штуке в минуту.
                if not broken:
                    sentry_sdk.capture_exception(error)
                broken = True
            await asyncio.sleep(EVERY_SECONDS)
