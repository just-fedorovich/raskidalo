"""Как показывать людей: имя с фамилией или своё имя для друга.

Своё имя видит только тот, кто его дал. Сам друг о нём не узнаёт.
"""

from html import escape

from sqlalchemy.orm import Session

from src.db.models import User
from src.services.friends import aliases

MAX_NAME = 64


def join_name(first_name: str | None, last_name: str | None) -> str:
    return " ".join(part for part in (first_name, last_name) if part)


def full_name(user: User) -> str:
    """Имя из Telegram."""
    return join_name(user.first_name, user.last_name) or user.username or "Без имени"


def name_for(session: Session, viewer_id: int | None, user: User) -> str:
    """Имя, под которым user знаком тому, кто смотрит."""
    own = aliases(session, viewer_id).get(user.telegram_id) if viewer_id else None
    return own or full_name(user)


def clean_alias(text: str) -> str | None:
    return " ".join(text.split())[:MAX_NAME].strip() or None


def name_link(name: str, user: User) -> str:
    """Имя для HTML-сообщения: нажатие открывает профиль с фото."""
    # По id Telegram открывает не всех: мешают настройки приватности.
    url = (
        f"https://t.me/{user.username}"
        if user.username
        else f"tg://user?id={user.telegram_id}"
    )
    return f'<a href="{url}">{escape(name)}</a>'
