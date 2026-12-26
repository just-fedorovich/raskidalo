"""return loop: city announcements, city checks, notification switches

Revision ID: c4e7a1b92d30
Revises: 8a0c5e1d2f47
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c4e7a1b92d30"
down_revision: Union[str, Sequence[str], None] = "8a0c5e1d2f47"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("locations", sa.Column("announce_at_utc", sa.DateTime(), nullable=True))
    op.add_column("locations", sa.Column("announced_city_id", sa.Integer(), nullable=True))
    op.add_column("locations", sa.Column("last_check_at_utc", sa.DateTime(), nullable=True))
    # Города, указанные до Этапа 10, считаем уже известными друзьям.
    # И не спрашиваем всех разом в день выкладки: первый вопрос — через 25 дней.
    op.execute(
        "UPDATE locations SET announced_city_id = city_id, last_check_at_utc = CURRENT_TIMESTAMP"
    )
    op.add_column("friendships", sa.Column("mutual_at_utc", sa.DateTime(), nullable=True))
    op.add_column(
        "visibility_settings",
        sa.Column("notify_nearby", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column(
        "visibility_settings",
        sa.Column("ask_city", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("visibility_settings", "ask_city")
    op.drop_column("visibility_settings", "notify_nearby")
    op.drop_column("friendships", "mutual_at_utc")
    op.drop_column("locations", "last_check_at_utc")
    op.drop_column("locations", "announced_city_id")
    op.drop_column("locations", "announce_at_utc")
