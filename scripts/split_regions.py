"""Разделить базу на РФ и остальных одной кнопкой (ADR-23).

Кнопка — переменная SPLIT_REGIONS на Railway, сервис после неё сам
перезапускается, и этот скрипт выполняется до старта бота:

  RU_DATABASE_URL задан          только проверка: сервер РФ отвечает, сколько
                                 людей туда уедет. Ничего не меняется.
  SPLIT_REGIONS=on               копия базы, перенос, сверка, стирание.
  SPLIT_REGIONS=undo             собрать всех обратно в одну базу.

Любой сбой до последнего шага оставляет всё в одной базе, и бот стартует
как раньше. Имена, номера и города в вывод не попадают.
"""

import sys

import sentry_sdk
from sqlalchemy import Connection, Engine, delete, func, insert, select, text

from src.config import settings
from src.db import split
from src.db.base import Base, engine
from src.db.models import FriendLink, Location, RegionPerson, RuStay, User
from src.db.regions import ANON_OWNER_COLUMN, OWNER_COLUMN
from src.services import backup
from src.services.analytics import anon_user_id
from src.services.clock import utcnow
from src.services.residence import home_region

CHUNK = 500


def residents(main: Connection) -> list[int]:
    """Кто по правилу из residence.py хранится в базе РФ."""
    rows = main.execute(select(Location.user_id, Location.country_code)).all()
    return sorted(i for i, country in rows if home_region(country, 0, split.MAIN) == split.RU)


def _rows_of(people: list[int]):
    """(таблица, условие) для всех строк этих людей частями, порядок для вставки."""
    anon = [anon_user_id(i) for i in people]
    for columns, owners in ((OWNER_COLUMN, people), (ANON_OWNER_COLUMN, anon)):
        for name, column in columns.items():
            table = Base.metadata.tables[name]
            for start in range(0, len(owners), CHUNK):
                yield table, table.c[column].in_(owners[start : start + CHUNK])


def _read(connection: Connection, table, condition) -> list[dict]:
    query = select(table).where(condition).order_by(*table.primary_key.columns)
    return [dict(row) for row in connection.execute(query).mappings()]


def _prepare(ru: Connection, main: Connection) -> None:
    """Таблицы и справочники в базе РФ, остатки прошлой попытки убрать."""
    if ru.dialect.has_table(ru, "users"):
        known = set(main.scalars(select(User.telegram_id)))
        if set(ru.scalars(select(User.telegram_id))) - known:
            raise RuntimeError("В базе РФ есть люди, которых нет в основной. Не трогаю её.")
        # Базу ещё не делили, значит всё это неполная копия основной.
        Base.metadata.drop_all(ru)
    Base.metadata.create_all(ru)
    ru.execute(text("DROP TABLE IF EXISTS alembic_version"))
    ru.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
    version = main.scalar(text("SELECT version_num FROM alembic_version"))
    ru.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": version})
    split.sync_shared(main, ru)


def do_split(main_engine: Engine, ru_engine: Engine) -> dict[str, int]:
    """Перенести людей РФ. Возвращает, сколько строк уехало из каждой таблицы."""
    moved = {name: 0 for name in (*OWNER_COLUMN, *ANON_OWNER_COLUMN)}
    with main_engine.connect() as main:
        # Никто не пишет в основную базу, пока люди переезжают.
        main.exec_driver_sql("BEGIN IMMEDIATE")
        people = residents(main)
        with ru_engine.begin() as ru:
            _prepare(ru, main)
            for table, condition in _rows_of(people):
                rows = _read(main, table, condition)
                if rows:
                    ru.execute(insert(table), rows)
                    moved[table.name] += len(rows)
        with ru_engine.connect() as ru:
            for table, condition in _rows_of(people):
                if _read(ru, table, condition) != _read(main, table, condition):
                    raise RuntimeError(f"{table.name}: в базе РФ не то, что в основной")
            total = ru.scalar(select(func.count()).select_from(User))
            if total != len(people):
                raise RuntimeError("В базе РФ лишние люди")
        with ru_engine.begin() as ru:
            today = utcnow().date()
            if people:
                ru.execute(
                    insert(RuStay), [{"user_id": i, "started_on": today} for i in people]
                )
        # Последний шаг, всё или ничего: здесь база становится разделённой.
        for table, condition in reversed(list(_rows_of(people))):
            main.execute(delete(table).where(condition))
        main.execute(
            insert(RegionPerson),
            [{"person_hash": split._seal(), "region": "sealed"}]
            + [{"person_hash": split.person_hash(i), "region": split.RU} for i in people],
        )
        main.commit()
    return moved


def undo(main_engine: Engine) -> int:
    """Собрать всех обратно. Можно прервать и запустить ещё раз."""
    split.settle()
    with split.ru_engine.connect() as ru:
        people = ru.scalars(select(User.telegram_id)).all()
    for telegram_id in people:
        split.move_person(telegram_id, split.MAIN)
    with main_engine.begin() as main:
        left = main.scalar(
            select(func.count()).select_from(RegionPerson).where(RegionPerson.region == split.RU)
        )
        if left:
            raise RuntimeError("Не все люди вернулись из базы РФ")
        main.execute(delete(RegionPerson))
        main.execute(delete(RuStay))
    return len(people)


def _vacuum(main_engine: Engine) -> None:
    """Файл пересобирается, чтобы от уехавших не осталось и пустых страниц."""
    with main_engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql("VACUUM")


def _check(main_engine: Engine, ru_engine: Engine) -> None:
    with ru_engine.connect() as ru:
        ru.execute(text("SELECT 1"))
    with main_engine.connect() as main:
        total = main.scalar(select(func.count()).select_from(User))
        people = residents(main)
        abroad = set(people)
        halves: dict[str, set[bool]] = {}
        for link_id, owner in main.execute(select(FriendLink.link_id, FriendLink.owner_id)):
            halves.setdefault(link_id, set()).add(owner in abroad)
    across = sum(len(sides) == 2 for sides in halves.values())
    print(f"Сервер РФ отвечает. Уедет людей: {len(people)} из {total}, "
          f"дружб через границу: {across}.")
    print("До SPLIT_REGIONS=on: уведомления в Роскомнадзор и политика уже обновлены?")


def run() -> None:
    action = settings.SPLIT_REGIONS
    if action not in ("", "on", "undo"):
        raise RuntimeError("SPLIT_REGIONS: можно on или undo")
    if split.is_split(engine):
        if action == "undo":
            split.connect_regions()
            print("Снова одна база, вернулось людей:", undo(engine))
        return
    if not settings.RU_DATABASE_URL:
        if action == "on":
            raise RuntimeError("Нет RU_DATABASE_URL: некуда переносить")
        return
    if not settings.ANALYTICS_SALT:
        raise RuntimeError("Нет ANALYTICS_SALT: людей из РФ будет не узнать")
    ru_engine = split.make_ru_engine()
    _check(engine, ru_engine)
    if action != "on":
        return
    if backup.enabled():
        print("Копия перед разделением:", backup.make_copy())
    elif settings.ENV != "dev":
        raise RuntimeError("Хранилище копий не настроено (BACKUP_*), без копии не делю")
    print("Разделено, уехало строк:", do_split(engine, ru_engine))
    _vacuum(engine)


def main() -> None:
    try:
        run()
    except Exception as error:
        # Бот всё равно стартует: в каком он режиме, решает отметка в базе.
        if settings.SENTRY_DSN:
            sentry_sdk.init(
                dsn=settings.SENTRY_DSN,
                environment=settings.ENV,
                include_local_variables=False,
            )
            sentry_sdk.capture_exception(error)
        print(f"Разделение не сделано: {type(error).__name__}: {error}", file=sys.stderr)


if __name__ == "__main__":
    main()
