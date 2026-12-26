"""Полное удаление аккаунта (Этап 7, флоу 0.5.6, ADR-9).

Пользователь — soft delete (deleted_at_utc + затирание имени),
чтобы повторный /start мог реактивировать аккаунт (ветка Этапа 2).
Локация, настройки и дружбы — hard delete (privacy by default).
События аналитики этого человека тоже стираются (ADR-22).
"""

from sqlalchemy import delete
from sqlalchemy.orm import Session

from src.db.models import Location, User, VisibilitySettings
from src.services.analytics import forget, track_deletion
from src.services.clock import utcnow
from src.services.friends import delete_links
from src.services.photos import forget_photo
from src.services.residence import delete_user_stays
from src.services.rolls import delete_user_marks
from src.services.trips import delete_user_trips


def delete_account(session: Session, user_id: int) -> bool:
    """False, если пользователь не найден или уже удалён."""
    user = session.get(User, user_id)
    if user is None or user.deleted_at_utc is not None:
        return False
    session.execute(delete(Location).where(Location.user_id == user_id))
    session.execute(
        delete(VisibilitySettings).where(VisibilitySettings.user_id == user_id)
    )
    delete_links(session, user_id)
    delete_user_trips(session, user_id)
    delete_user_marks(session, user_id)
    delete_user_stays(session, user_id)
    forget(session, user_id)
    forget_photo(user_id)
    track_deletion(session)
    user.first_name = "Удалённый аккаунт"
    user.last_name = None
    user.username = None
    user.invite_token = None
    user.deleted_at_utc = utcnow()
    return True
