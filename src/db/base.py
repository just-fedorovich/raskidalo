from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from src.config.settings import DATABASE_URL


class Base(DeclarativeBase):
    pass


engine = create_engine(
    DATABASE_URL,
    # Без этого текст ошибки БД содержит имена и id людей и уходит в Sentry.
    hide_parameters=True,
)


if engine.dialect.name == "sqlite":

    @event.listens_for(engine, "connect")
    def _erase_deleted(connection, _record) -> None:
        # Удалённые строки затираются нулями, а не остаются в файле базы.
        connection.execute("PRAGMA secure_delete = ON")


SessionLocal = sessionmaker(bind=engine)