"""Копии прод-базы в закрытом хранилище Railway (ADR-21).

Копия снимается на сервере и уходит сразу в хранилище, на компьютер
она не попадает. Каждая копия после выгрузки скачивается обратно
и проверяется: копия, из которой нельзя восстановиться, не считается.
"""

import gzip
import logging
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import boto3
from botocore.config import Config

from src.config import settings
from src.db.base import engine

PREFIX = "db/"
EVERY = timedelta(hours=24)
KEEP = timedelta(days=14)
# Как часто проверять, не пора ли. Реже минуты, чтобы при сбое не слать
# ошибку в Sentry на каждом круге фоновых задач.
CHECK_EVERY = timedelta(hours=1)

log = logging.getLogger(__name__)
_next_check = datetime.min.replace(tzinfo=timezone.utc)


def enabled() -> bool:
    return bool(settings.BACKUP_BUCKET)


def _client():
    return boto3.client(
        "s3",
        endpoint_url=settings.BACKUP_ENDPOINT,
        region_name=settings.BACKUP_REGION,
        aws_access_key_id=settings.BACKUP_ACCESS_KEY_ID,
        aws_secret_access_key=settings.BACKUP_SECRET_ACCESS_KEY,
        config=Config(
            connect_timeout=10,
            read_timeout=60,
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        ),
    )


def list_copies(client) -> list[dict]:
    """Копии от старых к новым."""
    pages = client.get_paginator("list_objects_v2").paginate(
        Bucket=settings.BACKUP_BUCKET, Prefix=PREFIX
    )
    copies = [item for page in pages for item in page.get("Contents", [])]
    return sorted(copies, key=lambda item: item["LastModified"])


def fetch(client, key: str, target: Path) -> int:
    """Скачать копию в target и проверить. Возвращает число пользователей."""
    body = client.get_object(Bucket=settings.BACKUP_BUCKET, Key=key)["Body"].read()
    target.write_bytes(gzip.decompress(body))
    con = sqlite3.connect(target)
    try:
        state = con.execute("PRAGMA integrity_check").fetchone()[0]
        if state != "ok":
            raise RuntimeError(f"Копия {key} повреждена: {state}")
        return con.execute("SELECT count(*) FROM users").fetchone()[0]
    finally:
        con.close()


def make_copy(client=None) -> str:
    """Снять копию, выгрузить, проверить и удалить просроченные."""
    client = client or _client()
    now = datetime.now(timezone.utc)
    key = f"{PREFIX}{now:%Y-%m-%dT%H-%M-%S}.sqlite.gz"
    with tempfile.TemporaryDirectory() as tmp:
        snapshot = Path(tmp) / "snapshot.sqlite"
        source = sqlite3.connect(engine.url.database)
        try:
            # Целостный снимок работающей базы, без остатков удалённых строк.
            source.execute("VACUUM INTO ?", (str(snapshot),))
        finally:
            source.close()
        client.put_object(
            Bucket=settings.BACKUP_BUCKET,
            Key=key,
            Body=gzip.compress(snapshot.read_bytes()),
        )
        users = fetch(client, key, Path(tmp) / "check.sqlite")
    # Старые удаляем только после того, как новая копия проверена.
    for item in list_copies(client):
        if item["Key"] != key and item["LastModified"] < now - KEEP:
            client.delete_object(Bucket=settings.BACKUP_BUCKET, Key=item["Key"])
    log.warning("Копия базы проверена: %s, пользователей: %s", key, users)
    return key


def backup_if_due(client=None) -> str | None:
    """Копия, если последней больше суток. Без хранилища ничего не делает."""
    global _next_check
    now = datetime.now(timezone.utc)
    if not enabled() or now < _next_check:
        return None
    _next_check = now + CHECK_EVERY
    client = client or _client()
    copies = list_copies(client)
    if copies and copies[-1]["LastModified"] > now - EVERY:
        return None
    return make_copy(client)
