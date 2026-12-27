"""Показатели для автора (Этап 17): только итоги, без имён и id.

Всё считается из тех же таблиц и обезличенных событий, что и scripts/stats.py.
Города и страны сюда не попадают: история стран нужна только для закона.
Автор входит только в число зарегистрированных: он в друзьях почти у всех и
завысил бы остальные цифры. Дни — по часам автора, неделя с понедельника.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import mean, median
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import AnalyticsEvent, Location, User
from src.keyboards import AUTHOR_USERNAME
from src.services.analytics import anon_user_id
from src.services.friends import find_user_by_username, friend_map, invite_owners
from src.services.presence import online

WEEK = timedelta(days=7)
CHART_DAYS = 30
CHART_HOURS = 24
COHORTS = 8
COHORT_WEEKS = 6
# Столько друзей, не считая автора, нужно, чтобы карта была полезной.
CIRCLE = 2

# Это сделал бот или Telegram, а не сам человек.
NOT_ACTIVITY = {
    "nearby_notified", "city_check_sent", "city_fixed", "trip_match_notified", "trip_prompt_soon",
    "trip_prompt_arrival", "trip_prompt_return", "bot_blocked", "bot_unblocked",
    "newcomer_nudge_sent", "news_sent",
}
SAW = {"friend_lookup", "city_lookup", "friends_viewed"}

FEATURES = [
    ("Открыли карту", {"webapp_opened"}),
    ("Смотрели, кто где, в чате", SAW),
    ("Указали или подтвердили город", {"location_updated", "location_confirmed"}),
    ("Отправили заявку в друзья", {"friend_request_sent"}),
    ("Приняли заявку", {"friend_request_accepted"}),
    ("Взяли личную ссылку", {"invite_created"}),
    ("Записали поездку", {"trip_created"}),
    ("Переслали билет", {"trip_shared"}),
    ("Начали перекличку в чате", {"roll_posted"}),
    ("Отметились в перекличке", {"roll_marked"}),
]

# Группа на графике -> источники.
GROUPS = {"invite": "friends", "roll": "friends", "link": "links"}
SOURCE_NAMES = {
    "invite": "Личная ссылка друга",
    "roll": "Перекличка в чате",
    "direct": "Без метки",
    "unknown": "Пришли до появления меток",
}


@dataclass
class Person:
    registered: datetime
    src: str = "unknown"
    label: str | None = None
    has_city: bool = False
    friends: int = 0
    invited: bool = False
    saw_friend: bool = False
    blocked: bool = False
    days: set[date] = field(default_factory=set)

    def active(self, first: date, last: date) -> bool:
        return any(first <= day <= last for day in self.days)

    def came_back(self) -> bool:
        return any(day >= self.registered.date() + WEEK for day in self.days)


class Event(NamedTuple):
    kind: str
    anon: str
    payload: dict
    at: datetime


_EVENT = (
    AnalyticsEvent.event_type,
    AnalyticsEvent.user_id_anon,
    AnalyticsEvent.payload_json,
    AnalyticsEvent.created_at_utc,
)


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _load(session: Session, shift: timedelta) -> tuple[dict[str, Person], list]:
    """Люди по обезличенному id и все события по порядку."""
    author = find_user_by_username(session, AUTHOR_USERNAME)
    author_id = author.telegram_id if author else None
    located = set(session.scalars(select(Location.user_id)))
    friends = friend_map(session)
    inviters = invite_owners(session)
    people = {
        anon_user_id(user_id): Person(
            registered=created + shift,
            has_city=user_id in located,
            friends=len(friends.get(user_id, set()) - {author_id}),
            invited=user_id in inviters,
        )
        for user_id, created in session.execute(
            select(User.telegram_id, User.created_at_utc).where(
                User.deleted_at_utc.is_(None)
            )
        )
        if user_id != author_id
    }
    events = [
        Event(kind, anon, payload or {}, at + shift)
        for kind, anon, payload, at in session.execute(select(*_EVENT))
    ]
    # Не ORDER BY: события могут прийти из двух баз (src/db/split.py).
    # При равном времени регистрация первая: по ней судим о соседних событиях.
    events.sort(key=lambda e: (e.at, e.kind != "user_registered"))
    return people, events


def _apply(people: dict[str, Person], events: list) -> None:
    for kind, anon, payload, at in events:
        person = people.get(anon)
        if person is None:
            continue
        if kind == "user_registered":
            # Вернулся после /deleteme: в users осталась дата первого входа.
            person.registered = at
            person.src = payload.get("src", "unknown")
            person.label = payload.get("label")
        elif person.src == "unknown" and at - person.registered < timedelta(minutes=1):
            # До появления меток источник виден по соседнему событию.
            if kind == "invite_opened" and payload.get("result") not in ("invalid", "self"):
                person.src = "invite"
            elif kind == "roll_marked":
                person.src = "roll"
        if (kind in SAW or kind == "webapp_opened") and payload.get("found", 0) > 0:
            person.saw_friend = True
        if kind in ("bot_blocked", "bot_unblocked"):
            person.blocked = kind == "bot_blocked"
        if kind not in NOT_ACTIVITY:
            person.days.add(at.date())


def _daily(people: list[Person], today: date) -> list[dict]:
    rows = []
    for back in range(CHART_DAYS - 1, -1, -1):
        day = today - timedelta(days=back)
        new = Counter(GROUPS.get(p.src, "other") for p in people if p.registered.date() == day)
        rows.append(
            {
                "day": day.isoformat(),
                "new": {group: new[group] for group in ("friends", "links", "other")},
                "active": sum(day in p.days for p in people),
            }
        )
    return rows


def _cohorts(people: list[Person], today: date) -> list[dict]:
    """Доля вернувшихся на N-й неделе после своей регистрации.

    Ячейка появляется, когда неделя N закончилась у всей когорты.
    """
    groups = defaultdict(list)
    for person in people:
        groups[_monday(person.registered.date())].append(person)
    rows = []
    for start in sorted(groups, reverse=True)[:COHORTS]:
        members = groups[start]
        cells = []
        for week in range(1, COHORT_WEEKS + 1):
            if start + (week + 2) * WEEK > today:
                break
            cells.append(
                sum(
                    p.active(
                        p.registered.date() + week * WEEK,
                        p.registered.date() + week * WEEK + timedelta(days=6),
                    )
                    for p in members
                )
            )
        rows.append({"week": start.isoformat(), "size": len(members), "back": cells})
    return rows


def _outcome(people: list[Person], today: date) -> dict:
    """Что стало с этими людьми."""
    # О возвращении можно судить, только если неделя уже прошла.
    old = [p for p in people if p.registered.date() + WEEK <= today]
    return {
        "came": len(people),
        "city": sum(p.has_city for p in people),
        "friend": sum(p.has_city and p.friends > 0 for p in people),
        "saw": sum(p.has_city and p.friends > 0 and p.saw_friend for p in people),
        "back": sum(p.came_back() for p in old),
        "back_of": len(old),
    }


def _sources(people: list[Person], today: date) -> list[dict]:
    groups = defaultdict(list)
    for person in people:
        name = person.label if person.src == "link" else SOURCE_NAMES.get(person.src, person.src)
        groups[person.src, name].append(person)
    rows = [
        {"name": name, "link": src == "link", **_outcome(members, today)}
        for (src, name), members in groups.items()
    ]
    return sorted(rows, key=lambda row: (-row["came"], row["name"]))


def live(session: Session, now: datetime) -> dict:
    """Прямо сейчас и за последние сутки. Читает мало: страница спрашивает часто."""
    author = find_user_by_username(session, AUTHOR_USERNAME)
    author_id = author.telegram_id if author else None
    users = set(session.scalars(select(User.telegram_id).where(User.deleted_at_utc.is_(None))))
    people = {anon_user_id(user_id) for user_id in users - {author_id}}
    this_hour = now.replace(minute=0, second=0, microsecond=0)
    first = this_hour - timedelta(hours=CHART_HOURS - 1)
    new = [Counter() for _ in range(CHART_HOURS)]
    active = [set() for _ in range(CHART_HOURS)]
    left = 0
    for row in session.execute(select(*_EVENT).where(AnalyticsEvent.created_at_utc >= first)):
        event = Event(*row)
        slot = min(int((event.at - first) / timedelta(hours=1)), CHART_HOURS - 1)
        if event.kind in ("account_deleted", "bot_blocked"):
            left += 1
        if event.anon not in people:
            continue
        if event.kind == "user_registered":
            new[slot][GROUPS.get((event.payload or {}).get("src"), "other")] += 1
        if event.kind not in NOT_ACTIVITY:
            active[slot].add(event.anon)
    return {
        "people": len(users),
        "online": len(online() & (users - {author_id})),
        "new_hour": sum(new[-1].values()),
        "new_day": sum(sum(c.values()) for c in new),
        "active_day": len(set().union(*active)),
        "left_day": left,
        "hours": [
            {
                "at": (first + timedelta(hours=i)).isoformat() + "Z",
                "new": {group: new[i][group] for group in ("friends", "links", "other")},
                "active": len(active[i]),
            }
            for i in range(CHART_HOURS)
        ],
    }


def collect(
    session: Session, now: datetime, days: int = 0, shift: timedelta = timedelta()
) -> dict:
    """Все показатели. days — период для воронки, источников и действий, 0 — всё время.

    shift — на сколько часы автора впереди UTC.
    """
    now += shift
    by_anon, events = _load(session, shift)
    _apply(by_anon, events)
    people = list(by_anon.values())
    today = now.date()
    since = today - timedelta(days=days - 1) if days else date.min

    with_city = [p for p in people if p.has_city]
    counts = [p.friends for p in with_city]
    recent = [p for p in people if p.registered.date() >= since]
    week_ago, month_ago = today - timedelta(days=6), today - timedelta(days=29)
    month = [p for p in people if p.active(month_ago, today)]
    features = []
    for name, kinds in FEATURES:
        who = [e.anon for e in events
               if e.kind in kinds and e.anon in by_anon and e.at.date() >= since]
        features.append({"name": name, "people": len(set(who)), "times": len(who)})

    return {
        "days": days,
        "now": {
            "people": len(people),
            "new_week": sum(p.registered.date() >= week_ago for p in people),
            "active_week": sum(p.active(week_ago, today) for p in people),
            "active_month": len(month),
            "circles": sum(p.has_city and p.friends >= CIRCLE for p in month),
            "inviters": sum(p.invited for p in people),
            "by_invite": sum(p.src in ("invite", "roll") for p in people),
            "blocked": sum(p.blocked for p in people),
            "deleted": sum(e.kind == "account_deleted" for e in events),
        },
        "friends": {
            "average": round(mean(counts), 1) if counts else 0,
            "median": median(counts) if counts else 0,
            "of": len(counts),
            "spread": [
                {"name": name, "people": sum(low <= n <= high for n in counts)}
                for name, low, high in (
                    ("0", 0, 0), ("1", 1, 1), ("2", 2, 2), ("3–5", 3, 5),
                    ("6–10", 6, 10), ("11+", 11, 10**9),
                )
            ],
        },
        "daily": _daily(people, today),
        "cohorts": _cohorts(people, today),
        "funnel": _outcome(recent, today),
        "sources": _sources(recent, today),
        "features": features,
        # С этого дня в активность идёт любое нажатие, раньше — только важные действия.
        "full_since": next(
            (e.at.date().isoformat() for e in events if e.kind == "active"),
            None,
        ),
    }
