"""Знакомые из переклички, которых человек ещё не добавил (ADR-46).

Бот показывает их внутри «Друзей», когда человек сам открыл раздел. «Скрыть»
прячет тех, кого человек уже видел; отметится кто-то новый — подсказка
вернётся с ним.
"""

from sqlalchemy.orm import Session

from src.db.models import User
from src.services import rolls
from src.services.friends import linked_ids, people


def candidates(session: Session, user_id: int) -> list[User]:
    """Отметились в тех же чатах, связи ещё нет и подсказку не скрывали."""
    ids = rolls.neighbours(session, user_id)
    if not ids:
        return []
    linked = linked_ids(session, user_id)
    hidden = rolls.hidden_keys(session, user_id)
    return people(
        session,
        [i for i in ids if i not in linked and rolls.hidden_key(user_id, i) not in hidden],
    )


def hide(session: Session, user_id: int) -> None:
    rolls.hide(session, user_id, [user.telegram_id for user in candidates(session, user_id)])
