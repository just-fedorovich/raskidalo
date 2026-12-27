"""выключатель сообщений о новинках (Этап 19, ADR-50)

Revision ID: d8b4e2f6a135
Revises: a9e3d71c5f40
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d8b4e2f6a135"
down_revision: Union[str, Sequence[str], None] = "a9e3d71c5f40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "visibility_settings",
        sa.Column("send_news", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("visibility_settings", "send_news")
