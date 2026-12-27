from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base

# После разделения номера случайные и длинные (src/db/split.py), в PostgreSQL
# им нужен BIGINT. В SQLite INTEGER и так вмещает 64 бита.
RowId = BigInteger().with_variant(Integer, "sqlite")


class User(Base):
    __tablename__ = "users"
    telegram_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    first_name: Mapped[str | None] = mapped_column(String(64))
    last_name: Mapped[str | None] = mapped_column(String(64))
    username: Mapped[str | None] = mapped_column(String(32))
    created_at_utc: Mapped[datetime] = mapped_column(DateTime)
    deleted_at_utc: Mapped[datetime | None] = mapped_column(DateTime)
    invite_token: Mapped[str | None] = mapped_column(String(32), unique=True, index=True)


class Country(Base):
    __tablename__ = "countries"
    code: Mapped[str] = mapped_column(String(2), primary_key=True)
    name_ru: Mapped[str] = mapped_column(String(64))
    name_en: Mapped[str] = mapped_column(String(64))


class City(Base):
    __tablename__ = "cities"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    country_code: Mapped[str] = mapped_column(ForeignKey("countries.code"))
    name_ru: Mapped[str] = mapped_column(String(128))
    name_en: Mapped[str] = mapped_column(String(128))
    name_local: Mapped[str | None] = mapped_column(String(128))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    timezone_iana: Mapped[str] = mapped_column(String(64))


class Location(Base):
    __tablename__ = "locations"
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.telegram_id"), primary_key=True
    )
    country_code: Mapped[str] = mapped_column(ForeignKey("countries.code"))
    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id"))
    updated_at_utc: Mapped[datetime] = mapped_column(DateTime)
    # Этап 10: когда сообщить друзьям о новом городе, какой город уже
    # объявлен и когда последний раз спрашивали «ты всё ещё в X?».
    announce_at_utc: Mapped[datetime | None] = mapped_column(DateTime)
    announced_city_id: Mapped[int | None] = mapped_column(Integer)
    last_check_at_utc: Mapped[datetime | None] = mapped_column(DateTime)


class FriendLink(Base):
    """Одна сторона дружбы или заявки (ADR-23).

    На дружбу две строки с общим случайным link_id, по одной у каждого.
    Кто на другой стороне, видно только по второй строке. Поэтому базы можно
    развести по странам: в каждой останутся строки только своих людей.
    """

    __tablename__ = "friend_links"
    link_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_id: Mapped[int] = mapped_column(
        ForeignKey("users.telegram_id"), primary_key=True, index=True
    )
    # out — владелец строки отправил заявку, in — получил.
    direction: Mapped[str] = mapped_column(String(3))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    source: Mapped[str | None] = mapped_column(String(16))
    created_at_utc: Mapped[datetime] = mapped_column(DateTime)
    mutual_at_utc: Mapped[datetime | None] = mapped_column(DateTime)
    # Как владелец строки сам назвал друга. Другу это имя не показываем.
    alias: Mapped[str | None] = mapped_column(String(64))


class VisibilitySettings(Base):
    __tablename__ = "visibility_settings"
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.telegram_id"), primary_key=True
    )
    level: Mapped[str] = mapped_column(String(16), default="friends")
    granularity: Mapped[str] = mapped_column(String(16), default="country_city")
    invisible_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    # Срок невидимки. Пусто — пока человек сам не выключит.
    invisible_until_utc: Mapped[datetime | None] = mapped_column(DateTime)
    invisible_warned: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )
    notify_nearby: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    ask_city: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    # Этап 14: находить по @username и в списке контактов Telegram.
    findable: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    # Показывать фото из Telegram на карте. Само фото в базе не хранится.
    show_photo: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())
    # Присылать редкие сообщения о новинках бота (ADR-50).
    send_news: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())


class RollMark(Base):
    """Человек сам отметился в перекличке чата (Этап 14). Живёт 30 дней."""

    __tablename__ = "roll_marks"
    # Хеш id чата: по нему нельзя узнать, какой это чат.
    chat_key: Mapped[str] = mapped_column(String(22), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.telegram_id"), primary_key=True, index=True
    )
    created_at_utc: Mapped[datetime] = mapped_column(DateTime)


class CountryStay(Base):
    """Отрезок времени в одной стране, без города. Не старше года.

    Зачем и когда пишется: src/services/residence.py.
    """

    __tablename__ = "country_stays"
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.telegram_id"), primary_key=True
    )
    started_on: Mapped[date] = mapped_column(Date, primary_key=True)
    # Первый день уже не там; пусто — человек там сейчас.
    ended_on: Mapped[date | None] = mapped_column(Date)
    country_code: Mapped[str] = mapped_column(String(2))


class RegionPerson(Base):
    """Кто хранится в базе РФ (ADR-23). Пусто, пока базу не разделили.

    Вместо telegram_id хеш, других сведений о человеке в основной базе нет.
    """

    __tablename__ = "region_people"
    person_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    region: Mapped[str] = mapped_column(String(8))


class AnalyticsEvent(Base):
    __tablename__ = "analytics_events"
    id: Mapped[int] = mapped_column(RowId, primary_key=True, autoincrement=True)
    event_type: Mapped[str] = mapped_column(String(32))
    user_id_anon: Mapped[str] = mapped_column(String(64))
    payload_json: Mapped[dict | None] = mapped_column(JSON)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime)


class Trip(Base):
    """Будущая или идущая поездка (Этап 12). Прошедшие удаляются."""

    __tablename__ = "trips"
    id: Mapped[int] = mapped_column(RowId, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.telegram_id"), index=True
    )
    city_id: Mapped[int] = mapped_column(ForeignKey("cities.id"), index=True)
    # Куда человек вернётся: его город на момент создания поездки.
    home_city_id: Mapped[int | None] = mapped_column(ForeignKey("cities.id"))
    date_from: Mapped[date] = mapped_column(Date)
    date_to: Mapped[date] = mapped_column(Date)
    created_at_utc: Mapped[datetime] = mapped_column(DateTime)
    # Когда нажали «Сказать своим»: второй раз не рассылаем.
    announced_at_utc: Mapped[datetime | None] = mapped_column(DateTime)
    # Когда сообщить друзьям, которые едут туда же; пусто — уже сообщили.
    match_at_utc: Mapped[datetime | None] = mapped_column(DateTime)
    # Последнее напоминание: soon | arrival | return.
    last_prompt: Mapped[str | None] = mapped_column(String(16))
