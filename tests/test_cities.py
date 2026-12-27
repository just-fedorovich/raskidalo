"""Районы больших городов бот не выдаёт за города (Кунцево — это Москва)."""

import csv
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import patch

# Первым: этот модуль подменяет DATABASE_URL до импорта src.
from tests import test_return_loop  # noqa: F401  # isort: skip

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from scripts.build_city_districts import build
from src.db.models import Base, City, Country
from src.services import cities

MOSCOW, PITER, NEW_YORK = 524901, 498817, 5128581
KUNTSEVO, SETUN, STROGINO, SOKOL_DISTRICT = 539110, 496456, 487150, 491280
SOKOL_TOWN, ODINTSOVO, KRASNOGORSK, KHIMKI = 490996, 516215, 542374, 550280
BROOKLYN, MITTE = 5110302, 6545310

PLACES = [
    (MOSCOW, "RU", "Москва", "Moscow", 55.75204, 37.61781),
    (KUNTSEVO, "RU", "Кунцево", "Kuntsevo", 55.74216, 37.40225),
    (SETUN, "RU", "Сетунь", "Setun'", 55.71667, 37.41667),
    (STROGINO, "RU", "Строгино", "Strogino", 55.81838, 37.41224),
    (SOKOL_DISTRICT, "RU", "Сокол", "Sokol", 55.8, 37.51667),
    (SOKOL_TOWN, "RU", "Сокол", "Sokol", 59.46167, 40.12),
    (ODINTSOVO, "RU", "Одинцово", "Odintsovo", 55.66977, 37.27716),
    (KRASNOGORSK, "RU", "Красногорск", "Krasnogorsk", 55.81904, 37.32984),
    (KHIMKI, "RU", "Химки", "Khimki", 55.89704, 37.42969),
    (PITER, "RU", "Санкт-Петербург", "Saint Petersburg", 59.93863, 30.31413),
    (NEW_YORK, "US", "Нью-Йорк", "New York City", 40.71427, -74.00597),
    (BROOKLYN, "US", "Бруклин", "Brooklyn", 40.6501, -73.94958),
    # Берлина в этой базе нет: район без своего города остаётся как был.
    (MITTE, "DE", "Митте", "Mitte", 52.52003, 13.40489),
]


def reset() -> None:
    cities._index = cities._loose_index = cities._coords = None
    cities._district_names = None
    cities._country_points.clear()


class CitiesTest(unittest.TestCase):
    def setUp(self) -> None:
        reset()
        self.addCleanup(reset)
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine, tables=[Country.__table__, City.__table__])
        self.s = Session(engine)
        self.addCleanup(self.s.close)
        for code in ("RU", "US", "DE"):
            self.s.add(Country(code=code, name_ru=code, name_en=code))
        for city_id, code, name_ru, name_en, lat, lon in PLACES:
            self.s.add(
                City(
                    id=city_id, country_code=code, name_ru=name_ru, name_en=name_en,
                    latitude=lat, longitude=lon, timezone_iana="UTC",
                )
            )
        self.s.flush()

    def near(self, lat: float, lon: float) -> list[int]:
        return [c.id for c in cities.nearest_cities(self.s, lat, lon)]

    def typed(self, text: str) -> list[int]:
        return [c.id for c in cities.search_cities(self.s, text)]

    def suggested(self, text: str) -> list[int]:
        return [c.id for c in cities.suggest_cities(self.s, text)]

    def test_west_of_moscow_is_moscow(self) -> None:
        """Скриншот от 27.12.2026: были Кунцево, Сетунь и Большая Сетунь."""
        found = self.near(55.7275, 37.425)
        self.assertEqual(found[0], MOSCOW)
        self.assertFalse({KUNTSEVO, SETUN, STROGINO} & set(found))

    def test_edge_of_moscow_is_moscow(self) -> None:
        # В Строгино до центра Красногорска ближе, чем до Кремля.
        self.assertEqual(self.near(55.80, 37.40)[0], MOSCOW)

    def test_neighbour_towns_stay_first(self) -> None:
        self.assertEqual(self.near(55.89, 37.44)[:2], [KHIMKI, MOSCOW])
        self.assertEqual(self.near(55.82, 37.33)[:2], [KRASNOGORSK, MOSCOW])
        self.assertEqual(self.near(55.67, 37.28)[:2], [ODINTSOVO, MOSCOW])

    def test_other_cities(self) -> None:
        self.assertEqual(self.near(40.68, -73.95), [NEW_YORK])

    def test_district_without_its_city_stays(self) -> None:
        self.assertEqual(self.near(52.52, 13.40), [MITTE])
        self.assertEqual(self.typed("Митте"), [MITTE])

    def test_typed_district_gives_city(self) -> None:
        for search in (self.typed, self.suggested):
            self.assertEqual(search("Кунцево"), [MOSCOW])
            self.assertEqual(search("Brooklyn"), [NEW_YORK])
        found, _ = cities.find_places(self.s, [["кунцево"]])
        self.assertEqual([c.id for c in found], [MOSCOW])

    def test_town_and_district_with_one_name(self) -> None:
        for search in (self.typed, self.suggested):
            self.assertEqual(search("Сокол"), [SOKOL_TOWN, MOSCOW])

    def test_first_letters_do_not_drag_moscow_in(self) -> None:
        self.assertNotIn(MOSCOW, self.suggested("Стро"))
        self.assertEqual(self.suggested("Мос"), [MOSCOW])

    def test_nicknames_when_typed(self) -> None:
        self.assertEqual(self.typed("Питер"), [PITER])
        self.assertEqual(self.typed("мск"), [MOSCOW])

    def test_biggest_cities_without_districts(self) -> None:
        found = [c.id for c in cities.biggest_cities(self.s, "RU", 20)]
        self.assertFalse({KUNTSEVO, SETUN, STROGINO, SOKOL_DISTRICT} & set(found))

    def test_file_is_clean(self) -> None:
        """Город района сам не район, иначе поиск вернёт район."""
        table = cities.districts()
        self.assertGreater(len(table), 2000)
        self.assertFalse(set(table.values()) & set(table))

    def test_build(self) -> None:
        def row(city_id: int, lat: float, lon: float, kind: str, people: int) -> str:
            cells = [""] * 19
            cells[0], cells[4], cells[5] = str(city_id), str(lat), str(lon)
            cells[7], cells[8], cells[14] = kind, "RU", str(people)
            return "\t".join(cells)

        rows = csv.reader(
            [
                row(1, 55.752, 37.618, "PPLC", 10_381_222),
                row(2, 55.676, 37.893, "PPL", 154_650),  # Люберцы
                row(3, 55.69, 37.86, "PPLX", 150_000),  # Жулебино
                row(4, 60.0, 60.0, "PPLX", 20_000),  # города рядом нет
            ],
            delimiter="\t",
        )
        self.assertEqual(build(list(rows)), {3: 1})


class CityLabelsTest(unittest.TestCase):
    def setUp(self) -> None:
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine, tables=[Country.__table__, City.__table__])
        self.s = Session(engine)
        self.addCleanup(self.s.close)
        self.s.add(Country(code="RU", name_ru="Россия", name_en="Russia"))
        for city_id, name in enumerate(("Берёзовка", "Берёзовка", "Берёзовка", "Руза"), 1):
            self.s.add(
                City(id=city_id, country_code="RU", name_ru=name, name_en=name,
                     latitude=0, longitude=0, timezone_iana="UTC")
            )
        self.s.flush()
        table = {
            1: ("Пермский край", "Березовский р-н"),
            2: ("Омская обл.", "Первый р-н"),
            3: ("Омская обл.", "Второй р-н"),
            4: ("Московская обл.", ""),
        }
        patcher = patch.object(cities, "_regions", table)
        patcher.start()
        self.addCleanup(patcher.stop)

    def labels(self, *ids: int) -> list[str]:
        return cities.city_labels(self.s, [self.s.get(City, i) for i in ids])

    def test_region_only_where_names_repeat(self) -> None:
        self.assertEqual(
            self.labels(1, 2, 4),
            ["Берёзовка, Пермский край, Россия", "Берёзовка, Омская обл., Россия",
             "Руза, Россия"],
        )
        self.assertEqual(self.labels(1), ["Берёзовка, Россия"])

    def test_district_when_region_is_shared(self) -> None:
        self.assertEqual(
            self.labels(1, 2, 3),
            ["Берёзовка, Пермский край, Россия", "Берёзовка, Первый р-н, Россия",
             "Берёзовка, Второй р-н, Россия"],
        )


class SmallCitiesMigrationTest(unittest.TestCase):
    def test_adds_ruza_and_keeps_what_is_there(self) -> None:
        path = Path(__file__).resolve().parents[1] / "migrations/versions"
        spec = spec_from_file_location("small", path / "c7e1a5b90d24_small_cities.py")
        migration = module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine, tables=[Country.__table__, City.__table__])
        ruza = 500303
        with Session(engine) as s:
            s.add(Country(code="RU", name_ru="Россия", name_en="Russia"))
            s.commit()
        for _ in range(2):  # повторный запуск ничего не ломает
            with engine.begin() as c, Operations.context(MigrationContext.configure(c)):
                migration.upgrade()
        with Session(engine) as s:
            self.assertEqual(s.get(City, ruza).name_ru, "Руза")
            self.assertEqual({c.country_code for c in s.query(City)}, {"RU"})


if __name__ == "__main__":
    unittest.main()
