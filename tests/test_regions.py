"""Готовность базы к разделению на РФ и остальных (ADR-23)."""

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
import tests.test_return_loop  # noqa: F401  isort: skip

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import src.db.models as models
from scripts.split_regions import split
from src.db.base import Base, SessionLocal, engine
from src.db.regions import ANON_OWNER_COLUMN, OWNER_COLUMN, SHARED
from src.services import friends
from src.services.account import delete_account
from src.services.analytics import track, track_deletion
from src.services.clock import utcnow

# Номера длинные, чтобы искать их в файле базы без случайных совпадений.
IVAN, OLGA, DAVID, MAYA = 7000000001, 7000000002, 8000000001, 8000000002
NAMES = {IVAN: "Ivan_ru", OLGA: "Olga_ru", DAVID: "David_il", MAYA: "Maya_il"}
RU = {IVAN, OLGA}


def alembic(action, revision: str) -> None:
    with patch("logging.config.fileConfig"):
        action(Config("alembic.ini"), revision)


def fill(s: Session) -> None:
    for city_id, code, name in ((1, "IL", "Хайфа"), (2, "RU", "Москва")):
        s.add(models.Country(code=code, name_ru=code, name_en=code))
        s.flush()
        s.add(
            models.City(
                id=city_id, country_code=code, name_ru=name, name_en=name,
                latitude=0, longitude=0, timezone_iana="UTC",
            )
        )
    for user_id, name in NAMES.items():
        s.add(
            models.User(
                telegram_id=user_id, first_name=name, username=f"nick_{name}",
                invite_token=f"token_{name}", created_at_utc=utcnow(),
            )
        )
    s.flush()
    for user_id in NAMES:
        s.add(models.VisibilitySettings(user_id=user_id))
        s.add(
            models.Location(
                user_id=user_id, updated_at_utc=utcnow(),
                country_code="RU" if user_id in RU else "IL",
                city_id=2 if user_id in RU else 1,
            )
        )
        s.add(
            models.Trip(
                user_id=user_id, city_id=1, date_from=date(2027, 1, 1),
                date_to=date(2027, 1, 2), created_at_utc=utcnow(),
            )
        )
        track(s, "user_registered", user_id)
    track(s, "user_registered", 9000000009)  # человека в users уже нет
    track_deletion(s)
    friends.add_link(s, IVAN, OLGA, "mutual")
    friends.add_link(s, IVAN, DAVID, "mutual", source="invite")
    friends.add_link(s, MAYA, OLGA)
    friends.add_link(s, DAVID, MAYA, "mutual")


class RegionsTest(unittest.TestCase):
    def setUp(self) -> None:
        alembic(command.upgrade, "head")
        self.clean()
        self.addCleanup(self.clean)
        with SessionLocal.begin() as s:
            fill(s)

    def clean(self) -> None:
        with SessionLocal.begin() as s:
            for table in reversed(Base.metadata.sorted_tables):
                s.execute(table.delete())

    def test_every_row_belongs_to_one_person(self) -> None:
        """Упал после новой таблицы? Прочитай src/db/regions.py."""
        known = {*SHARED, *OWNER_COLUMN, *ANON_OWNER_COLUMN}
        self.assertEqual(set(Base.metadata.tables), known)
        for name, table in Base.metadata.tables.items():
            to_people = {
                fk.parent.name
                for fk in table.foreign_keys
                if fk.column.table.name not in SHARED
            }
            allowed = {OWNER_COLUMN[name]} if name in OWNER_COLUMN else set()
            self.assertLessEqual(to_people, allowed, name)

    def test_split_leaves_no_trace_of_the_other_side(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            paths = {side: Path(tmp) / f"{side}.sqlite" for side in ("ru", "main")}
            engines = {k: create_engine(f"sqlite:///{p.as_posix()}") for k, p in paths.items()}
            report = split(engine, engines["ru"], engines["main"])
            self.assertEqual(report["users"], {"ru": 2, "main": 2, "dropped": 0})
            self.assertEqual(report["friend_links"], {"ru": 4, "main": 4, "dropped": 0})
            self.assertEqual(report["analytics_events"], {"ru": 2, "main": 3, "dropped": 1})

            links = {}
            for side, own in (("ru", RU), ("main", set(NAMES) - RU)):
                raw = paths[side].read_bytes()
                for user_id, name in NAMES.items():
                    found = name.encode() in raw or user_id.to_bytes(6, "big") in raw
                    self.assertEqual(found, user_id in own, f"{name} в базе {side}")
                with Session(engines[side]) as s:
                    links[side] = set(s.scalars(select(models.FriendLink.link_id)))
                    if side == "ru":
                        # Дружба внутри страны работает, чужой не виден никак.
                        self.assertEqual(friends.friend_ids(s, IVAN), [OLGA])
                        self.assertEqual(friends.incoming_requests(s, OLGA), [])
                self.assertEqual(
                    inspect(engines[side]).get_table_names(),
                    inspect(engine).get_table_names(),
                )
                engines[side].dispose()
            # Две связи через границу: половинки находят друг друга по link_id.
            self.assertEqual(len(links["ru"] & links["main"]), 2)

    def test_migration_keeps_friendships_both_ways(self) -> None:
        def pairs() -> set:
            with engine.connect() as c:
                return set(
                    c.execute(
                        text("SELECT user_a_id, user_b_id, status, source FROM friendships")
                    ).tuples()
                )

        expected = {
            (IVAN, OLGA, "mutual", None),
            (IVAN, DAVID, "mutual", "invite"),
            (MAYA, OLGA, "pending", None),
            (DAVID, MAYA, "mutual", None),
        }
        alembic(command.downgrade, "f1b6d94a7c02")
        self.assertEqual(pairs(), expected)
        alembic(command.upgrade, "head")
        with SessionLocal() as s:
            self.assertCountEqual(friends.friend_ids(s, DAVID), [IVAN, MAYA])
            self.assertEqual([u.telegram_id for u in friends.incoming_requests(s, OLGA)], [MAYA])
            self.assertEqual(friends.incoming_requests(s, MAYA), [])

    def test_requests_change_both_sides(self) -> None:
        with SessionLocal.begin() as s:
            self.assertIsNone(friends.get_friendship(s, IVAN, IVAN))
            # Отправивший не может принять свою заявку сам.
            self.assertFalse(friends.accept_request(s, MAYA, OLGA))
            self.assertEqual(friends.send_request(s, MAYA, OLGA), "already_pending")
            self.assertEqual(friends.send_request(s, OLGA, MAYA), "auto_mutual")
            for me, other in ((OLGA, MAYA), (MAYA, OLGA)):
                link = friends.get_friendship(s, me, other)
                self.assertEqual((link.owner_id, link.status), (me, "mutual"))
                self.assertIsNotNone(link.mutual_at_utc)
            self.assertTrue(delete_account(s, IVAN))
            self.assertEqual(friends.friend_ids(s, DAVID), [MAYA])
            self.assertEqual(friends.friend_ids(s, OLGA), [MAYA])
            self.assertEqual(s.query(models.FriendLink).count(), 4)

    def test_database_errors_hide_people(self) -> None:
        with self.assertRaises(IntegrityError) as caught, SessionLocal.begin() as s:
            s.execute(
                text("INSERT INTO users (telegram_id, first_name) VALUES (:i, :n)"),
                {"i": IVAN, "n": "Секрет"},
            )
        self.assertNotIn("Секрет", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
