"""Вход в webapp: подпись Telegram вместо пароля (Этап 15).

Telegram передаёт странице строку initData, подписанную токеном бота. Кто
пришёл, решаем только по ней: любые id из самого запроса не в счёт.
"""

from datetime import timedelta

from aiogram.utils.web_app import WebAppUser, safe_parse_webapp_init_data

from src.services.clock import utcnow

# Строку могут подсмотреть, поэтому живёт она недолго. Открыл заново — новая.
MAX_AGE = timedelta(hours=12)


def read_user(token: str, header: str) -> WebAppUser | None:
    """Кто прислал запрос. None — подписи нет, она чужая или устарела."""
    scheme, _, init_data = header.partition(" ")
    if scheme != "tma" or not init_data:
        return None
    try:
        data = safe_parse_webapp_init_data(token, init_data)
    except ValueError:  # сюда же попадает ошибка разбора pydantic
        return None
    age = utcnow() - data.auth_date.replace(tzinfo=None)
    if data.user is None or data.user.is_bot or age > MAX_AGE:
        return None
    return data.user
