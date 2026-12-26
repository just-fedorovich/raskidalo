"""статистика без городов и без удалённых аккаунтов (ADR-21)

Revision ID: f1b6d94a7c02
Revises: e8a3c17f5d24
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from src.config.settings import ANALYTICS_SALT
from src.services.analytics import anon_user_id

revision: str = "f1b6d94a7c02"
down_revision: Union[str, Sequence[str], None] = "e8a3c17f5d24"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

events = sa.table(
    "analytics_events",
    sa.column("id", sa.Integer),
    sa.column("event_type", sa.String),
    sa.column("user_id_anon", sa.String),
    sa.column("payload_json", sa.JSON),
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        # Стёртое затирается в файле, а не остаётся в свободных страницах.
        bind.exec_driver_sql("PRAGMA secure_delete = ON")

    # Вместо города остаётся только признак «сменил город»: он нужен stats.py.
    last_city: dict[str, int] = {}
    rows = bind.execute(sa.select(events).order_by(events.c.id)).all()
    for row in rows:
        payload = row.payload_json
        if not payload or "city_id" not in payload:
            continue
        payload = dict(payload)
        city_id = payload.pop("city_id")
        if row.event_type == "location_updated":
            previous = last_city.get(row.user_id_anon)
            payload["moved"] = previous is not None and previous != city_id
            last_city[row.user_id_anon] = city_id
        bind.execute(
            events.update()
            .where(events.c.id == row.id)
            .values(payload_json=payload or sa.null())
        )

    # Кто удалился раньше: их события /deleteme тогда не стирал.
    if ANALYTICS_SALT:
        deleted = bind.execute(
            sa.text("SELECT telegram_id FROM users WHERE deleted_at_utc IS NOT NULL")
        ).scalars()
        for telegram_id in deleted.all():
            bind.execute(
                events.delete().where(events.c.user_id_anon == anon_user_id(telegram_id))
            )


def downgrade() -> None:
    """Стёртые города не вернуть, схема не менялась."""
