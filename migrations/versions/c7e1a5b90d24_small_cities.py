"""города от 5 000 жителей: раньше в справочнике были только от 15 000

Revision ID: c7e1a5b90d24
Revises: a9e3d71c5f40
"""
import csv
from pathlib import Path
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c7e1a5b90d24"
down_revision: Union[str, Sequence[str], None] = "a9e3d71c5f40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CITIES = Path(__file__).resolve().parents[2] / "src" / "data" / "cities_small.csv"
BATCH = 2000


def upgrade() -> None:
    bind = op.get_bind()
    countries = set(bind.scalars(sa.text("SELECT code FROM countries")))
    existing = set(bind.scalars(sa.text("SELECT id FROM cities")))
    insert = sa.text(
        "INSERT INTO cities (id, country_code, name_ru, name_en, name_local,"
        " latitude, longitude, timezone_iana) VALUES (:id, :country, :name_ru,"
        " :name_en, :name_local, :lat, :lon, :tz)"
    )
    with CITIES.open(encoding="utf-8", newline="") as f:
        fresh = [
            {
                "id": int(city_id), "country": country, "name_ru": name_ru,
                "name_en": name_en, "name_local": name_local or None,
                "lat": float(lat), "lon": float(lon), "tz": tz,
            }
            for city_id, country, name_ru, name_en, name_local, lat, lon, tz in csv.reader(f)
            if country in countries and int(city_id) not in existing
        ]
    for start in range(0, len(fresh), BATCH):
        bind.execute(insert, fresh[start : start + BATCH])


def downgrade() -> None:
    # Города не удаляем: их уже могли выбрать люди, а прежнему коду они не мешают.
    pass
