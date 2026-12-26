"""русские названия стран, которые загрузились по-английски (UX-2)

Revision ID: e8a3c17f5d24
Revises: d5f2b8c61e90
"""
from pathlib import Path
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "e8a3c17f5d24"
down_revision: Union[str, Sequence[str], None] = "d5f2b8c61e90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NAMES = Path(__file__).resolve().parents[2] / "src" / "data" / "countries_ru.csv"


def upgrade() -> None:
    # Уже переведённые названия не трогаем.
    query = sa.text(
        "UPDATE countries SET name_ru = :name WHERE code = :code AND name_ru = name_en"
    )
    for row in NAMES.read_text(encoding="utf-8").splitlines():
        code, name = row.split(",", 1)
        op.get_bind().execute(query, {"code": code, "name": name})


def downgrade() -> None:
    query = sa.text("UPDATE countries SET name_ru = name_en WHERE code = :code")
    for row in NAMES.read_text(encoding="utf-8").splitlines():
        op.get_bind().execute(query, {"code": row.split(",", 1)[0]})
