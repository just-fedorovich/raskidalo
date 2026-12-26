"""Логика дружбы (Этап 4, ADR-12).

На дружбу две строки friend_links с общим link_id, у каждой стороны своя
(ADR-23). direction: out — отправил заявку, in — получил. status: pending
(ждёт ответа), mutual (друзья) или blocked (получатель запретил заявки). Строки меняются и удаляются только парой.
Отклонённая заявка удаляется — её можно отправить снова.

Кто на другой стороне связи, знает только этот модуль.
"""

import secrets
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, aliased

from src.db.models import FriendLink, User, VisibilitySettings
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


def _other_ids(user_id: int, status: str, direction: str | None = None):
    """Запрос: id тех, кто на другой стороне связей user_id."""
    mine, theirs = aliased(FriendLink), aliased(FriendLink)
    query = (
        select(theirs.owner_id)
        .join(mine, mine.link_id == theirs.link_id)
        .where(
            mine.owner_id == user_id,
            theirs.owner_id != user_id,
            mine.status == status,
        )
    )
    return query.where(mine.direction == direction) if direction else query


def friend_ids(session: Session, user_id: int) -> list[int]:
    return list(session.scalars(_other_ids(user_id, "mutual")))


def get_friendship(session: Session, user_id: int, other_id: int) -> FriendLink | None:
    """Строка user_id о связи с other_id."""
    theirs = aliased(FriendLink)
    return session.scalar(
        select(FriendLink)
        .join(theirs, theirs.link_id == FriendLink.link_id)
        .where(
            FriendLink.owner_id == user_id,
            theirs.owner_id == other_id,
            theirs.owner_id != user_id,  # сам себе не друг
        )
    )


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
    mine = aliased(FriendLink)
    shown = select(mine.link_id).where(
        mine.owner_id == user_id, mine.created_at_utc < moment
    )
    theirs = aliased(FriendLink)
    return list(
        session.scalars(
            select(theirs.owner_id).where(
                theirs.link_id.in_(shown),
                theirs.owner_id.in_(_other_ids(user_id, "pending", "in")),
            )
        )
    )


def incoming_requests(session: Session, user_id: int) -> list[User]:
    """Кто прислал user_id заявки, ожидающие ответа."""
    return list(
        session.scalars(
            select(User).where(
                User.telegram_id.in_(_other_ids(user_id, "pending", "in")),
                User.deleted_at_utc.is_(None),
            )
        )
    )


def list_friends(session: Session, user_id: int) -> list[User]:
    """Все взаимные друзья user_id."""
    return list(
        session.scalars(
            select(User).where(
                User.telegram_id.in_(_other_ids(user_id, "mutual")),
                User.deleted_at_utc.is_(None),
            )
        )
    )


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
