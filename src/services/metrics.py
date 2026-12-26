"""Показатели для автора (Этап 17): только итоги, без имён и id.

Всё считается из тех же таблиц и обезличенных событий, что и scripts/stats.py.
Города и страны сюда не попадают: история стран нужна только для закона.
Автор в расчёт не входит: он в друзьях почти у всех и завысил бы любую цифру.
Дни и недели — по UTC, неделя начинается в понедельник.
"""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import mean, median

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import AnalyticsEvent, Location, User
from src.keyboards import AUTHOR_USERNAME
from src.services.analytics import anon_user_id
from src.services.friends import find_user_by_username, friend_map, invite_owners

WEEK = timedelta(days=7)
CHART_WEEKS = 12
COHORTS = 8
COHORT_WEEKS = 6
# Столько друзей, не считая автора, нужно, чтобы карта была полезной.
CIRCLE = 2

# Это сделал бот или Telegram, а не сам человек.
NOT_ACTIVITY = {
    "nearby_notified", "city_check_sent", "trip_match_notified", "trip_prompt_soon",
    "trip_prompt_arrival", "trip_prompt_return", "bot_blocked", "bot_unblocked",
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


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _load(session: Session) -> tuple[dict[str, Person], list]:
    """Люди по обезличенному id и все события по порядку."""
    author = find_user_by_username(session, AUTHOR_USERNAME)
    author_id = author.telegram_id if author else None
    located = set(session.scalars(select(Location.user_id)))
    friends = friend_map(session)
    inviters = invite_owners(session)
    people = {
        anon_user_id(user_id): Person(
            registered=created,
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
    events = session.execute(
        select(
            AnalyticsEvent.event_type,
            AnalyticsEvent.user_id_anon,
            AnalyticsEvent.payload_json,
            AnalyticsEvent.created_at_utc,
        )
    ).all()
    # Не ORDER BY: события могут прийти из двух баз (src/db/split.py).
    # При равном времени регистрация первая: по ней судим о соседних событиях.
    events.sort(key=lambda e: (e.created_at_utc, e.event_type != "user_registered"))
    return people, events


def _apply(people: dict[str, Person], events: list) -> None:
    for kind, anon, payload, at in events:
        person = people.get(anon)
        if person is None:
            continue
        payload = payload or {}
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


def _weekly(people: list[Person], today: date) -> list[dict]:
    this_week = _monday(today)
    weeks = []
    for back in range(CHART_WEEKS - 1, -1, -1):
        start = this_week - back * WEEK
        end = start + timedelta(days=6)
        new = Counter(
            GROUPS.get(p.src, "other")
            for p in people
            if start <= p.registered.date() <= end
        )
        weeks.append(
            {
                "week": start.isoformat(),
                "new": {group: new[group] for group in ("friends", "links", "other")},
                "active": sum(p.active(start, end) for p in people),
            }
        )
    return weeks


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


def collect(session: Session, now: datetime, days: int = 0) -> dict:
    """Все показатели. days — период для воронки, источников и действий, 0 — всё время."""
    by_anon, events = _load(session)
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
        who = [e.user_id_anon for e in events
               if e.event_type in kinds and e.user_id_anon in by_anon
               and e.created_at_utc.date() >= since]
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
            "deleted": sum(e.event_type == "account_deleted" for e in events),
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
        "weeks": _weekly(people, today),
        "cohorts": _cohorts(people, today),
        "funnel": _outcome(recent, today),
        "sources": _sources(recent, today),
        "features": features,
        # С этого дня в активность идёт любое нажатие, раньше — только важные действия.
        "full_since": next(
            (e.created_at_utc.date().isoformat() for e in events if e.event_type == "active"),
            None,
        ),
    }
