"""Add discharge rehabilitation plans, items, LangGraph checkpoints, and guardian availability."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision = "0004_rehab_plan"
down_revision = "0003_service_handoff"


def upgrade() -> None:
    op.add_column("patient_guardians", sa.Column("availability", JSONB()))
    op.create_table(
        "rehab_plans",
        sa.Column("plan_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "patient_id",
            sa.Uuid(),
            sa.ForeignKey("patients.patient_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("summary_text", sa.Text(), nullable=False),
        sa.Column("hospital", sa.Text(), nullable=False),
        sa.Column("department", sa.Text(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column(
            "share_with_family",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("draft", JSONB(), nullable=False),
        sa.Column("agent_trace", JSONB(), nullable=False),
        sa.Column("confirmation", JSONB()),
        sa.Column(
            "booking_id",
            sa.Uuid(),
            sa.ForeignKey("escort_bookings.booking_id", ondelete="SET NULL"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'manual_review', 'confirmed', 'abandoned')",
            name="status",
        ),
    )
    op.create_index(
        "ix_rehab_plans_patient_id_created_at",
        "rehab_plans",
        ["patient_id", "created_at"],
    )
    op.create_table(
        "rehab_plan_items",
        sa.Column("item_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "plan_id",
            sa.Uuid(),
            sa.ForeignKey("rehab_plans.plan_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("category", sa.String(24), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("day", sa.Date()),
        sa.Column("time_slot", sa.String(64), nullable=False),
        sa.Column("details", JSONB(), nullable=False),
        sa.Column("source_quote", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.CheckConstraint(
            "category IN ('followup', 'medication', 'family')",
            name="category",
        ),
    )
    op.create_index(
        "ix_rehab_plan_items_plan_id_version",
        "rehab_plan_items",
        ["plan_id", "version"],
    )
    op.create_table(
        "rehab_checkpoints",
        sa.Column(
            "plan_id",
            sa.Uuid(),
            sa.ForeignKey("rehab_plans.plan_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("checkpoint_ns", sa.Text(), primary_key=True),
        sa.Column("checkpoint_id", sa.Text(), primary_key=True),
        sa.Column("parent_checkpoint_id", sa.Text()),
        sa.Column("checkpoint_type", sa.Text(), nullable=False),
        sa.Column("checkpoint_blob", sa.LargeBinary(), nullable=False),
        sa.Column("metadata_type", sa.Text(), nullable=False),
        sa.Column("metadata_blob", sa.LargeBinary(), nullable=False),
    )
    op.create_table(
        "rehab_checkpoint_writes",
        sa.Column(
            "plan_id",
            sa.Uuid(),
            sa.ForeignKey("rehab_plans.plan_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("checkpoint_ns", sa.Text(), primary_key=True),
        sa.Column("checkpoint_id", sa.Text(), primary_key=True),
        sa.Column("task_id", sa.Text(), primary_key=True),
        sa.Column("idx", sa.Integer(), primary_key=True),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("value_type", sa.Text(), nullable=False),
        sa.Column("value_blob", sa.LargeBinary(), nullable=False),
        sa.Column("task_path", sa.Text(), nullable=False),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM rehab_plans)")):
        raise RuntimeError("请先归档已有康复计划数据，避免丢失确认与追踪记录。")
    op.drop_table("rehab_checkpoint_writes")
    op.drop_table("rehab_checkpoints")
    op.drop_index("ix_rehab_plan_items_plan_id_version", table_name="rehab_plan_items")
    op.drop_table("rehab_plan_items")
    op.drop_index("ix_rehab_plans_patient_id_created_at", table_name="rehab_plans")
    op.drop_table("rehab_plans")
    op.drop_column("patient_guardians", "availability")
