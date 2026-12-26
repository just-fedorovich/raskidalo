"""Откуда пришёл новичок (Этап 17).

Метку для поста или сайта придумывает автор: t.me/бот?start=src_vk. Она
попадает только в событие user_registered, то есть в обезличенную статистику.
"""

import re

PREFIX = "src_"
# Telegram пропускает в ?start= до 64 знаков: латиница, цифры, «_» и «-».
_LABEL = re.compile(r"[a-z0-9_-]{1,60}")


def read_label(payload: str) -> str | None:
    """Метка из параметра /start. None — это не метка."""
    if not payload.startswith(PREFIX):
        return None
    label = payload.removeprefix(PREFIX).lower()
    return label if _LABEL.fullmatch(label) else None


def origin(label: str | None, roll: bool, invite: str | None) -> dict:
    """Что записать в user_registered. invite — результат open_invite."""
    if roll:
        return {"src": "roll"}
    if label:
        return {"src": "link", "label": label}
    if invite not in (None, "invalid", "self"):
        return {"src": "invite"}
    return {"src": "direct"}
