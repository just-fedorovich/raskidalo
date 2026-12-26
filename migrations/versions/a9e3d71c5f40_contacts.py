"""друзья из Telegram и переклички в чатах (Этап 14, ADR-25)

Revision ID: a9e3d71c5f40
Revises: f1c6d9a4b027
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "a9e3d71c5f40"
down_revision: Union[str, Sequence[str], None] = "f1c6d9a4b027"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "visibility_settings",
        sa.Column("findable", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "roll_marks",
        sa.Column("chat_key", sa.String(22), primary_key=True),
        sa.Column(
            "user_id", sa.BigInteger(), sa.ForeignKey("users.telegram_id"), primary_key=True
        ),
        sa.Column("created_at_utc", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_roll_marks_user_id", "roll_marks", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_roll_marks_user_id", table_name="roll_marks")
    op.drop_table("roll_marks")
    # Прежний код не знает этого статуса и принял бы запрет за заявку.
    op.execute("DELETE FROM friend_links WHERE status = 'blocked'")
    op.drop_column("visibility_settings", "findable")
