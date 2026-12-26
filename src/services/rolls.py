"""Перекличка в чате (Этап 14, ADR-25).

Отметка появляется, только когда человек сам нажал кнопку в чате. Список
участников бот не запрашивает, а вместо id чата хранит его хеш.
"""

import base64
import hashlib
import hmac
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.config.settings import BOT_TOKEN
from src.db.models import RollMark, User
from src.services.clock import utcnow

PREFIX = "roll_"
KEEP_DAYS = 30
CODE_LENGTH = 22  # 16 байт в base64url


def _code(text: str) -> str:
    digest = hmac.new((BOT_TOKEN or "").encode(), text.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest[:16]).decode().rstrip("=")


def chat_key(chat_id: int) -> str:
    return _code(f"chat:{chat_id}")


def _pass(key: str, user_id: int, days_ago: int = 0) -> str:
    day = (utcnow() - timedelta(days=days_ago)).date()
    return _code(f"pass:{key}:{user_id}:{day}")


def make_payload(chat_id: int, user_id: int) -> str:
    """Параметр /start для нажавшего кнопку: другому человеку не подойдёт."""
    key = chat_key(chat_id)
    return f"{PREFIX}{key}{_pass(key, user_id)}"


def is_payload(payload: str) -> bool:
    """Код личной ссылки тоже может начаться с roll_, но он короче."""
    return payload.startswith(PREFIX) and len(payload) == len(PREFIX) + 2 * CODE_LENGTH


def read_payload(payload: str, user_id: int) -> str | None:
    """Ключ чата. None — ссылка чужая или старше суток."""
    codes = payload.removeprefix(PREFIX)
    key, given = codes[:CODE_LENGTH], codes[CODE_LENGTH:]
    valid = any(
        hmac.compare_digest(given.encode(), _pass(key, user_id, days).encode())
        for days in (0, 1)
    )
    return key if valid else None


def _fresh():
    return RollMark.created_at_utc >= utcnow() - timedelta(days=KEEP_DAYS)


def mark(session: Session, key: str, user_id: int) -> None:
    session.merge(RollMark(chat_key=key, user_id=user_id, created_at_utc=utcnow()))


def is_marked(session: Session, key: str, user_id: int) -> bool:
    return (
        session.scalar(
            select(RollMark.user_id).where(
                RollMark.chat_key == key, RollMark.user_id == user_id, _fresh()
            )
        )
        is not None
    )


def others(session: Session, key: str, user_id: int) -> list[User]:
    """Кто ещё отметился в этом чате, свежие сверху."""
    rows = session.execute(
        select(User, RollMark.created_at_utc)
        .join(RollMark, RollMark.user_id == User.telegram_id)
        .where(
            RollMark.chat_key == key,
            RollMark.user_id != user_id,
            User.deleted_at_utc.is_(None),
            _fresh(),
        )
    ).all()
    # Не ORDER BY: люди могут прийти из двух баз (src/db/split.py).
    rows.sort(key=lambda row: row.created_at_utc, reverse=True)
    return [row.User for row in rows]


def move_chat(session: Session, old_chat_id: int, new_chat_id: int) -> None:
    """Группа стала супергруппой: у неё новый id."""
    old, new = chat_key(old_chat_id), chat_key(new_chat_id)
    for row in session.scalars(select(RollMark).where(RollMark.chat_key == old)).all():
        session.merge(
            RollMark(chat_key=new, user_id=row.user_id, created_at_utc=row.created_at_utc)
        )
        session.delete(row)


def delete_user_marks(session: Session, user_id: int) -> None:
    session.execute(delete(RollMark).where(RollMark.user_id == user_id))


def purge_old(session: Session) -> None:
    session.execute(delete(RollMark).where(~_fresh()))
