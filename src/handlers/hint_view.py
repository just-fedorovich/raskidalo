"""Тексты и кнопки подсказки и сообщения новичку (ADR-46)."""

from collections import Counter

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from src.db.models import User

MAX_PEOPLE = 8
MAX_REQUESTS = 5


def _label(user: User) -> str:
    name = user.first_name or "Без имени"
    return f"{name} (@{user.username})" if user.username else name


def names(people: list[User]) -> list[str]:
    """Имена для текста и кнопок. Тёзки различаются по @username."""
    first = Counter(p.first_name for p in people)
    return [
        p.first_name if p.first_name and first[p.first_name] == 1 else _label(p)
        for p in people
    ]


def listed(people: list[User]) -> str:
    """«Маша и Олег», «Маша, Олег и Аня», «…, Аня и ещё 3»."""
    shown = names(people[:MAX_PEOPLE])
    rest = len(people) - len(shown)
    if rest:
        return f"{', '.join(shown)} и ещё {rest}"
    return shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} и {shown[-1]}"


def _add_rows(people: list[User]) -> list[list[InlineKeyboardButton]]:
    buttons = [
        InlineKeyboardButton(text=f"➕ {name}"[:40], callback_data=f"hint_add:{p.telegram_id}")
        for p, name in zip(people, names(people[:MAX_PEOPLE]))
    ]
    return [buttons[i : i + 2] for i in range(0, len(buttons), 2)]


def hint_message(people: list[User]) -> tuple[str, InlineKeyboardMarkup]:
    """Под «Друзьями»."""
    text = f"Из вашего чата здесь ещё {listed(people)}. Добавить?"
    hide = [InlineKeyboardButton(text="Скрыть", callback_data="hint_hide")]
    return text, InlineKeyboardMarkup(inline_keyboard=[*_add_rows(people), hide])


def roll_nudge(people: list[User]) -> tuple[str, InlineKeyboardMarkup]:
    """Новичку на следующий день: в его чате есть знакомые."""
    shown = ", ".join(names(people[:MAX_PEOPLE]))
    if len(people) > MAX_PEOPLE:
        shown += f" и ещё {len(people) - MAX_PEOPLE}"
    text = f"Из вашего чата отметились ещё: {shown}. Добавить?"
    return text, InlineKeyboardMarkup(inline_keyboard=_add_rows(people))


def request_nudge(people: list[User]) -> tuple[str, InlineKeyboardMarkup]:
    """Новичку на следующий день: кто-то ждёт ответа на заявку."""
    one = len(people) == 1
    text = (
        f"{listed(people)} {'ждёт' if one else 'ждут'} ответа. "
        f"Примешь {'заявку' if one else 'заявки'}, и вы увидите города друг друга."
    )
    rows = [
        [
            InlineKeyboardButton(
                text="✅ Принять" if one else f"✅ {name}"[:40],
                callback_data=f"fr_accept:{p.telegram_id}",
            ),
            InlineKeyboardButton(
                text="❌ Отклонить" if one else "❌", callback_data=f"fr_decline:{p.telegram_id}"
            ),
        ]
        for p, name in zip(people, names(people[:MAX_REQUESTS]))
    ]
    return text, InlineKeyboardMarkup(inline_keyboard=rows)
