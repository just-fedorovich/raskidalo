"""невидимка на время

Revision ID: c7f3a92e5b18
Revises: a9e3d71c5f40
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c7f3a92e5b18"
down_revision: Union[str, Sequence[str], None] = "a9e3d71c5f40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "visibility_settings", sa.Column("invisible_until_utc", sa.DateTime(), nullable=True)
    )
    op.add_column(
        "visibility_settings",
        sa.Column("invisible_warned", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    """Невидимки со сроком останутся включёнными: бессрочно, пока не выключат."""
    op.drop_column("visibility_settings", "invisible_warned")
    op.drop_column("visibility_settings", "invisible_until_utc")
