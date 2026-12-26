"""Восстановление прод-базы из хранилища. Запускать на сервере Railway.

python -m scripts.restore_backup                 список копий
python -m scripts.restore_backup latest          скачать и проверить, базу не трогать
python -m scripts.restore_backup latest --apply  заменить базу; потом перезапустить сервис
Вместо latest можно указать имя копии из списка.
"""

import argparse
import os
from pathlib import Path

from src.db.base import engine
from src.services.backup import _client, fetch, list_copies

parser = argparse.ArgumentParser()
parser.add_argument("key", nargs="?")
parser.add_argument("--apply", action="store_true")
args = parser.parse_args()

client = _client()
copies = list_copies(client)
if args.key is None:
    for item in copies:
        print(item["Key"], item["Size"] // 1024, "КБ")
else:
    key = copies[-1]["Key"] if args.key == "latest" else args.key
    database = Path(engine.url.database)
    fresh = database.with_name(database.name + ".restored")
    try:
        print("Копия цела:", key, "пользователей:", fetch(client, key, fresh))
        if args.apply:
            # Прежняя база остаётся рядом, пока её не удалят вручную.
            if database.exists():
                os.replace(database, database.with_name(database.name + ".before-restore"))
            os.replace(fresh, database)
            print("База заменена. Теперь перезапусти сервис в Railway.")
    finally:
        fresh.unlink(missing_ok=True)
