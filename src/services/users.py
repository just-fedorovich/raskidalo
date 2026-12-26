from sqlalchemy.orm import Session

from src.db import split
from src.db.models import Location, User, VisibilitySettings
from src.services.clock import utcnow


def _ensure_visibility(session: Session, telegram_id: int) -> None:
    """Создаёт настройки видимости с дефолтами ADR-2, если их ещё нет."""
    if session.get(VisibilitySettings, telegram_id) is None:
        session.add(VisibilitySettings(user_id=telegram_id))


def register_user(
    session: Session,
    telegram_id: int,
    first_name: str | None,
    username: str | None,
    last_name: str | None = None,
) -> bool:
    """Регистрация/возврат по флоу 0.5.1.

    Возвращает True, если пользователь новый (или реактивирован после
    /deleteme), и False, если уже активен.
    """
    user = session.get(User, telegram_id)

    if split.ru_engine is not None and (user is None or user.deleted_at_utc is not None):
        # База разделена, а где хранить новичка, ещё неизвестно. Имя запишем
        # вместе с городом (update_name), чтобы оно не попало в чужую базу.
        first_name = username = last_name = None

    if user is None:
        session.add(
            User(
                telegram_id=telegram_id,
                first_name=first_name,
                last_name=last_name,
                username=username,
                created_at_utc=utcnow(),
                deleted_at_utc=None,
            )
        )
        _ensure_visibility(session, telegram_id)
        return True

    if user.deleted_at_utc is not None:
        # Был удалён через /deleteme — заводим как нового (флоу 0.5.1, ветка 5).
        user.first_name = first_name
        user.last_name = last_name
        user.username = username
        user.deleted_at_utc = None
        _ensure_visibility(session, telegram_id)
        return True

    # Активен: освежаем имя и username из Telegram (ADR-2).
    user.first_name = first_name
    user.last_name = last_name
    user.username = username
    return False


def update_name(
    session: Session,
    telegram_id: int,
    first_name: str | None,
    username: str | None,
    last_name: str | None = None,
) -> None:
    """Имя новичка, когда город уже выбран и база известна."""
    user = session.get(User, telegram_id)
    if user is not None and user.deleted_at_utc is None:
        user.first_name, user.username = first_name, username
        user.last_name = last_name


def refresh_name(session: Session, tg_user) -> None:
    """Человек сменил имя в Telegram: обновить и у нас, не дожидаясь /start."""
    if split.ru_engine is not None and session.get(Location, tg_user.id) is None:
        return  # новичок: где хранить имя, ещё неизвестно (см. register_user)
    update_name(
        session, tg_user.id, tg_user.first_name, tg_user.username, tg_user.last_name
    )
