"""trips: поездки с датами

Revision ID: d5f2b8c61e90
Revises: c4e7a1b92d30
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d5f2b8c61e90"
down_revision: Union[str, Sequence[str], None] = "c4e7a1b92d30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "trips",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("users.telegram_id"),
            nullable=False,
        ),
        sa.Column("city_id", sa.Integer(), sa.ForeignKey("cities.id"), nullable=False),
        sa.Column("home_city_id", sa.Integer(), sa.ForeignKey("cities.id")),
        sa.Column("date_from", sa.Date(), nullable=False),
        sa.Column("date_to", sa.Date(), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(), nullable=False),
        sa.Column("announced_at_utc", sa.DateTime()),
        sa.Column("match_at_utc", sa.DateTime()),
        sa.Column("last_prompt", sa.String(16)),
    )
    op.create_index("ix_trips_user_id", "trips", ["user_id"])
    op.create_index("ix_trips_city_id", "trips", ["city_id"])


def downgrade() -> None:
    op.drop_index("ix_trips_city_id", table_name="trips")
    op.drop_index("ix_trips_user_id", table_name="trips")
    op.drop_table("trips")
