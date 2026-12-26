"""Воронка и приглашения (Этап 8). Только чтение, без имён и id.

Запуск:  python -m scripts.stats
         python -m scripts.stats --since 2027-01-01
--since: в воронке — кто зарегистрировался с этой даты (UTC),
в приглашениях и городах — события с этой даты.
"""

import argparse
import sys
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import select

from src.db.base import SessionLocal
from src.db.models import AnalyticsEvent, Friendship, Location, User
from src.services.analytics import anon_user_id
from src.services.clock import utcnow

sys.stdout.reconfigure(encoding="utf-8")

parser = argparse.ArgumentParser()
parser.add_argument("--since", type=datetime.fromisoformat, default=datetime.min)
since = parser.parse_args().since

with SessionLocal() as session:
    users = set(
        session.scalars(
            select(User.telegram_id).where(
                User.deleted_at_utc.is_(None), User.created_at_utc >= since
            )
        )
    )
    located = set(session.scalars(select(Location.user_id)))
    fresh = set(
        session.scalars(
            select(Location.user_id).where(
                Location.updated_at_utc >= utcnow() - timedelta(days=30)
            )
        )
    )
    befriended: set[int] = set()
    for a, b in session.execute(
        select(Friendship.user_a_id, Friendship.user_b_id).where(
            Friendship.status == "mutual"
        )
    ):
        befriended |= {a, b}
    # Все события нужны целиком: смена города сравнивается с предыдущим.
    events = session.execute(
        select(
            AnalyticsEvent.event_type,
            AnalyticsEvent.user_id_anon,
            AnalyticsEvent.payload_json,
            AnalyticsEvent.created_at_utc,
        ).order_by(AnalyticsEvent.id)
    ).all()

searched: set[str] = set()
invites_created = 0
opened: set[str] = set()
accepted = 0
last_city: dict[str, int] = {}
city_changes = 0
city_changers: set[str] = set()
returns: Counter[str] = Counter()
trips_with_friends = 0

for event_type, anon, payload, created_at in events:
    payload = payload or {}
    recent = created_at >= since
    if event_type in ("friend_lookup", "city_lookup"):
        if payload.get("found", 0) > 0:
            searched.add(anon)
    elif event_type == "location_updated":
        city_id = payload.get("city_id")
        if recent and anon in last_city and last_city[anon] != city_id:
            city_changes += 1
            city_changers.add(anon)
        last_city[anon] = city_id
    elif not recent:
        continue
    elif event_type in ("nearby_notified", "city_check_sent", "location_confirmed"):
        returns[event_type] += 1
    elif event_type.startswith("trip_"):
        returns[event_type] += 1
        if event_type == "trip_created" and payload.get("found", 0) > 0:
            trips_with_friends += 1
    elif event_type == "invite_created":
        invites_created += 1
    elif event_type == "invite_opened":
        if payload.get("result") not in ("self", "invalid"):
            opened.add(anon)
    elif event_type == "friend_request_accepted":
        if payload.get("via") == "invite":
            accepted += 1

with_city = users & located
with_friend = with_city & befriended
with_search = {u for u in with_friend if anon_user_id(u) in searched}


def row(label: str, count: int, previous: int | None = None) -> None:
    share = f"{count / previous:>6.0%}" if previous else ""
    print(f"  {label:<32}{count:>5}{share}")


print("Воронка (люди, % от предыдущего шага)")
row("/start", len(users))
row("указали город", len(with_city), len(users))
row("есть взаимный друг", len(with_friend), len(with_city))
row("нашли друга поиском", len(with_search), len(with_friend))
print("\nПриглашения")
row("создали личную ссылку", invites_created)
row("открыли чужую ссылку (люди)", len(opened))
row("дружб заключено по ссылке", accepted)
print("\nГорода")
row("смен города", city_changes)
row("людей сменили город", len(city_changers))
print("\nВозврат")
row("город свежее 30 дней (люди)", len(with_city & fresh), len(with_city))
row("«друг в твоём городе» отправлено", returns["nearby_notified"])
row("«ты всё ещё в X?» отправлено", returns["city_check_sent"])
row("город подтверждён кнопкой", returns["location_confirmed"])
print("\nПоездки")
row("создано поездок", returns["trip_created"])
row("из них сразу нашлись свои", trips_with_friends)
row("«сказать своим»", returns["trip_announced"])
row("«давай увидимся»", returns["trip_meet"])
row("билетов переслать", returns["trip_shared"])
row("совпадений отправлено", returns["trip_match_notified"])
