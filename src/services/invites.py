"""Приглашения по личной ссылке (Этап 8, ADR-16).

Токен случайный и не связан с telegram_id. Открывший ссылку становится
инициатором заявки (user_a), пригласивший подтверждает её (user_b).
"""

import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import User
from src.services.analytics import track
from src.services.friends import get_friendship, send_request

SOURCE_INVITE = "invite"


def get_or_create_token(session: Session, user_id: int) -> str | None:
    """Токен личной ссылки. None, если пользователь не зарегистрирован."""
    user = session.get(User, user_id)
    if user is None or user.deleted_at_utc is not None:
        return None
    if user.invite_token is None:
        # 16 случайных байт = 22 символа base64url; лимит Telegram — 64.
        user.invite_token = secrets.token_urlsafe(16)
        track(session, "invite_created", user_id)
    return user.invite_token


def find_inviter(session: Session, token: str) -> User | None:
    return session.scalar(
        select(User).where(
            User.invite_token == token,
            User.deleted_at_utc.is_(None),
        )
    )


def open_invite(
    session: Session, user_id: int, token: str
) -> tuple[str, int | None]:
    """Обработать переход по ссылке. Возвращает (результат, id пригласившего).

    Результат: invalid | self | sent | auto_mutual | already_pending |
    already_mutual.
    """
    inviter = find_inviter(session, token)
    if inviter is None:
        track(session, "invite_opened", user_id, {"result": "invalid"})
        return "invalid", None
    result = send_request(
        session, user_id, inviter.telegram_id, source=SOURCE_INVITE
    )
    track(session, "invite_opened", user_id, {"result": result})
    if result == "sent":
        track(session, "friend_request_sent", user_id, {"via": SOURCE_INVITE})
    elif result == "auto_mutual":
        track(session, "friend_request_accepted", user_id, {"via": SOURCE_INVITE})
    return result, inviter.telegram_id


def via_payload(session: Session, user_id: int, other_id: int) -> dict | None:
    """Пометка для аналитики: дружба пришла по ссылке."""
    friendship = get_friendship(session, user_id, other_id)
    if friendship is None or friendship.source is None:
        return None
    return {"via": friendship.source}
