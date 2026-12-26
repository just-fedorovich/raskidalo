"""invite links: users.invite_token, friendships.source

Revision ID: 8a0c5e1d2f47
Revises: 38415c5003e6
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "8a0c5e1d2f47"
down_revision: Union[str, Sequence[str], None] = "38415c5003e6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("invite_token", sa.String(32), nullable=True))
    op.create_index("ix_users_invite_token", "users", ["invite_token"], unique=True)
    op.add_column("friendships", sa.Column("source", sa.String(16), nullable=True))


def downgrade() -> None:
    op.drop_column("friendships", "source")
    op.drop_index("ix_users_invite_token", table_name="users")
    op.drop_column("users", "invite_token")
