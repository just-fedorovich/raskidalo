"""SQL-дамп БД в файл (Этап 7, бэкапы).

Только для локальной базы: копии прода не должны попадать на компьютер,
их делает сам бот (ADR-22, src/services/backup.py).

Запуск: python -m scripts.dump_db backups\raskidalo-local.sql

Файл пишется самим скриптом в UTF-8: конвейер PowerShell в системной
кодировке Windows превращал кириллицу в "?" (блок 7.C.5).
"""

import sqlite3
import sys

from src.config.settings import DATABASE_URL, ENV

if ENV != "dev":
    sys.exit("Прод не выгружаем: копии лежат в хранилище Railway (ADR-22).")

out_path = sys.argv[1] if len(sys.argv) > 1 else "backups/raskidalo-local.sql"
db_path = DATABASE_URL.replace("sqlite:///", "", 1)
con = sqlite3.connect(db_path)

with open(out_path, "w", encoding="utf-8", newline="\n") as f:
    for line in con.iterdump():
        f.write(line + "\n")
print("dump OK ->", out_path)
