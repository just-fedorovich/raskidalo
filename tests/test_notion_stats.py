"""Дашборд в Notion (Этап 17): точки графиков и запись в поддельный Notion."""

import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
import tests.test_return_loop  # noqa: F401  isort: skip

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from src.db.base import SessionLocal
from src.db.models import City
from src.keyboards import AUTHOR_USERNAME
from src.services import notion_stats
from src.services.friends import add_link
from src.services.notion_stats import Board, NotionError, build
from tests.test_metrics import ANYA, AUTHOR, BORYA, NOW, VIKA, MetricsCase

ALL = "Всего"


class PointsTest(MetricsCase):
    def build(self, now: datetime = NOW) -> dict:
        with SessionLocal() as s:
            return build(s, now)

    async def test_points(self) -> None:
        self.person(AUTHOR, 60, username=AUTHOR_USERNAME)
        self.person(ANYA, 20, {"src": "link", "label": "site"})
        self.person(BORYA, 0, {"src": "invite"})
        self.person(VIKA, 20, {"src": "direct"}, city=False)
        self.event(ANYA, "active", 12)
        with SessionLocal.begin() as s:
            add_link(s, ANYA, BORYA, "mutual")
        rows = self.build()
        self.assertEqual(rows["Сейчас", "Зарегистрировано", ALL], 4)
        self.assertEqual(rows["Сейчас", "Новых за час", ALL], 1)
        self.assertEqual(rows["Сейчас", "Друзей в среднем", ALL], 1)
        self.assertEqual(rows["Новые по часам", "2027-01-20 12:00", "Позвали друзья"], 1)
        self.assertEqual(rows["Новые по дням", "2026-12-31", "По ссылке с меткой"], 1)
        self.assertEqual(rows["Источники", "Ссылка: site", ALL], 1)
        self.assertEqual(rows["Источники: есть друг", "Ссылка: site", ALL], 1)
        self.assertEqual(rows["Путь новичка", "1. Пришли", ALL], 3)
        self.assertEqual(rows["Возвращаются", "1-я неделя", ALL], 50)
        self.assertEqual(rows["Друзья", "01", ALL], 2)
        self.assertIn(("Служебное", "Обновлено 20.01.2027 в 12:00", ALL), rows)
        # Каждый час и день есть на оси, даже пустой.
        for chart, size in (("Новые по часам", 24), ("Заходили по часам", 24),
                            ("Новые по дням", 30), ("Заходили по дням", 30)):
            self.assertEqual(len({name for c, name, _ in rows if c == chart}), size, chart)

    async def test_no_personal_data(self) -> None:
        self.person(ANYA, 1, username="secret_name")
        text = str(self.build())
        for piece in ("secret_name", "Имя", str(ANYA), "Хайфа", "Израиль"):
            self.assertNotIn(piece, text)

    async def test_hours_follow_the_author(self) -> None:
        with SessionLocal.begin() as s:
            s.get(City, 1).timezone_iana = "Asia/Jerusalem"
        self.person(AUTHOR, 60, username=AUTHOR_USERNAME)
        rows = self.build(NOW + timedelta(hours=11))
        self.assertIn(("Заходили по часам", "2027-01-21 01:00", ALL), rows)
        self.assertIn(("Заходили по дням", "2027-01-21", ALL), rows)

    async def test_empty_base(self) -> None:
        self.assertEqual(self.build()["Сейчас", "Зарегистрировано", ALL], 0)


class FakeNotion:
    def __init__(self) -> None:
        self.pages: dict[str, dict] = {}
        self.log: list[str] = []
        self.busy = 0
        self.down = False

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self.guard])
        app.router.add_post("/data_sources/src/query", self.query)
        app.router.add_post("/pages", self.create)
        app.router.add_patch("/pages/{id}", self.change)
        return app

    @web.middleware
    async def guard(self, request, handler):
        assert request.headers["Authorization"] == "Bearer key"
        assert request.headers["Notion-Version"] == "2025-09-03"
        if self.down:
            return web.json_response({}, status=503)
        if self.busy:
            self.busy -= 1
            return web.json_response({}, status=429, headers={"Retry-After": "0"})
        return await handler(request)

    @staticmethod
    def stored(props: dict) -> dict:
        if "Название" in props:
            for part in props["Название"]["title"]:
                part["plain_text"] = part["text"]["content"]
        return props

    async def query(self, request):
        body = await request.json()
        start = int(body.get("start_cursor", 0))
        items = [{"id": k, "properties": v} for k, v in self.pages.items()]
        end = start + 2  # маленькие страницы: проверяем и листание
        return web.json_response({"results": items[start:end], "has_more": end < len(items),
                                  "next_cursor": str(end) if end < len(items) else None})

    async def create(self, request):
        body = await request.json()
        assert body["parent"] == {"type": "data_source_id", "data_source_id": "src"}
        self.pages[f"p{len(self.log)}"] = self.stored(body["properties"])
        self.log.append("create")
        return web.json_response({})

    async def change(self, request):
        body = await request.json()
        if body.get("in_trash"):
            del self.pages[request.match_info["id"]]
            self.log.append("trash")
        else:
            self.pages[request.match_info["id"]].update(self.stored(body["properties"]))
            self.log.append("change")
        return web.json_response({})

    def table(self) -> dict:
        return dict(notion_stats._read({"properties": p}) for p in self.pages.values())


class BoardTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.notion = FakeNotion()
        server = TestServer(self.notion.app())
        await server.start_server()
        self.addAsyncCleanup(server.close)
        http = aiohttp.ClientSession()
        self.addAsyncCleanup(http.close)
        self.board = Board(http, "key", "src", str(server.make_url("")).rstrip("/"), pause=0)

    async def test_only_changes_are_written(self) -> None:
        rows = {("Сейчас", f"n{i}", ALL): i for i in range(5)}
        self.assertEqual(await self.board.write(rows), 5)
        self.assertEqual(self.notion.table(), rows)
        self.assertEqual(await self.board.write(rows), 0)
        rows["Сейчас", "n3", ALL] = 7.5
        self.assertEqual(await self.board.write(rows), 1)
        self.assertEqual(self.notion.table(), rows)

    async def test_old_rows_are_reused_and_extra_removed(self) -> None:
        await self.board.write({("Ч", "10:00", ALL): 1, ("Ч", "11:00", ALL): 2, ("Ч", "12:00", ALL): 3})
        self.notion.log.clear()
        rows = {("Ч", "12:00", ALL): 3, ("Ч", "13:00", "Без метки"): 0}
        await self.board.write(rows)
        self.assertEqual(self.notion.table(), rows)
        self.assertEqual(self.notion.log, ["change", "trash"])

    async def test_duplicate_heals(self) -> None:
        rows = {("Ч", "10:00", ALL): 1}
        await self.board.write(rows)
        self.notion.pages["copy"] = dict(next(iter(self.notion.pages.values())))
        await self.board.write(rows)
        self.assertEqual(len(self.notion.pages), 1)

    async def test_waits_when_notion_is_busy(self) -> None:
        self.notion.busy = 2
        await self.board.write({("Ч", "10:00", ALL): 1})
        self.assertEqual(len(self.notion.pages), 1)

    async def test_failure_does_not_leak_the_key(self) -> None:
        self.notion.down = True
        with self.assertRaises(NotionError) as caught:
            await self.board.write({})
        self.assertNotIn("key", str(caught.exception))


class LoopTest(unittest.IsolatedAsyncioTestCase):
    async def test_off_without_a_key(self) -> None:
        with patch.object(notion_stats, "NOTION_TOKEN", ""), \
                patch.object(notion_stats, "_count") as count:
            await notion_stats.run_notion_stats()
        count.assert_not_called()

    async def test_one_report_per_breakdown(self) -> None:
        results = [NotionError("x"), NotionError("x"), None, NotionError("x"), KeyboardInterrupt]
        with patch.object(notion_stats, "NOTION_TOKEN", "key"), \
                patch.object(notion_stats, "EVERY_SECONDS", 0), \
                patch.object(notion_stats, "_count", return_value={}), \
                patch.object(Board, "write", side_effect=results), \
                patch.object(notion_stats.sentry_sdk, "capture_exception") as report, \
                self.assertRaises(KeyboardInterrupt):
            await notion_stats.run_notion_stats()
        self.assertEqual(report.call_count, 2)


if __name__ == "__main__":
    unittest.main()
