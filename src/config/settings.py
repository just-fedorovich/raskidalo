import os
from pathlib import Path

from dotenv import load_dotenv

# .env лежит на VeraCrypt-томе, не в репозитории (ADR-8).
# Если буква смонтированного диска отличается от R: — задай переменную окружения RASKIDALO_ENV_PATH.
ENV_PATH = Path(os.getenv("RASKIDALO_ENV_PATH", r"R:\raskidalo\.env"))
load_dotenv(ENV_PATH)

ENV = os.getenv("ENV", "dev")
BOT_TOKEN = os.getenv(
    "TELEGRAM_BOT_TOKEN_DEV" if ENV == "dev" else "TELEGRAM_BOT_TOKEN_PROD"
)
SENTRY_DSN = os.getenv("SENTRY_DSN", "")
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./raskidalo.sqlite")

# Секрет для анонимизации telegram_id в аналитике (Этап 2).
ANALYTICS_SALT = os.getenv("ANALYTICS_SALT", "")

# База людей из РФ (ADR-23). Пусто — база одна. Порядок действий: scripts/split_regions.py
RU_DATABASE_URL = os.getenv("RU_DATABASE_URL", "")
# on — разделить базу при следующем запуске, undo — соединить обратно.
SPLIT_REGIONS = os.getenv("SPLIT_REGIONS", "").strip().lower()

# Webapp (Этап 15): публичный адрес, https://… Пусто — webapp выключен целиком.
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
PORT = int(os.getenv("PORT", "") or 8080)

# Дашборд автора в Notion (Этап 17). Ключ внутреннего подключения Notion; пусто — выключено.
NOTION_TOKEN = os.getenv("NOTION_TOKEN", "").strip()
# Таблица «Данные статистики». Это адрес, а не секрет: без ключа он бесполезен.
NOTION_STATS_SOURCE = (
    os.getenv("NOTION_STATS_SOURCE", "").strip() or "442ca3ec-9e32-8124-b7d5-000bdc38bc96"
)

# Хранилище копий базы (ADR-22). Заданы только на проде, на компьютере пусто.
BACKUP_BUCKET = os.getenv("BACKUP_BUCKET", "")
BACKUP_ENDPOINT = os.getenv("BACKUP_ENDPOINT", "")
BACKUP_REGION = os.getenv("BACKUP_REGION", "") or "auto"
BACKUP_ACCESS_KEY_ID = os.getenv("BACKUP_ACCESS_KEY_ID", "")
BACKUP_SECRET_ACCESS_KEY = os.getenv("BACKUP_SECRET_ACCESS_KEY", "")
