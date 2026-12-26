"""Бот с двумя базами: люди из РФ отдельно, остальные в основной (ADR-23).

Пока базу не разделили, этот модуль ничего не меняет: connect_regions()
видит, что разделения не было, и бот работает с одной базой, как раньше.

После разделения сессия сама отправляет запрос в базу владельца строки.
Кто где хранится, записано в основной базе, в таблице region_people: вместо
telegram_id там хеш. Правило, кого куда, лежит в src/services/residence.py.

Один запрос не может соединять строки двух разных людей: они могут жить
в разных базах. Сначала получи id, потом вторым запросом данные.
"""

import hashlib
import hmac
import logging
import secrets
from collections import defaultdict

from sqlalchemy import Engine, create_engine, delete, event, func, insert, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.ext.horizontal_shard import ShardedSession
from sqlalchemy.orm import Session
from sqlalchemy.sql import operators, visitors
from sqlalchemy.sql.elements import BinaryExpression, BindParameter, BooleanClauseList, Grouping

from src.config import settings
from src.db import base
from src.db.models import AnalyticsEvent, FriendLink, RegionPerson, Trip, User
from src.db.regions import ANON_OWNER_COLUMN, OWNER_COLUMN, SHARED
from src.services.analytics import anon_user_id

MAIN, RU = "main", "ru"
# Человек живёт в основной базе, а в РФ могла остаться его копия: стереть.
STALE = "stale"
BATCH = 1000

log = logging.getLogger(__name__)

ru_engine: Engine | None = None  # None — база одна
_in_ru: set[str] = set()  # хеши людей из базы РФ
_suspended = False  # база РФ не отвечает


class RegionUnavailable(Exception):
    """Данные человека лежат в базе РФ, а она сейчас не отвечает."""


def person_hash(telegram_id: int) -> str:
    return anon_user_id(telegram_id)


def _seal() -> str:
    """Отметка «база разделена». Зависит от соли: с другой солью не совпадёт."""
    return hmac.new(
        settings.ANALYTICS_SALT.encode(), b"regions-split", hashlib.sha256
    ).hexdigest()


def is_split(engine: Engine) -> bool:
    if not inspect(engine).has_table("region_people"):
        return False
    with engine.connect() as c:
        known = c.scalar(select(func.count()).select_from(RegionPerson))
        sealed = c.scalar(
            select(RegionPerson.person_hash).where(RegionPerson.person_hash == _seal())
        )
    if known and not sealed:
        raise RuntimeError(
            "База разделена с другим ANALYTICS_SALT: верни прежнее значение, "
            "иначе бот не узнает людей из базы РФ."
        )
    return bool(sealed)


def make_ru_engine(url: str | None = None) -> Engine:
    address = make_url(url or settings.RU_DATABASE_URL)
    if address.drivername in ("postgres", "postgresql"):
        address = address.set(drivername="postgresql+psycopg")
    options: dict = {}
    if address.get_backend_name() == "postgresql":
        local = address.host in (None, "localhost", "127.0.0.1")
        if not local and address.query.get("sslmode") not in (
            "require", "verify-ca", "verify-full",
        ):
            raise RuntimeError("RU_DATABASE_URL: нужно шифрование, добавь ?sslmode=verify-full")
        options = {
            "pool_pre_ping": True,
            # Бот не должен надолго замирать, если сервер в РФ пропал.
            "connect_args": {
                "connect_timeout": 5,
                "tcp_user_timeout": 10000,
                "options": "-c statement_timeout=10000 -c lock_timeout=5000",
            },
        }
    engine = create_engine(address, hide_parameters=True, **options)
    if engine.dialect.name == "sqlite":
        event.listen(engine, "connect", base._erase_deleted)
    event.listen(engine, "handle_error", _on_ru_error)
    return engine


def _on_ru_error(context) -> None:
    global _suspended
    if context.is_disconnect or isinstance(
        context.sqlalchemy_exception, (OperationalError, InterfaceError)
    ):
        if not _suspended:
            log.error("База РФ не отвечает, люди из неё временно скрыты")
        _suspended = True


# --- Включение ---


def connect_regions() -> bool:
    """Вызвать при старте. True, если база разделена и бот работает с двумя."""
    if not is_split(base.engine):
        return False
    if not settings.RU_DATABASE_URL:
        raise RuntimeError("База разделена, но RU_DATABASE_URL не задан.")
    activate(make_ru_engine())
    return True


def start_regions() -> None:
    """Старт бота: подключить базы и убрать последствия прошлых сбоев."""
    global _suspended
    if connect_regions():
        _suspended = True  # пока не проверили
        try:
            ready = resume()
        except RuntimeError as error:
            ready = False
            log.error("%s", error)
        if not ready:
            log.error("База РФ не готова при старте, люди из неё временно скрыты")


def activate(engine: Engine) -> None:
    global ru_engine, _in_ru, _suspended
    with base.engine.connect() as c:
        _in_ru = set(
            c.scalars(select(RegionPerson.person_hash).where(RegionPerson.region == RU))
        )
    ru_engine, _suspended = engine, False
    base.SessionLocal.class_ = RegionSession
    base.SessionLocal.configure(bind=None, shards={MAIN: base.engine, RU: engine})


def deactivate() -> None:
    global ru_engine, _in_ru, _suspended
    ru_engine, _in_ru, _suspended = None, set(), False
    base.SessionLocal.class_ = Session
    base.SessionLocal.configure(bind=base.engine)
    base.SessionLocal.kw.pop("shards", None)


def region_of(telegram_id: int) -> str:
    return RU if person_hash(telegram_id) in _in_ru else MAIN


def is_available(telegram_id: int) -> bool:
    return not (_suspended and region_of(telegram_id) == RU)


def suspended() -> bool:
    return _suspended


# --- Куда идёт запрос ---


class RegionSession(ShardedSession):
    def __init__(self, **kw) -> None:
        kw.pop("bind", None)
        super().__init__(
            shard_chooser=_shard_for_object,
            identity_chooser=_shards_for_key,
            execute_chooser=_shards_for_query,
            **kw,
        )
        event.listen(self, "before_flush", _give_ids)


def _give_ids(session: Session, *_) -> None:
    """Счётчики двух баз выдали бы одинаковые номера, поэтому номер случайный."""
    for item in session.new:
        if isinstance(item, (Trip, AnalyticsEvent)) and item.id is None:
            item.id = secrets.randbits(53)


def _side(table: str, owner) -> str:
    if table in ANON_OWNER_COLUMN:
        return RU if owner in _in_ru else MAIN
    return region_of(owner)


def _require(side: str) -> str:
    if side == RU and _suspended:
        raise RegionUnavailable
    return side


def _shard_for_object(mapper, instance, clause=None) -> str:
    if instance is None:
        return MAIN
    table = mapper.local_table.name
    column = OWNER_COLUMN.get(table) or ANON_OWNER_COLUMN.get(table)
    if column is None:
        return MAIN
    return _require(_side(table, getattr(instance, column)))


def _shards_for_key(mapper, primary_key, **_) -> list[str]:
    table = mapper.local_table.name
    column = OWNER_COLUMN.get(table)
    if column is None and table not in ANON_OWNER_COLUMN:
        return [MAIN]
    names = [c.name for c in mapper.primary_key]
    if column in names:
        return [region_of(primary_key[names.index(column)])]
    return [MAIN, RU]


def _conditions(clause):
    """Условия, соединённые через AND: только они сужают выбор базы."""
    if isinstance(clause, Grouping):
        yield from _conditions(clause.element)
    elif isinstance(clause, BooleanClauseList) and clause.operator is operators.and_:
        for part in clause.clauses:
            yield from _conditions(part)
    elif isinstance(clause, BinaryExpression):
        yield clause


def _table_of(column) -> str | None:
    table = getattr(column, "table", None)
    table = getattr(table, "element", table)  # aliased()
    return getattr(table, "name", None)


def _shards_for_query(state) -> list[str]:
    statement = state.statement
    tables = {
        _table_of(e) for e in visitors.iterate(statement) if e.__visit_name__ == "column"
    } - {None}
    if tables and tables <= {*SHARED, RegionPerson.__tablename__}:
        return [MAIN]

    sides = {MAIN, RU}
    given = state.parameters if isinstance(state.parameters, dict) else {}
    for condition in _conditions(getattr(statement, "whereclause", None)):
        table = _table_of(condition.left)
        column = OWNER_COLUMN.get(table) or ANON_OWNER_COLUMN.get(table)
        if column is None or getattr(condition.left, "name", None) != column:
            continue
        if not isinstance(condition.right, BindParameter):
            continue
        value = given.get(condition.right.key, condition.right.effective_value)
        if condition.operator is operators.eq and value is not None:
            sides &= {_side(table, value)}
        elif condition.operator is operators.in_op and value is not None:
            sides &= {_side(table, owner) for owner in value} or {MAIN}
    if not sides:
        raise RuntimeError("Запрос соединяет людей из разных баз, см. src/db/split.py")
    if len(sides) == 2:
        _check_mergeable(statement)
        if _suspended:
            sides = {MAIN}
    # РФ первой: если она оборвётся, в основной базе не останется открытого чтения.
    return [_require(side) for side in sorted(sides, reverse=True)]


def _check_mergeable(statement) -> None:
    """Итог по двум базам нельзя получить склейкой: count, limit, distinct."""
    limited = getattr(statement, "_limit_clause", None) is not None
    counted = any(
        getattr(c, "__visit_name__", "") == "function"
        for c in getattr(statement, "_raw_columns", ())
    )
    if limited or counted:
        raise RuntimeError("Запрос считает по двум базам сразу, см. src/db/split.py")


# --- Перенос человека ---


def _owned(telegram_id: int):
    """(таблица, условие) для всех строк человека, в порядке вставки."""
    tables = base.Base.metadata.tables
    for name, column in OWNER_COLUMN.items():
        yield tables[name], tables[name].c[column] == telegram_id
    for name, column in ANON_OWNER_COLUMN.items():
        yield tables[name], tables[name].c[column] == anon_user_id(telegram_id)


def _copy(telegram_id: int, source, target) -> None:
    for table, mine in _owned(telegram_id):
        rows = [dict(r) for r in source.execute(select(table).where(mine)).mappings()]
        if rows:
            target.execute(insert(table), rows)


def _erase(telegram_id: int, connection) -> None:
    for table, mine in reversed(list(_owned(telegram_id))):
        connection.execute(delete(table).where(mine))


def _note(connection, telegram_id: int, region: str | None) -> None:
    key = person_hash(telegram_id)
    connection.execute(delete(RegionPerson).where(RegionPerson.person_hash == key))
    if region is not None:
        connection.execute(insert(RegionPerson).values(person_hash=key, region=region))


def move_person(telegram_id: int, target: str) -> None:
    """Перенести человека целиком. Вызывать, когда нет открытой сессии.

    Где человек живёт, решает одна запись в основной базе. Обрыв на любом
    шаге оставляет его в одной базе, а лишнюю копию в РФ сотрёт settle().
    """
    if region_of(telegram_id) == target:
        return
    _require(RU)
    if target == RU:
        with base.engine.begin() as main:
            _note(main, telegram_id, STALE)
        with base.engine.connect() as main, ru_engine.begin() as ru:
            _erase(telegram_id, ru)
            _copy(telegram_id, main, ru)
        with base.engine.begin() as main:
            _erase(telegram_id, main)
            _note(main, telegram_id, RU)
        _in_ru.add(person_hash(telegram_id))
    else:
        with ru_engine.connect() as ru, base.engine.begin() as main:
            _copy(telegram_id, ru, main)
            _note(main, telegram_id, STALE)
        _in_ru.discard(person_hash(telegram_id))
        with ru_engine.begin() as ru:
            _erase(telegram_id, ru)
        with base.engine.begin() as main:
            _note(main, telegram_id, None)


# --- Порядок после сбоев ---


def settle() -> None:
    """Стереть лишние копии и починить половинки дружб. Для старта и сбоев."""
    with base.engine.connect() as main:
        stale = set(
            main.scalars(select(RegionPerson.person_hash).where(RegionPerson.region == STALE))
        )
    with ru_engine.begin() as ru:
        people = {person_hash(i): i for i in ru.scalars(select(User.telegram_id))}
        for key in stale & people.keys():
            _erase(people[key], ru)
    # Основную базу вернули из копии, снятой до переезда человека: верим базе РФ.
    for key in people.keys() - stale - _in_ru:
        with base.engine.begin() as main:
            _erase(people[key], main)
            _note(main, people[key], RU)
        _in_ru.add(key)
    if stale:
        with base.engine.begin() as main:
            main.execute(delete(RegionPerson).where(RegionPerson.region == STALE))
    _repair_links()


def _repair_links() -> None:
    """Связь меняется в двух базах двумя шагами, второй мог не дойти.

    Пропала половина — дружбу удаляли, стираем вторую. Статусы разные —
    верим той половине, что уже не ждёт ответа.
    """
    halves = defaultdict(list)
    for engine in (base.engine, ru_engine):
        with engine.connect() as c:
            for row in c.execute(
                select(FriendLink.link_id, FriendLink.status, FriendLink.mutual_at_utc)
            ):
                halves[row.link_id].append((engine, row))
    for link_id, sides in halves.items():
        same = FriendLink.__table__.c.link_id == link_id
        if len(sides) == 1:
            with sides[0][0].begin() as c:
                c.execute(FriendLink.__table__.delete().where(same))
        elif len({row.status for _, row in sides}) > 1:
            done = next(row for _, row in sides if row.status != "pending")
            for engine, _ in sides:
                with engine.begin() as c:
                    c.execute(
                        FriendLink.__table__.update()
                        .where(same)
                        .values(status=done.status, mutual_at_utc=done.mutual_at_utc)
                    )


def version_of(engine: Engine) -> str | None:
    if not inspect(engine).has_table("alembic_version"):
        return None
    with engine.connect() as c:
        return c.scalar(text("SELECT version_num FROM alembic_version"))


def resume() -> bool:
    """База РФ снова отвечает? Сначала порядок в ней, потом люди видны."""
    global _suspended
    if ru_engine is None or not _suspended:
        return False
    try:
        if version_of(ru_engine) != version_of(base.engine):
            raise RuntimeError("Схема базы РФ отстала: перезапусти сервис бота.")
        settle()
    except DBAPIError:
        return False  # всё ещё не отвечает
    _suspended = False
    log.warning("База РФ снова отвечает")
    return True


def sync_shared(source, target) -> None:
    """Справочники в базе РФ те же, что в основной: добавить и обновить."""
    for name in SHARED:
        table = base.Base.metadata.tables[name]
        key = list(table.primary_key.columns)[0]
        there = {r[key.name]: dict(r) for r in target.execute(select(table)).mappings()}
        fresh = []
        for row in source.execute(select(table)).mappings():
            old = there.get(row[key.name])
            if old is None:
                fresh.append(dict(row))
            elif old != dict(row):
                target.execute(table.update().where(key == row[key.name]).values(**row))
        for start in range(0, len(fresh), BATCH):
            target.execute(insert(table), fresh[start : start + BATCH])
