"""Логика дружбы (Этап 4, ADR-12).

На дружбу две строки friend_links с общим link_id, у каждой стороны своя
(ADR-23). direction: out — отправил заявку, in — получил. status: pending
(ждёт ответа), mutual (друзья) или blocked (получатель запретил заявки). Строки меняются и удаляются только парой.
Отклонённая заявка удаляется — её можно отправить снова.

Кто на другой стороне связи, знает только этот модуль.
"""

import secrets
from collections import Counter
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from src.db.models import FriendLink, Location, User, VisibilitySettings
from src.services.clock import utcnow


# Больше заявок в сутки человек не отправит (Этап 14).
MAX_REQUESTS_PER_DAY = 50


def find_user_by_username(session: Session, username: str) -> User | None:
    """Активный пользователь по @username (без учёта регистра)."""
    uname = username.strip().lstrip("@").lower()
    if not uname:
        return None
    return session.scalar(
        select(User).where(
            func.lower(User.username) == uname,
            User.deleted_at_utc.is_(None),
        )
    )


def _other_ids(
    session: Session,
    user_id: int,
    status: str,
    direction: str | None = None,
    before: datetime | None = None,
) -> list[int]:
    """id тех, кто на другой стороне связей user_id.

    Два запроса, а не один: вторая сторона может быть в другой базе.
    """
    mine = select(FriendLink.link_id).where(
        FriendLink.owner_id == user_id, FriendLink.status == status
    )
    if direction:
        mine = mine.where(FriendLink.direction == direction)
    if before:
        mine = mine.where(FriendLink.created_at_utc < before)
    link_ids = session.scalars(mine).all()
    if not link_ids:
        return []
    return list(
        session.scalars(
            select(FriendLink.owner_id).where(
                FriendLink.link_id.in_(link_ids), FriendLink.owner_id != user_id
            )
        )
    )


def _people(session: Session, ids: list[int]) -> list[User]:
    """Люди вместе с городом и настройками.

    Всё берётся тремя запросами сразу: дальше session.get находит их в
    памяти, а не ходит в базу за каждым другом отдельно.
    """
    if not ids:
        return []
    loaded = session.info.setdefault("loaded", [])  # иначе сессия их забудет
    for model in (Location, VisibilitySettings):
        loaded += session.scalars(select(model).where(model.user_id.in_(ids)))
    users = session.scalars(select(User).where(User.telegram_id.in_(ids))).all()
    loaded += users
    return [user for user in users if user.deleted_at_utc is None]


def linked_ids(session: Session, user_id: int) -> set[int]:
    """Все, с кем уже есть дружба, заявка в любую сторону или запрет заявок."""
    link_ids = session.scalars(
        select(FriendLink.link_id).where(FriendLink.owner_id == user_id)
    ).all()
    if not link_ids:
        return set()
    return set(
        session.scalars(
            select(FriendLink.owner_id).where(
                FriendLink.link_id.in_(link_ids), FriendLink.owner_id != user_id
            )
        )
    )


def friend_ids(session: Session, user_id: int) -> list[int]:
    ids = _other_ids(session, user_id, "mutual")
    _people(session, ids)
    return ids


def friend_map(session: Session) -> dict[int, set[int]]:
    """Взаимные друзья сразу всех людей, для статистики."""
    pairs: dict[str, list[int]] = {}
    for link_id, owner_id in session.execute(
        select(FriendLink.link_id, FriendLink.owner_id).where(FriendLink.status == "mutual")
    ):
        pairs.setdefault(link_id, []).append(owner_id)
    friends: dict[int, set[int]] = {}
    for sides in pairs.values():
        for owner_id in sides:
            friends.setdefault(owner_id, set()).update(set(sides) - {owner_id})
    return friends


def invite_owners(session: Session) -> set[int]:
    """Звал сам — это тот, по чьей ссылке пришла заявка."""
    return set(
        session.scalars(
            select(FriendLink.owner_id).where(
                FriendLink.source == "invite", FriendLink.direction == "in"
            )
        )
    )


def circle_stats(
    session: Session, user_ids: set[int], author_id: int | None
) -> tuple[Counter[int], set[int]]:
    """Для Проверки 9: сколько у каждого друзей, не считая автора, и кто звал сам."""
    everyone = friend_map(session)
    friends = Counter(
        {user_id: len(everyone.get(user_id, set()) - {author_id}) for user_id in user_ids}
    )
    return friends, invite_owners(session) & user_ids


def get_friendship(session: Session, user_id: int, other_id: int) -> FriendLink | None:
    """Строка user_id о связи с other_id."""
    if user_id == other_id:
        return None  # сам себе не друг
    theirs = session.scalars(
        select(FriendLink.link_id).where(FriendLink.owner_id == other_id)
    ).all()
    if not theirs:
        return None
    return session.scalar(
        select(FriendLink).where(
            FriendLink.owner_id == user_id, FriendLink.link_id.in_(theirs)
        )
    )


def aliases(session: Session, owner_id: int) -> dict[int, str]:
    """Как owner_id сам назвал своих друзей: id друга -> имя.

    Два запроса, а не один: вторая сторона может быть в другой базе.
    """
    cache = session.info.setdefault("aliases", {})
    if owner_id not in cache:
        named = dict(
            session.execute(
                select(FriendLink.link_id, FriendLink.alias).where(
                    FriendLink.owner_id == owner_id, FriendLink.alias.is_not(None)
                )
            ).all()
        )
        others = (
            session.execute(
                select(FriendLink.owner_id, FriendLink.link_id).where(
                    FriendLink.link_id.in_(named), FriendLink.owner_id != owner_id
                )
            ).all()
            if named
            else []
        )
        cache[owner_id] = {other_id: named[link_id] for other_id, link_id in others}
    return cache[owner_id]


def set_alias(session: Session, owner_id: int, friend_id: int, alias: str | None) -> bool:
    """Назвать друга по-своему; None — вернуть имя из Telegram. False — не друзья."""
    link = get_friendship(session, owner_id, friend_id)
    if link is None or link.status != "mutual":
        return False
    link.alias = alias
    session.flush()
    session.info.get("aliases", {}).pop(owner_id, None)
    return True


def add_link(
    session: Session,
    from_id: int,
    to_id: int,
    status: str = "pending",
    source: str | None = None,
) -> None:
    link_id = secrets.token_hex(16)
    now = utcnow()
    session.add_all(
        FriendLink(
            link_id=link_id,
            owner_id=owner_id,
            direction=direction,
            status=status,
            source=source,
            created_at_utc=now,
        )
        for owner_id, direction in ((from_id, "out"), (to_id, "in"))
    )


def _make_mutual(session: Session, link_id: str) -> None:
    session.execute(
        update(FriendLink)
        .where(FriendLink.link_id == link_id)
        .values(status="mutual", mutual_at_utc=utcnow())
    )


def _delete_link(session: Session, link_id: str) -> None:
    session.execute(delete(FriendLink).where(FriendLink.link_id == link_id))


def delete_links(session: Session, user_id: int) -> None:
    """Удалить все дружбы и заявки человека, с обеих сторон (/deleteme)."""
    links = session.scalars(
        select(FriendLink.link_id).where(FriendLink.owner_id == user_id)
    ).all()
    session.execute(delete(FriendLink).where(FriendLink.link_id.in_(links)))


def send_request(
    session: Session, from_id: int, to_id: int, source: str | None = None
) -> str:
    """Отправить заявку. Результат:
    sent | auto_mutual | already_pending | already_mutual | self.
    """
    if from_id == to_id:
        return "self"
    existing = get_friendship(session, from_id, to_id)
    if existing is None:
        add_link(session, from_id, to_id, source=source)
        return "sent"
    if existing.status == "mutual":
        return "already_mutual"
    if existing.direction == "out":
        # Сюда попадает и запрет заявок: о нём отправителю не говорим.
        return "already_pending"
    if existing.status == "blocked":
        # Запретивший передумал и сам зовёт в друзья.
        _delete_link(session, existing.link_id)
        add_link(session, from_id, to_id, source=source)
        return "sent"
    # Встречная заявка = взаимное согласие (ADR-12).
    _make_mutual(session, existing.link_id)
    return "auto_mutual"


def can_find(session: Session, user_id: int, other_id: int) -> bool:
    """Можно ли user_id узнать, что other_id есть в боте («Меня можно найти»)."""
    link = get_friendship(session, user_id, other_id)
    if link is not None and not (link.status == "blocked" and link.direction == "out"):
        return True
    settings = session.get(VisibilitySettings, other_id)
    return settings is None or settings.findable


def request_by_id(
    session: Session, from_id: int, to_id: int, source: str | None, by_mark: bool = False
) -> str:
    """Заявка человеку, которого нашли сами, а не по его ссылке.

    К результатам send_request добавляются not_found (нет в боте или просил
    его не находить) и limit (слишком много заявок за сутки).
    by_mark — человек сам отметился в перекличке, поэтому виден всегда.
    """
    if from_id == to_id:
        return "self"
    user = session.get(User, to_id)
    if user is None or user.deleted_at_utc is not None:
        return "not_found"
    if not by_mark and not can_find(session, from_id, to_id):
        return "not_found"
    if get_friendship(session, from_id, to_id) is None and _sent_today(session, from_id) >= MAX_REQUESTS_PER_DAY:
        return "limit"
    result = send_request(session, from_id, to_id, source=source)
    session.flush()
    return result


def _sent_today(session: Session, user_id: int) -> int:
    return session.scalar(
        select(func.count())
        .select_from(FriendLink)
        .where(
            FriendLink.owner_id == user_id,
            FriendLink.direction == "out",
            FriendLink.created_at_utc >= utcnow() - timedelta(days=1),
        )
    )


def _awaits_answer(link: FriendLink | None) -> bool:
    return link is not None and link.status == "pending" and link.direction == "in"


def accept_request(session: Session, user_id: int, from_id: int) -> bool:
    """user_id принимает заявку, отправленную from_id."""
    friendship = get_friendship(session, user_id, from_id)
    if not _awaits_answer(friendship):
        return False
    _make_mutual(session, friendship.link_id)
    return True


def decline_request(session: Session, user_id: int, from_id: int) -> bool:
    """user_id отклоняет заявку от from_id: строка удаляется."""
    friendship = get_friendship(session, user_id, from_id)
    if not _awaits_answer(friendship):
        return False
    _delete_link(session, friendship.link_id)
    return True


def block_requests(session: Session, user_id: int, from_id: int) -> bool:
    """Отклонить заявку и больше не получать их от from_id."""
    friendship = get_friendship(session, user_id, from_id)
    if not _awaits_answer(friendship):
        return False
    session.execute(
        update(FriendLink)
        .where(FriendLink.link_id == friendship.link_id)
        .values(status="blocked")
    )
    return True


def incoming_before(session: Session, user_id: int, moment: datetime) -> list[int]:
    """От кого ждут ответа заявки, пришедшие раньше moment.

    Строго раньше: часы могут стоять несколько миллисекунд, и заявка, пришедшая
    сразу после показа списка, получит ту же метку. Её принимать нельзя.
    """
    return _other_ids(session, user_id, "pending", "in", before=moment)


def people(session: Session, ids: list[int]) -> list[User]:
    """Живые пользователи из ids, в том же порядке."""
    found = {user.telegram_id: user for user in _people(session, ids)}
    return [found[i] for i in ids if i in found]


def incoming_requests(session: Session, user_id: int) -> list[User]:
    """Кто прислал user_id заявки, ожидающие ответа."""
    return _people(session, _other_ids(session, user_id, "pending", "in"))


def outgoing_count(session: Session, user_id: int) -> int:
    """Сколько заявок user_id ждут ответа."""
    return len(_other_ids(session, user_id, "pending", "out"))


def list_friends(session: Session, user_id: int) -> list[User]:
    """Все взаимные друзья user_id."""
    return _people(session, _other_ids(session, user_id, "mutual"))


def remove_friend(session: Session, user_id: int, other_id: int) -> bool:
    """Удалить из друзей (Этап 6, флоу 0.5.7): взаимный разрыв.

    Обе строки дружбы удаляются совсем (hard delete, ADR-14) — повторную
    заявку можно отправить снова. Вторую сторону намеренно не
    уведомляем (privacy by default).
    """
    friendship = get_friendship(session, user_id, other_id)
    if friendship is None or friendship.status != "mutual":
        return False
    _delete_link(session, friendship.link_id)
    return True
