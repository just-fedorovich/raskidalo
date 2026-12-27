"""Собирает src/data/cities_small.csv: места от 5 000 жителей, которых нет в боте.

Запуск из корня репозитория:
    python -m scripts.build_small_cities путь/к/cities5000.txt \\
        путь/к/cities15000.txt путь/к/alternateNamesV2.zip
Все три файла лежат на download.geonames.org/export/dump.

Бот был загружен из cities15000, и районных центров вроде Рузы в нём не было.
Миграция c7e1a5b90d24 добавляет города из этого файла в базу при выкладке.
"""

import csv
import sys
from pathlib import Path

from scripts import load_cities

OUT = Path(__file__).resolve().parent.parent / "src/data/cities_small.csv"
# Город мог перейти порог 15 000 уже после загрузки базы: такие берём тоже,
# миграция пропустит те, что в базе уже есть.
MARGIN = 20_000


def read(path: str) -> list[list[str]]:
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE))


def main() -> None:
    small_path, big_path, names_path = sys.argv[1:4]
    big = {int(r[0]) for r in read(big_path)}
    rows = [
        r for r in read(small_path)
        if int(r[0]) not in big or int(r[14] or 0) < MARGIN
    ]
    load_cities._download_to_temp = lambda url: names_path  # уже скачан
    russian = load_cities.read_russian_names({int(r[0]) for r in rows})
    with OUT.open("w", encoding="utf-8", newline="") as f:
        out = csv.writer(f, lineterminator="\n")
        for r in sorted(rows, key=lambda r: int(r[0])):
            city_id, name_en = int(r[0]), r[2] or r[1]
            out.writerow(
                [city_id, r[8], russian.get(city_id, name_en)[:128], name_en[:128],
                 r[1][:128], r[4], r[5], r[17] or "UTC"]
            )
    print(f"Городов: {len(rows)}, с русским названием: {len(russian)}")


if __name__ == "__main__":
    main()
