"""Разделить базу на две: люди из РФ и все остальные (ADR-22).

Исходная база (DATABASE_URL) только читается. Обе новые базы создаются
с нуля, поэтому в них нет следов удалённых строк.

Запуск: python -m scripts.split_regions ru_ids.txt ru.sqlite main.sqlite
ru_ids.txt — telegram_id людей из РФ, по одному в строке. Это персональные
данные: файл держать на зашифрованном диске и удалить после разделения.
"""

import sys
from pathlib import Path

from sqlalchemy import Engine, MetaData, Table, create_engine, insert, select

import src.db.models  # noqa: F401  (регистрирует таблицы)
from src.db.base import Base
from src.db.regions import ANON_OWNER_COLUMN, OWNER_COLUMN, SHARED
from src.services.analytics import anon_user_id

BATCH = 1000


def split(source: Engine, ru_ids: set[int], ru: Engine, main: Engine) -> dict[str, dict]:
    """Возвращает {таблица: {"ru": строк, "main": строк, "dropped": строк}}.

    dropped — события статистики, владельца которых нет в users.
    """
    tables = Base.metadata.tables
    with source.connect() as src:
        everyone = set(src.scalars(select(tables["users"].c.telegram_id)))
        unknown = ru_ids - everyone
        if unknown:
            raise ValueError(f"В базе нет {len(unknown)} id из списка РФ")
        version = Table("alembic_version", MetaData(), autoload_with=source)

        targets = {"ru": (ru, ru_ids), "main": (main, everyone - ru_ids)}
        report = {name: {"ru": 0, "main": 0} for name in tables}
        for side, (engine, ids) in targets.items():
            anon_ids = {anon_user_id(i) for i in ids}
            if side == "main":
                anon_ids.add("")  # события без человека, см. track_deletion
            Base.metadata.create_all(engine, checkfirst=False)
            version.create(engine)
            with engine.begin() as dst:
                dst.execute(insert(version), [dict(r) for r in src.execute(select(version)).mappings()])
                for name in (*SHARED, *OWNER_COLUMN, *ANON_OWNER_COLUMN):
                    table = tables[name]
                    if name in SHARED:
                        column, allowed = None, None
                    elif name in OWNER_COLUMN:
                        column, allowed = OWNER_COLUMN[name], ids
                    else:
                        column, allowed = ANON_OWNER_COLUMN[name], anon_ids
                    for part in src.execute(select(table)).mappings().partitions(BATCH):
                        rows = [dict(r) for r in part if column is None or r[column] in allowed]
                        if rows:
                            dst.execute(insert(table), rows)
                            report[name][side] += len(rows)
        for name, counts in report.items():
            total = len(src.execute(select(tables[name])).all())
            kept = counts["ru"] if name in SHARED else counts["ru"] + counts["main"]
            counts["dropped"] = total - kept
            if counts["dropped"] and name not in ANON_OWNER_COLUMN:
                raise RuntimeError(f"{name}: потеряно строк — {counts['dropped']}")
    return report


def main() -> None:
    ids_path, ru_path, main_path = map(Path, sys.argv[1:4])
    for path in (ru_path, main_path):
        if path.exists():
            sys.exit(f"{path} уже существует, не перезаписываю")
    from src.config.settings import ANALYTICS_SALT
    from src.db.base import engine

    if not ANALYTICS_SALT:
        sys.exit("Нет ANALYTICS_SALT: статистику не разделить")
    report = split(
        engine,
        {int(line) for line in ids_path.read_text().split()},
        create_engine(f"sqlite:///{ru_path.as_posix()}"),
        create_engine(f"sqlite:///{main_path.as_posix()}"),
    )
    print(f"{'таблица':<22}{'РФ':>8}{'остальные':>12}{'ничьи':>8}")
    for name, counts in report.items():
        print(f"{name:<22}{counts['ru']:>8}{counts['main']:>12}{counts['dropped']:>8}")


if __name__ == "__main__":
    main()
