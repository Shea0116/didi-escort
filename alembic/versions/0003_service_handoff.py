"""Store the last confirmable proposal and the verified interruption separately."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0003_service_handoff"
down_revision = "0002_agent_booking"

TABLE = "escort_bookings"
BASE = "'requested', 'accepted', 'in_service', 'completed', 'cancelled', 'declined'"


def _statuses(values: str) -> None:
    name = op.f("ck_escort_bookings_status")
    op.drop_constraint(name, TABLE, type_="check")
    op.create_check_constraint(name, TABLE, f"status IN ({values})")


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("record_proposal", JSONB()))
    op.add_column(TABLE, sa.Column("interruption", JSONB()))
    _statuses(BASE + ", 'interrupted'")


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM escort_bookings WHERE interruption IS NOT NULL)")):
        raise RuntimeError("请先归档和迁移已有中断记录，避免丢失处理结果。")
    _statuses(BASE)
    op.drop_column(TABLE, "interruption")
    op.drop_column(TABLE, "record_proposal")
