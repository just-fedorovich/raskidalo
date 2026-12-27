"""Собирает src/data/city_regions.csv: область и район для тёзок внутри страны.

Запуск из корня репозитория:
    python -m scripts.build_city_regions папка
В папке лежат cities5000.txt, admin1CodesASCII.txt, admin2Codes.txt и
alternateNamesV2.zip с download.geonames.org/export/dump.

Кнопки «Александровка, Россия» × 5 не различить. Бот добавляет на них
область (если и она общая, то район). Остальным городам область не нужна,
поэтому в файле только те, чьё название в стране встречается не раз.
"""

import csv
import re
import sys
from collections import Counter
from pathlib import Path

from scripts import load_cities
from src.services.cities import normalize

DATA = Path(__file__).resolve().parent.parent / "src/data"
OUT = DATA / "city_regions.csv"


def read(path: Path) -> list[list[str]]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE))


def main() -> None:
    folder = Path(sys.argv[1])
    places = read(folder / "cities5000.txt")
    codes = {}  # «RU.65» -> (название латиницей, id GeoNames)
    for name in ("admin1CodesASCII.txt", "admin2Codes.txt"):
        codes |= {r[0]: (r[1], int(r[3])) for r in read(folder / name)}

    load_cities._download_to_temp = lambda url: str(folder / "alternateNamesV2.zip")
    ids = {int(r[0]) for r in places} | {geoname_id for _, geoname_id in codes.values()}
    russian = load_cities.read_russian_names(ids)

    keys = {
        int(r[0]): {
            (r[8], normalize(name))
            for name in (russian.get(int(r[0]), r[2]), r[2])
        }
        for r in places
    }
    seen = Counter(key for names in keys.values() for key in names)

    def title(code: str) -> str:
        if code not in codes:
            return ""
        name, geoname_id = codes[code]
        label = russian.get(geoname_id, name)
        label = re.sub(r" [Оо]бласть$", " обл.", label)
        return re.sub(r" Край$", " край", label)

    rows = []
    for r in places:
        city_id = int(r[0])
        if not any(seen[key] > 1 for key in keys[city_id]):
            continue
        region, district = title(f"{r[8]}.{r[10]}"), title(f"{r[8]}.{r[10]}.{r[11]}")
        if region or district:
            rows.append([city_id, region, district])
    with OUT.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(sorted(rows))
    print(f"Тёзок с областью или районом: {len(rows)}")


if __name__ == "__main__":
    main()
