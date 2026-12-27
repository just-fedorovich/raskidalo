"""Настройки приватности (Этап 6, флоу 0.5.5).

level: 'friends' — локацию видят только взаимные друзья; 'none' — никто.
granularity: 'country_city' | 'country_only' | 'nothing' — что именно видно.
invisible_mode: невидимка — временный «выключатель» поверх level (ADR-14).
Срок невидимки — в src/services/hiding.py.
notify_nearby: сообщать, когда друг приехал в мой город (Этап 10).
ask_city: раз в 3–4 недели спрашивать «ты всё ещё в X?» (Этап 10).
findable: можно ли найти меня по @username и в контактах Telegram (Этап 14).
show_photo: показывать друзьям моё фото из Telegram (src/services/photos.py).
send_news: присылать редкие сообщения о новинках бота (ADR-50).

Строка настроек создаётся при регистрации (Этап 2); get_settings страхует
случай, когда её нет (старые записи), — создаёт с дефолтами ADR-1.
"""

from sqlalchemy.orm import Session

from src.db.models import VisibilitySettings

LEVELS = ("friends", "none")
GRANULARITIES = ("country_city", "country_only", "nothing")
# Для человека level и granularity — один вопрос: что видят друзья.
SEE = {"city": "country_city", "country": "country_only", "none": "nothing"}


def get_see(settings: VisibilitySettings) -> str:
    """city | country | none."""
    if settings.level == "none":
        return "none"
    return {v: k for k, v in SEE.items()}.get(settings.granularity, "city")


def set_see(settings: VisibilitySettings, see: str) -> None:
    settings.level = "friends"
    settings.granularity = SEE[see]


def get_settings(session: Session, user_id: int) -> VisibilitySettings:
    """Настройки пользователя (user_id = telegram_id, правило 5.F)."""
    settings = session.get(VisibilitySettings, user_id)
    if settings is None:
        settings = VisibilitySettings(
            user_id=user_id,
            level="friends",
            granularity="country_city",
            invisible_mode=False,
            notify_nearby=True,
            ask_city=True,
            findable=True,
            show_photo=True,
            send_news=True,
        )
        session.add(settings)
        session.flush()
    return settings
