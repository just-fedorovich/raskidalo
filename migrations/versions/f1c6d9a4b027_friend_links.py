"""friend_links: у каждой стороны дружбы своя строка (ADR-23)

Revision ID: f1c6d9a4b027
Revises: f1b6d94a7c02
"""
import secrets
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f1c6d9a4b027"
down_revision: Union[str, Sequence[str], None] = "f1b6d94a7c02"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _friendships() -> sa.Table:
    return op.create_table(
        "friendships",
        sa.Column(
            "user_a_id", sa.BigInteger(), sa.ForeignKey("users.telegram_id"), primary_key=True
        ),
        sa.Column(
            "user_b_id", sa.BigInteger(), sa.ForeignKey("users.telegram_id"), primary_key=True
        ),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at_utc", sa.DateTime(), nullable=False),
        sa.Column("source", sa.String(16)),
        sa.Column("mutual_at_utc", sa.DateTime()),
    )


def _friend_links() -> sa.Table:
    return op.create_table(
        "friend_links",
        sa.Column("link_id", sa.String(32), primary_key=True),
        sa.Column(
            "owner_id", sa.BigInteger(), sa.ForeignKey("users.telegram_id"), primary_key=True
        ),
        sa.Column("direction", sa.String(3), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("source", sa.String(16)),
        sa.Column("created_at_utc", sa.DateTime(), nullable=False),
        sa.Column("mutual_at_utc", sa.DateTime()),
    )


def _all_rows(table: str) -> Sequence[sa.RowMapping]:
    reflected = sa.Table(table, sa.MetaData(), autoload_with=op.get_bind())
    return op.get_bind().execute(sa.select(reflected)).mappings().all()


def _shared(row: sa.RowMapping) -> dict:
    return {
        key: row[key] for key in ("status", "source", "created_at_utc", "mutual_at_utc")
    }


def upgrade() -> None:
    links = _friend_links()
    op.create_index("ix_friend_links_owner_id", "friend_links", ["owner_id"])
    rows = []
    for old in _all_rows("friendships"):
        link_id = secrets.token_hex(16)
        for owner, direction in (("user_a_id", "out"), ("user_b_id", "in")):
            rows.append(
                {
                    "link_id": link_id,
                    "owner_id": old[owner],
                    "direction": direction,
                    **_shared(old),
                }
            )
    if rows:
        op.bulk_insert(links, rows)
    op.drop_table("friendships")
    # Для разделения базы, пока обе таблицы пустые.
    op.create_table(
        "country_stays",
        sa.Column(
            "user_id", sa.BigInteger(), sa.ForeignKey("users.telegram_id"), primary_key=True
        ),
        sa.Column("started_on", sa.Date(), primary_key=True),
        sa.Column("ended_on", sa.Date()),
        sa.Column("country_code", sa.String(2), nullable=False),
    )
    op.create_table(
        "region_people",
        sa.Column("person_hash", sa.String(64), primary_key=True),
        sa.Column("region", sa.String(8), nullable=False),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM region_people")):
        raise RuntimeError("База разделена: сначала соедини её, SPLIT_REGIONS=undo")
    op.drop_table("region_people")
    op.drop_table("country_stays")
    friendships = _friendships()
    links = _all_rows("friend_links")
    received = {row["link_id"]: row["owner_id"] for row in links if row["direction"] == "in"}
    rows = [
        {
            "user_a_id": row["owner_id"],
            "user_b_id": received[row["link_id"]],
            **_shared(row),
        }
        for row in links
        if row["direction"] == "out"
    ]
    if rows:
        op.bulk_insert(friendships, rows)
    op.drop_index("ix_friend_links_owner_id", table_name="friend_links")
    op.drop_table("friend_links")
