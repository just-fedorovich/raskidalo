"""фамилия, своё имя для друга и показ фото

Revision ID: b2d8f04e6a13
Revises: d8b4e2f6a135
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "b2d8f04e6a13"
down_revision: Union[str, Sequence[str], None] = "d8b4e2f6a135"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("last_name", sa.String(64), nullable=True))
    op.add_column("friend_links", sa.Column("alias", sa.String(64), nullable=True))
    op.add_column(
        "visibility_settings",
        sa.Column("show_photo", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("visibility_settings", "show_photo")
    op.drop_column("friend_links", "alias")
    op.drop_column("users", "last_name")
