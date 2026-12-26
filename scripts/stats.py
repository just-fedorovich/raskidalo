"""Воронка и приглашения (Этап 8). Только чтение, без имён и id.

Запуск:  python -m scripts.stats
         python -m scripts.stats --since 2027-01-01
--since: в воронке — кто зарегистрировался с этой даты (UTC),
в приглашениях и городах — события с этой даты.
Раздел «Кружок» считает Проверку 9: тех же людей, но без автора бота.
"""

import argparse
import sys
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import select

from src.db.base import SessionLocal
from src.db.split import connect_regions
from src.db.models import AnalyticsEvent, FriendLink, Location, User
from src.keyboards import AUTHOR_USERNAME
from src.services.analytics import anon_user_id
from src.services.clock import utcnow
from src.services.friends import circle_stats, find_user_by_username

sys.stdout.reconfigure(encoding="utf-8")

parser = argparse.ArgumentParser()
parser.add_argument("--since", type=datetime.fromisoformat, default=datetime.min)
since = parser.parse_args().since

connect_regions()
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
    befriended = set(
        session.scalars(
            select(FriendLink.owner_id).where(FriendLink.status == "mutual")
        )
    )
    author = find_user_by_username(session, AUTHOR_USERNAME)
    author_id = author.telegram_id if author else None
    circle = users - {author_id}
    friends, inviters = circle_stats(session, circle, author_id)
    created = dict(session.execute(select(User.telegram_id, User.created_at_utc)).all())
    updated = dict(session.execute(select(Location.user_id, Location.updated_at_utc)).all())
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
city_changes = 0
city_changers: set[str] = set()
returns: Counter[str] = Counter()
trips_with_friends = 0

for event_type, anon, payload, created_at in events:
    payload = payload or {}
    recent = created_at >= since
    if event_type in ("friend_lookup", "city_lookup", "friends_viewed", "webapp_opened"):
        if payload.get("found", 0) > 0:
            searched.add(anon)
    elif event_type == "location_updated":
        if recent and payload.get("moved"):
            city_changes += 1
            city_changers.add(anon)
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
        elif payload.get("via"):
            returns[f"via_{payload['via']}"] += 1
    elif event_type in ("roll_posted", "roll_marked"):
        returns[event_type] += 1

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
row("увидели, где друг", len(with_search), len(with_friend))
print("\nКружок (без автора, % от всех в кружке)")
if author_id is None:
    print(f"  @{AUTHOR_USERNAME} в базе не найден: автор посчитан вместе со всеми")
returned = {
    u for u in circle if u in updated and updated[u] >= created[u] + timedelta(days=7)
}
row("зарегистрировались", len(circle))
row("2+ друга, кроме автора", sum(n >= 2 for n in friends.values()), len(circle))
row("позвали кого-то сами", len(inviters), len(circle))
row("вернулись к городу через 7+ дней", len(returned), len(circle))
print("\nПриглашения")
row("создали личную ссылку", invites_created)
row("открыли чужую ссылку (люди)", len(opened))
row("дружб заключено по ссылке", accepted)
row("дружб из контактов Telegram", returns["via_picker"] + returns["via_contact"])
row("перекличек начато в чатах", returns["roll_posted"])
row("нажатий «Я тут»", returns["roll_marked"])
row("дружб из перекличек", returns["via_chat"])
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
