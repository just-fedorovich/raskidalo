"""Копия базы перед миграцией (ADR-22). Запускается при старте на Railway.

Если миграций нет, ничего не делает. Если на проде копия не снялась,
завершается с ошибкой, и миграция не начинается.
"""

import sys

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory

from src.config.settings import ENV
from src.db.base import engine
from src.services.backup import enabled, make_copy


def pending() -> bool:
    heads = set(ScriptDirectory.from_config(Config("alembic.ini")).get_heads())
    with engine.connect() as connection:
        current = set(MigrationContext.configure(connection).get_current_heads())
    # Пустая база: копировать ещё нечего.
    return bool(current) and current != heads


def main() -> None:
    if not pending():
        return
    if enabled():
        print("Копия перед миграцией:", make_copy())
    elif ENV != "dev":
        sys.exit("Есть миграция, но хранилище копий не настроено (BACKUP_*).")


if __name__ == "__main__":
    main()
