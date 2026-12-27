"""Собирает src/data/city_districts.csv: район -> его город (id GeoNames).

Запуск из корня репозитория:
    python -m scripts.build_city_districts путь/к/cities15000.txt
Файл cities15000.txt лежит в cities15000.zip на download.geonames.org.

В справочнике GeoNames районы больших городов записаны как отдельные места:
Кунцево и Сетунь рядом с Москвой, Митте рядом с Берлином. Для бота это не
города, поэтому поиск вместо района предлагает сам город.
"""

import csv
import sys
from pathlib import Path

from src.services.cities import _distance_km

OUT = Path(__file__).resolve().parent.parent / "src/data/city_districts.csv"

# Город «достаёт» до своих районов тем дальше, чем он больше: REACH * корень
# третьей степени из населения, км. Москва (10 млн) — 43 км, миллионник — 20 км.
REACH = 0.2
# Помечены в GeoNames как районы, но живут как отдельные города.
SEPARATE = {
    6619347,  # Нави-Мумбаи
    8504423,  # Субанг-Джая
    11837657,  # Итикава
}
# Районы, которые в GeoNames не помечены или ближе к чужому городу.
EXTRA_BY_CITY = {
    524901: [  # Москва
        569273, 11238229, 521416, 481453, 518740, 8505053, 476368,
        511510, 857689,
    ],
    498817: [  # Санкт-Петербург
        493316, 527361,
    ],
    5128581: [  # Нью-Йорк
        5110266, 5110302, 5125771, 5133273, 5139568,
    ],
    2643743: [  # Лондон
        2634341, 2646003, 3345437, 6690583, 6690595, 2646976, 2636948, 2648997,
        11777624, 2638043,
    ],
    2988507: [  # Париж
        6269531, 3013131, 2988623, 3030864, 2997000, 2973189, 12808677, 3020216,
        12306362, 2988760, 2989487, 2986082, 3015772, 2989781, 12808675, 12808676,
        2983854, 3020270, 2970479, 2988394, 2994540, 3029372, 3029374, 3034610,
    ],
    2995469: [  # Марсель
        7284882, 7284884, 7284883, 7284887, 7284886, 7284885, 7284888, 7284889,
        7284890, 7284891, 7284892, 7284893, 7284894, 7284895, 7284896, 7284897,
    ],
    3067696: [  # Прага
        3069467, 3065743, 3072931, 3061412, 3077216,
    ],
    756135: [  # Варшава
        758470, 763442, 6545347,
    ],
    1609350: [  # Бангкок
        10128831, 1607327, 1606640, 1619460, 1609879, 7026842, 1610858, 7026885,
        1619278, 1605403, 1620924, 1619457, 1620706, 7026870, 1605843,
    ],
    745044: [  # Стамбул
        747158, 737071, 738329, 739549, 747340, 7627067, 751324,
    ],
    311046: [  # Измир
        7701384, 306641,
    ],
    323786: [  # Анкара
        6955677,
    ],
    4140963: [  # Вашингтон
        13526893, 13526890, 13526896,
    ],
    703448: [  # Киев
        13589474,
    ],
    292223: [  # Дубай
        292261,
    ],
}
EXTRA = {
    district: city for city, ids in EXTRA_BY_CITY.items() for district in ids
}


def build(rows: list[list[str]]) -> dict[int, int]:
    places = [
        (int(r[0]), float(r[4]), float(r[5]), r[7], r[8], int(r[14] or 0))
        for r in rows
    ]
    districts = [
        p for p in places
        if (p[3] == "PPLX" or p[0] in EXTRA) and p[0] not in SEPARATE
    ]
    skip = {p[0] for p in districts}
    cities: dict[str, list[tuple]] = {}
    for place in places:
        if place[0] not in skip and place[5] >= 50_000:
            cities.setdefault(place[4], []).append(place)

    parents: dict[int, int] = {}
    for city_id, lat, lon, _, country, people in districts:
        if city_id in EXTRA:
            parents[city_id] = EXTRA[city_id]
            continue
        # Из городов, которые достают до района, берём самый притягивающий:
        # Жулебино ближе к Люберцам, но это Москва.
        best: tuple[float, int] | None = None
        for parent_id, p_lat, p_lon, _, _, p_people in cities.get(country, []):
            if p_people <= people or abs(lat - p_lat) > 1:
                continue
            distance = _distance_km(lat, lon, p_lat, p_lon)
            if distance > REACH * p_people ** (1 / 3):
                continue
            pull = distance / p_people**0.5
            if best is None or pull < best[0]:
                best = (pull, parent_id)
        if best is not None:
            parents[city_id] = best[1]
    return parents


def main() -> None:
    with open(sys.argv[1], encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE))
    parents = build(rows)
    OUT.write_text(
        "".join(f"{a},{b}\n" for a, b in sorted(parents.items())),
        encoding="utf-8",
        newline="\n",
    )
    print(f"Районов: {len(parents)}")


if __name__ == "__main__":
    main()
