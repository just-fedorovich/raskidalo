"""Вырезает токены Telegram-ботов из всего, что уходит в Sentry.

Токен — часть URL Bot API (https://api.telegram.org/bot<токен>/getUpdates),
поэтому без фильтра он попадает в breadcrumbs HTTP-запросов.
"""

import re
from typing import Any

_TOKEN_RE = re.compile(r"\d{6,}(?::|%3A)[A-Za-z0-9_-]{30,}", re.IGNORECASE)


def scrub(value: Any) -> Any:
    if isinstance(value, str):
        return _TOKEN_RE.sub("<bot-token>", value)
    if isinstance(value, dict):
        return {scrub(k): scrub(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(scrub(v) for v in value)
    return value


def scrub_event(event: Any, hint: Any) -> Any:
    return scrub(event)
