"""Статистика без городов и копии базы (ADR-22), без сети."""

import io
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests.test_return_loop import FakeTelegram  # noqa: F401  isort: skip

from alembic import command
from alembic.config import Config
from sqlalchemy import select, update, text

from scripts import backup_before_migrate
from src.db.base import SessionLocal, engine
from src.db.models import AnalyticsEvent, City, Country, User
from src.services import analytics, backup
from src.services.account import delete_account
from src.services.clock import utcnow
from src.services.locations import set_location

BEFORE = "e8a3c17f5d24"


class FakeBucket:
    def __init__(self) -> None:
        self.files: dict[str, tuple[bytes, datetime]] = {}
        self.broken = False

    def put_object(self, Bucket, Key, Body) -> None:
        self.files[Key] = (b"" if self.broken else Body, datetime.now(timezone.utc))

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.files[Key][0])}

    def delete_object(self, Bucket, Key) -> None:
        del self.files[Key]

    def get_paginator(self, _name):
        return self

    def paginate(self, Bucket, Prefix):
        yield {"Contents": [{"Key": k, "LastModified": t} for k, (_, t) in self.files.items()]}


def migrate(revision: str, up: bool = True) -> None:
    with patch("logging.config.fileConfig"):
        (command.upgrade if up else command.downgrade)(Config("alembic.ini"), revision)


class PrivacyTest(unittest.TestCase):
    def setUp(self) -> None:
        migrate("head")
        self.clean()
        self.addCleanup(self.clean)
        for target, name, value in (
            (backup.settings, "BACKUP_BUCKET", "test"),
            (backup, "_next_check", datetime.min.replace(tzinfo=timezone.utc)),
            (analytics, "ANALYTICS_SALT", "salt"),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        with SessionLocal.begin() as s:
            s.add(Country(code="IL", name_ru="Израиль", name_en="Israel"))
            s.flush()
            for i in (1, 2):
                s.add(City(id=i, country_code="IL", name_ru=str(i), name_en=str(i),
                           latitude=0, longitude=0, timezone_iana="UTC"))
                s.add(User(telegram_id=i, first_name=str(i), created_at_utc=utcnow()))

    @staticmethod
    def clean() -> None:
        with engine.begin() as c:
            for table in ("analytics_events", "trips", "friend_links", "visibility_settings",
                          "locations", "users", "cities", "countries"):
                c.execute(text(f"DELETE FROM {table}"))

    def test_moved(self) -> None:
        with SessionLocal.begin() as s:
            moves = []
            for city_id in (1, 1, 2):
                moves.append(set_location(s, 1, s.get(City, city_id)))
                s.flush()
        self.assertEqual(moves, [False, False, True])

    def test_deleteme_erases_only_own_events(self) -> None:
        with SessionLocal.begin() as s:
            for user_id in (1, 2):
                analytics.track(s, "friend_lookup", user_id)
        with SessionLocal.begin() as s:
            self.assertTrue(delete_account(s, 1))
        with SessionLocal() as s:
            left = {(e.event_type, e.user_id_anon) for e in s.scalars(select(AnalyticsEvent))}
        self.assertEqual(
            left, {("friend_lookup", analytics.anon_user_id(2)), ("account_deleted", "")}
        )

    def test_migration(self) -> None:
        migrate(BEFORE, up=False)
        with SessionLocal.begin() as s:
            for user_id, kind, payload in (
                (1, "location_updated", {"city_id": 1}),
                (1, "city_lookup", {"scope": "city", "city_id": 2, "found": 3}),
                (1, "location_updated", {"city_id": 2, "via": "trip"}),
                (1, "location_confirmed", {"city_id": 2}),
                (2, "location_updated", {"city_id": 1}),
            ):
                analytics.track(s, kind, user_id, payload)
                s.flush()
            # Не через модель: в старой схеме нет её новых колонок.
            s.execute(update(User).where(User.telegram_id == 2).values(deleted_at_utc=utcnow()))
        with patch("src.config.settings.ANALYTICS_SALT", "salt"):
            migrate("head")
        with SessionLocal() as s:
            payloads = [
                e.payload_json for e in s.scalars(select(AnalyticsEvent).order_by(AnalyticsEvent.id))
            ]
        self.assertEqual(
            payloads,
            [{"moved": False}, {"scope": "city", "found": 3}, {"via": "trip", "moved": True}, None],
        )

    def test_backup_once_a_day_and_restorable(self) -> None:
        bucket = FakeBucket()
        old = datetime.now(timezone.utc) - timedelta(days=15)
        bucket.files["db/old"] = (b"", old)
        key = backup.backup_if_due(bucket)
        self.assertEqual(list(bucket.files), [key])
        backup._next_check = old
        self.assertIsNone(backup.backup_if_due(bucket))
        with TemporaryDirectory() as tmp:
            self.assertEqual(backup.fetch(bucket, key, Path(tmp) / "x.sqlite"), 2)

    def test_broken_copy_keeps_old_ones(self) -> None:
        bucket = FakeBucket()
        bucket.files["db/old"] = (b"", datetime.now(timezone.utc) - timedelta(days=15))
        bucket.broken = True
        with self.assertRaises(Exception):
            backup.backup_if_due(bucket)
        self.assertIn("db/old", bucket.files)

    def test_no_migration_without_copy(self) -> None:
        self.assertFalse(backup_before_migrate.pending())
        migrate(BEFORE, up=False)
        self.addCleanup(migrate, "head")
        self.assertTrue(backup_before_migrate.pending())
        with (
            patch.object(backup.settings, "BACKUP_BUCKET", ""),
            patch.object(backup_before_migrate, "ENV", "prod"),
            self.assertRaises(SystemExit),
        ):
            backup_before_migrate.main()


if __name__ == "__main__":
    unittest.main()
