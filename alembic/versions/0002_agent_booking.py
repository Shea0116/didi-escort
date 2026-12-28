"""Add patient booking conversations and versioned confirmation drafts."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0002_agent_booking"
down_revision = "0001_escort"


def upgrade() -> None:
    op.create_table(
        "agent_threads",
        sa.Column("thread_id", sa.Uuid(), primary_key=True),
        sa.Column("patient_id", sa.Uuid(), sa.ForeignKey("patients.patient_id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
        sa.Column("result", JSONB(), nullable=False),
    )
    op.create_table(
        "agent_drafts",
        sa.Column("draft_id", sa.Uuid(), primary_key=True),
        sa.Column("thread_id", sa.Uuid(), sa.ForeignKey("agent_threads.thread_id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("booking_id", sa.Uuid(), sa.ForeignKey("escort_bookings.booking_id", ondelete="SET NULL")),
        sa.UniqueConstraint("thread_id", "version"),
    )
    op.create_table(
        "agent_turns",
        sa.Column("turn_id", sa.Uuid(), primary_key=True),
        sa.Column("thread_id", sa.Uuid(), sa.ForeignKey("agent_threads.thread_id", ondelete="CASCADE"), nullable=False),
        sa.Column("trace_id", sa.String(64), nullable=False),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("tools", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_agent_turns_thread_id", "agent_turns", ["thread_id"])


def downgrade() -> None:
    op.drop_table("agent_turns")
    op.drop_table("agent_drafts")
    op.drop_table("agent_threads")
