import csv
import difflib
import math
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db.models import City, Country

MAX_RESULTS = 5
GEO_RADIUS_KM = 50  # радиус поиска города по геопозиции (флоу 0.5.2)
GEO_MAX_CANDIDATES = 3
SMALL_CITY = 40_000  # считаем столько, если население меньше 100 тыс.

# Кэши в памяти. Строятся один раз при первом обращении: SQLite не
# сравнивает кириллицу без учёта регистра, а расстояния быстрее считать
# по готовому списку координат (~30 тыс. городов). После перезаливки
# справочника бота нужно перезапустить (правило Ш.8 Этапа 3).
_index: dict[str, list[int]] | None = None
_coords: list[tuple[int, float, float]] | None = None


# Население крупных городов (от 100 тыс.) из того же справочника GeoNames:
# по нему Москва в выдаче стоит раньше тёзок. Ключ — City.id.
_population: dict[int, int] | None = None
_country_points: dict[str, int] = {}  # страна -> City.id
POPULATION_CSV = Path(__file__).resolve().parent.parent / "data" / "city_population.csv"


def population(city_id: int) -> int:
    """Население города; 0, если меньше 100 тыс. или неизвестно."""
    global _population
    if _population is None:
        rows = POPULATION_CSV.read_text(encoding="utf-8").split()
        _population = {
            int(key): int(value) for key, value in (row.split(",") for row in rows)
        }
    return _population.get(city_id, 0)


# Районы больших городов: в GeoNames Кунцево, Митте и Бруклин записаны рядом
# с Москвой, Берлином и Нью-Йорком как отдельные места. Ключ — id района,
# значение — id его города. Файл собирает scripts/build_city_districts.py.
_districts: dict[int, int] | None = None
_district_names: dict[str, list[int]] | None = None
DISTRICTS_CSV = POPULATION_CSV.with_name("city_districts.csv")


def districts() -> dict[int, int]:
    global _districts
    if _districts is None:
        rows = DISTRICTS_CSV.read_text(encoding="utf-8").split()
        _districts = {
            int(key): int(value) for key, value in (row.split(",") for row in rows)
        }
    return _districts


def city_of_district(session: Session, city_id: int) -> int:
    """id города, если это его район, иначе тот же id."""
    parent = districts().get(city_id)
    return parent if parent and session.get(City, parent) else city_id


def normalize(text: str) -> str:
    return text.strip().lower().replace("ё", "е")


def _get_index(session: Session) -> dict[str, list[int]]:
    """Название -> города. Районы лежат отдельно, см. _cities_of_district."""
    global _index, _district_names
    if _index is None:
        index: dict[str, list[int]] = {}
        in_city: dict[str, list[int]] = {}
        rows = session.execute(select(City.id, City.name_ru, City.name_en)).all()
        known = {row[0] for row in rows}
        for city_id, name_ru, name_en in rows:
            parent = districts().get(city_id)
            for name in (name_ru, name_en):
                if not name:
                    continue
                if parent in known:
                    key = normalize(name).replace("-", " ")
                    in_city.setdefault(key, []).append(parent)
                else:
                    index.setdefault(normalize(name), []).append(city_id)
        _index, _district_names = index, in_city
    return _index


def _cities_of_district(session: Session, query: str) -> list[int]:
    """«Кунцево» -> Москва. Только по полному названию района: по первым
    буквам Москва выпадала бы почти на любой запрос."""
    _get_index(session)
    ids = (_district_names or {}).get(normalize(query).replace("-", " "), [])
    return sorted(set(ids), key=population, reverse=True)


def _get_coords(session: Session) -> list[tuple[int, float, float]]:
    global _coords
    if _coords is None:
        rows = session.execute(select(City.id, City.latitude, City.longitude))
        found = {
            city_id: (city_id, latitude, longitude)
            for city_id, latitude, longitude in rows
            if latitude is not None and longitude is not None
        }
        _coords = [
            row for city_id, row in found.items() if districts().get(city_id) not in found
        ]
    return _coords


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Расстояние между точками на сфере (формула гаверсинусов), км."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def city_label(session: Session, city: City) -> str:
    """«Хайфа, Израиль» — название города и страны по-русски."""
    country = session.get(Country, city.country_code)
    country_name = country.name_ru if country else city.country_code
    return f"{city.name_ru}, {country_name}"


# Область и район тёзок внутри страны: City.id -> (область, район).
# Файл собирает scripts/build_city_regions.py.
_regions: dict[int, tuple[str, str]] | None = None
REGIONS_CSV = POPULATION_CSV.with_name("city_regions.csv")


def regions() -> dict[int, tuple[str, str]]:
    global _regions
    if _regions is None:
        with REGIONS_CSV.open(encoding="utf-8", newline="") as f:
            _regions = {int(i): (region, district) for i, region, district in csv.reader(f)}
    return _regions


def city_labels(session: Session, cities: Sequence[City]) -> list[str]:
    """Подписи кнопок для списка городов.

    Область добавляется, только если без неё кнопки одинаковые; если и
    область общая, вместо неё район.
    """
    labels = [city_label(session, city) for city in cities]
    for part in (0, 1):
        repeated = Counter(labels)
        for i, city in enumerate(cities):
            place = regions().get(city.id, ("", ""))[part]
            if repeated[labels[i]] > 1 and place:
                country = city_label(session, city).rsplit(", ", 1)[1]
                labels[i] = f"{city.name_ru}, {place}, {country}"
    return labels


def search_cities(session: Session, query: str) -> list[City]:
    """Поиск по любому написанию: точное -> префикс -> подстрока -> похожие."""
    q = normalize(query)
    if len(q) < 2:
        return []
    index = _get_index(session)

    of_district = _cities_of_district(session, q)
    matched: list[str] = []
    if q in index:
        matched = [q]
    if not matched and not of_district:
        matched = [name for name in index if name.startswith(q)]
    if not matched and not of_district:
        matched = [name for name in index if q in name]
    if not matched and not of_district:
        # Похожие идут от самого похожего, их порядок не трогаем.
        matched = difflib.get_close_matches(q, index, n=MAX_RESULTS, cutoff=0.75)

    else:
        matched.sort(key=len)

    # «Питер», «мск»: так город не записан ни на одном языке.
    alias = ALIASES.get(q.replace("-", " "))
    city_ids: list[int] = [alias] if alias and session.get(City, alias) else []
    for name in matched:
        for city_id in sorted(index[name], key=population, reverse=True):
            if city_id not in city_ids:
                city_ids.append(city_id)
    # «Сокол» — это и город, и район Москвы: предлагаем оба.
    of_district = [i for i in of_district if i not in city_ids][:MAX_RESULTS]
    city_ids = city_ids[: MAX_RESULTS - len(of_district)] + of_district
    cities = [session.get(City, city_id) for city_id in city_ids]
    return [city for city in cities if city is not None]


def suggest_cities(session: Session, query: str) -> list[City]:
    """Подсказки, пока человек печатает (Этап 15): крупные города первыми."""
    q = normalize(query).replace("-", " ")
    if len(q) < 2:
        return []
    ids = {ALIASES[q]} if q in ALIASES else set()
    exact = set(_get_loose_index(session).get(q, [])) | ids
    for name, city_ids in _get_loose_index(session).items():
        if name.startswith(q):
            ids.update(city_ids)
    of_district = _cities_of_district(session, q)
    if not ids and not of_district:
        # Опечатки ищем только в похожем на законченное слово: это долго.
        return search_cities(session, query) if len(q) >= 4 else []
    # «Рим» — это Рим, а не Римини, но деревня-тёзка большой город не прячет.
    ranked = sorted(
        ids,
        key=lambda i: (i in exact and population(i) > 0, population(i), i in exact),
        reverse=True,
    )[:MAX_RESULTS]
    if exact and not exact & set(ranked):
        ranked[-1] = min(exact)
    of_district = [i for i in of_district if i not in ranked][:MAX_RESULTS]
    ranked = ranked[: MAX_RESULTS - len(of_district)] + of_district
    cities = [session.get(City, city_id) for city_id in ranked]
    return [city for city in cities if city is not None]


def country_point(session: Session, country_code: str) -> City | None:
    """Город ближе всего к середине страны: туда ложится булавка друга,
    который показывает только страну. О его городе она ничего не говорит."""
    if country_code not in _country_points:
        cities = session.scalars(
            select(City).where(City.country_code == country_code)
        ).all()
        if not cities:
            return None
        lat = sum(c.latitude for c in cities) / len(cities)
        lon = sum(c.longitude for c in cities) / len(cities)
        middle = min(
            cities, key=lambda c: _distance_km(lat, lon, c.latitude, c.longitude)
        )
        _country_points[country_code] = middle.id
    return session.get(City, _country_points[country_code])


def nearest_cities(session: Session, latitude: float, longitude: float) -> list[City]:
    """До 3 городов в радиусе 50 км от точки (опция A флоу 0.5.2).

    Расстояние делим на размер города (корень третьей степени из населения):
    в Строгино до центра Красногорска ближе, чем до Кремля, но это Москва.
    """
    scored: list[tuple[float, int]] = []
    for city_id, city_lat, city_lon in _get_coords(session):
        distance = _distance_km(latitude, longitude, city_lat, city_lon)
        if distance <= GEO_RADIUS_KM:
            people = population(city_id) or SMALL_CITY
            scored.append((distance / people ** (1 / 3), city_id))
    scored.sort()
    cities = [session.get(City, city_id) for _, city_id in scored[:GEO_MAX_CANDIDATES]]
    return [city for city in cities if city is not None]


# Как города называют в разговоре. Значение — City.id (GeoNames).
ALIASES = {
    "питер": 498817, "спб": 498817, "мск": 524901, "екб": 1486209,
    "тель авив": 293397, "нью йорк": 5128581, "лос анджелес": 5368361,
    "бали": 1645528, "пхукет": 1151254,
}
CLEAR_WINNER = 3  # во сколько раз город должен быть крупнее тёзки
_loose_index: dict[str, list[int]] | None = None


def _get_loose_index(session: Session) -> dict[str, list[int]]:
    """Тот же индекс, но дефис равен пробелу: «Тель Авив» = «Тель-Авив»."""
    global _loose_index
    if _loose_index is None:
        loose: dict[str, list[int]] = {}
        for name, ids in _get_index(session).items():
            loose.setdefault(name.replace("-", " "), []).extend(ids)
        _loose_index = loose
    return _loose_index


def find_places(
    session: Session, candidates: list[list[str]], fuzzy: bool = True
) -> tuple[list[City], Country | None]:
    """Город или страна из фразы о поездке (Этап 12).

    candidates — варианты из trip_parse.place_candidates. Возвращает города
    (один, если сомнений нет) либо страну, если назвали её.
    """
    index = _get_loose_index(session)
    countries = {
        normalize(name).replace("-", " "): country
        for country in session.scalars(select(Country))
        for name in (country.name_ru, country.name_en)
        if name
    }
    for forms in candidates:
        ids: list[int] = []
        for form in forms:
            if form in ALIASES and session.get(City, ALIASES[form]) is not None:
                ids = [ALIASES[form]]
                break
            ids += [i for i in index.get(form, []) if i not in ids]
        if not ids:
            ids = [i for form in forms for i in _cities_of_district(session, form)]
        if not any(population(i) for i in ids):
            # «Франкфурт» — это скорее Франкфурт-на-Майне, чем тёзка в США.
            ids += [
                i
                for form in forms
                if len(form) >= 4
                for name in index
                if name.startswith(f"{form} ")
                for i in index[name]
                if population(i) and i not in ids
            ]
        ids.sort(key=population, reverse=True)
        country = next((countries[f] for f in forms if f in countries), None)
        # Сингапур — и город, и страна: крупный город важнее.
        if country is not None and (not ids or population(ids[0]) == 0):
            return [], country
        if ids:
            if len(ids) > 1 and population(ids[0]) > CLEAR_WINNER * population(ids[1]):
                ids = ids[:1]
            found = [session.get(City, i) for i in ids[:MAX_RESULTS]]
            return [city for city in found if city is not None], None
    if fuzzy and candidates:
        return search_cities(session, candidates[0][0]), None
    return [], None


def distance_between(a: City, b: City) -> int:
    """Расстояние между городами, км."""
    return round(_distance_km(a.latitude, a.longitude, b.latitude, b.longitude))


def biggest_cities(session: Session, country_code: str, limit: int) -> list[City]:
    cities = session.scalars(select(City).where(City.country_code == country_code))
    towns = [c for c in cities if c.id not in districts()]
    return sorted(towns, key=lambda c: population(c.id), reverse=True)[:limit]
