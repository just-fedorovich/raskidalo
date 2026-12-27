"""Новинки бота для тех, кто уже в нём (ADR-50).

Кто зашёл сам, видит строку в меню и карточку на карте. Кто не заходил неделю,
может получить одно тихое сообщение. Здесь список новинок и выборка, тексты
вокруг них — в handlers/news.py.

Новая новинка — новая запись сверху NEWS. Письмо (letter) добавлять, только
когда Александр одобрил его текст: без него бот никому не пишет.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db import split
from src.db.models import AnalyticsEvent, City, Location, User, VisibilitySettings
from src.services.analytics import anon_user_id, track
from src.services.clock import utcnow
from src.services.friends import friend_ids
from src.services.metrics import NOT_ACTIVITY
from src.services.nearby import CHECK_HOURS, local_hour
from src.services.nudge import SENT as NEWCOMER_SENT, blocked_after, pushed

SHOWN, OPENED, SENT = "news_shown", "news_opened", "news_sent"
SHOW_DAYS = 3  # столько разных дней показываем строку, если её не трогают
AWAY = timedelta(days=7)
LETTER_EVERY = timedelta(days=30)
QUIET = timedelta(days=3)  # бот недавно что-то присылал сам
MAX_IGNORED = 2  # столько писем подряд без ответа — больше не пишем
# Сначала письмо получают TRIAL человек. Остальные — через TRIAL_WAIT и только
# если из первых бота заблокировали меньше TRIAL_BLOCKS.
TRIAL, TRIAL_BLOCKS, TRIAL_WAIT = 10, 2, timedelta(days=3)


@dataclass(frozen=True)
class Letter:
    since: datetime  # раньше не отправлять (UTC)
    friends: str  # у кого есть друзья; {friends} — сколько их
    alone: str  # у кого друзей ещё нет


@dataclass(frozen=True)
class News:
    key: str
    at: datetime  # когда выложили (UTC): пришедшим позже это не новость
    title: str
    text: str
    line: str | None = None  # строка в меню и карточка на карте; None — только в списке
    letter: Letter | None = None


# Свежие сверху.
NEWS: list[News] = [
    News(
        key="people",
        at=datetime(2026, 12, 27, 19, 5),
        title="Имена и фото",
        text="Друзей теперь видно с фамилией и фото из Telegram. Любого можно назвать "
        "по-своему, это имя видишь только ты. Своё фото можно скрыть в настройках.",
        line="Друзья теперь видят твоё фото из Telegram. Скрыть его можно в настройках.",
    ),
    News(
        key="hiding",
        at=datetime(2026, 12, 27, 18, 0),
        title="Невидимка на время",
        text="Спрятаться можно на день или на неделю. Потом невидимка выключится сама, "
        "а я предупрежу заранее.",
        line="Невидимку можно включить на день или на неделю.",
    ),
    News(
        key="towns",
        at=datetime(2026, 12, 27, 17, 59),
        title="Больше городов",
        text="Теперь есть города от 5 000 жителей. А район большого города я понимаю как сам "
        "город: Кунцево — это Москва.",
    ),
    News(
        key="hints",
        at=datetime(2026, 12, 27, 10, 20),
        title="Знакомые из чата",
        text="Под «👥 Друзьями» видно, кто ещё отметился в вашей перекличке. "
        "Добавить можно одним нажатием.",
    ),
    News(
        key="shortcut",
        at=datetime(2026, 12, 26, 23, 40),
        title="Карта на экране телефона",
        text="Ярлык встанет рядом с банком и будильником. Нажал, и сразу видно, кто где.",
        line="Карту можно поставить на экран телефона.",
    ),
    News(
        key="menu",
        at=datetime(2026, 12, 26, 21, 10),
        title="Короткое меню",
        text="Было одиннадцать кнопок, осталось шесть. Остальное разложено внутри.",
    ),
]


def _events(session: Session, user_id: int) -> list:
    """Все отметки о новинках у этого человека."""
    return session.execute(
        select(
            AnalyticsEvent.event_type, AnalyticsEvent.payload_json, AnalyticsEvent.created_at_utc
        ).where(
            AnalyticsEvent.user_id_anon == anon_user_id(user_id),
            AnalyticsEvent.event_type.in_((SHOWN, OPENED)),
        )
    ).all()


def _seen(events: list, key: str) -> bool:
    mine = [e for e in events if (e.payload_json or {}).get("news") == key]
    today = utcnow().date()
    # Сегодняшний показ не в счёт: за день строка не пропадает.
    days = {e.created_at_utc.date() for e in mine if e.event_type == SHOWN} - {today}
    return len(days) >= SHOW_DAYS or any(e.event_type == OPENED for e in mine)


def current(session: Session, user_id: int) -> News | None:
    """Самая свежая новинка, о которой человек ещё не знает."""
    user = session.get(User, user_id)
    if user is None:
        return None
    fresh = [n for n in NEWS if n.line and n.at > user.created_at_utc]
    if not fresh:
        return None
    events = _events(session, user_id)
    return next((n for n in fresh if not _seen(events, n.key)), None)


def mark_shown(session: Session, user_id: int, key: str) -> None:
    """Не чаще раза в день."""
    today = utcnow().date()
    if not any(
        e.event_type == SHOWN
        and (e.payload_json or {}).get("news") == key
        and e.created_at_utc.date() == today
        for e in _events(session, user_id)
    ):
        track(session, SHOWN, user_id, {"news": key})


def mark_opened(session: Session, user_id: int, key: str) -> None:
    if not any(
        e.event_type == OPENED and (e.payload_json or {}).get("news") == key
        for e in _events(session, user_id)
    ):
        track(session, OPENED, user_id, {"news": key})


# --- Тихое сообщение ---


@dataclass
class Outgoing:
    user_id: int
    news: News
    text: str
    has_friends: bool


def _room(session: Session, key: str, now: datetime) -> int | None:
    """Скольким ещё можно отправить это письмо. None — без ограничений."""
    sent = [
        row
        for row in session.execute(
            select(
                AnalyticsEvent.user_id_anon,
                AnalyticsEvent.payload_json,
                AnalyticsEvent.created_at_utc,
            ).where(AnalyticsEvent.event_type == SENT)
        ).all()
        if (row.payload_json or {}).get("news") == key
    ]
    first = sorted(sent, key=lambda row: row.created_at_utc)[:TRIAL]
    if blocked_after(session, first) >= TRIAL_BLOCKS:
        return 0
    if len(first) < TRIAL:
        return TRIAL - len(first)
    return None if now - first[-1].created_at_utc >= TRIAL_WAIT else 0


def _due(session: Session, user: User, news: News, now: datetime) -> Outgoing | None:
    user_id = user.telegram_id
    settings = session.get(VisibilitySettings, user_id)
    if settings is not None and not settings.send_news:
        return None
    location = session.get(Location, user_id)
    city = session.get(City, location.city_id) if location else None
    if city is None or local_hour(city) not in CHECK_HOURS:
        return None
    history = sorted(
        session.execute(
            select(
                AnalyticsEvent.event_type,
                AnalyticsEvent.payload_json,
                AnalyticsEvent.created_at_utc,
            ).where(AnalyticsEvent.user_id_anon == anon_user_id(user_id))
        ).all(),
        key=lambda e: e.created_at_utc,
    )
    blocks = [e for e in history if e.event_type in ("bot_blocked", "bot_unblocked")]
    if blocks and blocks[-1].event_type == "bot_blocked":
        return None
    active = [e.created_at_utc for e in history if e.event_type not in NOT_ACTIVITY]
    last_active = max([user.created_at_utc, *active])
    if last_active > now - AWAY or _seen(history, news.key):
        return None
    letters = [e for e in history if e.event_type == SENT]
    if any((e.payload_json or {}).get("news") == news.key for e in letters):
        return None
    if letters and letters[-1].created_at_utc > now - LETTER_EVERY:
        return None
    if sum(e.created_at_utc > last_active for e in letters) >= MAX_IGNORED:
        return None
    if any(e.event_type == NEWCOMER_SENT and e.created_at_utc > now - QUIET for e in history):
        return None
    if pushed(session, user_id, now - QUIET):
        return None
    friends = len(friend_ids(session, user_id))
    text = news.letter.friends.format(friends=friends) if friends else news.letter.alone
    return Outgoing(user_id, news, text, bool(friends))


def take_letters(session: Session) -> list[Outgoing]:
    """Кому пора написать. Отметка ставится до отправки: лучше потерять
    сообщение при сбое, чем прислать дважды."""
    now = utcnow()
    news = next((n for n in NEWS if n.letter and n.letter.since <= now), None)
    if news is None:
        return []
    room = _room(session, news.key, now)
    if room == 0:
        return []
    # Кто заходил на неделе, отсеивается сразу, без запросов по каждому.
    recent = defaultdict(set)
    for kind, anon in session.execute(
        select(AnalyticsEvent.event_type, AnalyticsEvent.user_id_anon).where(
            AnalyticsEvent.created_at_utc > now - AWAY
        )
    ):
        recent[anon].add(kind)
    users = session.scalars(
        select(User).where(User.created_at_utc < news.at, User.deleted_at_utc.is_(None))
    ).all()
    letters = []
    for user in users:
        if room is not None and len(letters) >= room:
            break
        if recent[anon_user_id(user.telegram_id)] - NOT_ACTIVITY:
            continue
        if not split.is_available(user.telegram_id):
            continue
        letter = _due(session, user, news, now)
        if letter is not None:
            track(session, SENT, user.telegram_id, {"news": news.key})
            session.flush()
            letters.append(letter)
    return letters
