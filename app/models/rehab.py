"""出院康复协调计划、条目及 LangGraph 状态检查点模型。"""

import datetime as dt
import uuid
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class RehabPlanStatus(StrEnum):
    DRAFT = "draft"
    MANUAL_REVIEW = "manual_review"
    CONFIRMED = "confirmed"
    ABANDONED = "abandoned"


class RehabItemCategory(StrEnum):
    FOLLOWUP = "followup"
    MEDICATION = "medication"
    FAMILY = "family"


class RehabPlan(Base):
    __tablename__ = "rehab_plans"
    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'manual_review', 'confirmed', 'abandoned')",
            name="status",
        ),
        Index("ix_rehab_plans_patient_id_created_at", "patient_id", "created_at"),
    )

    plan_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    patient_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("patients.patient_id", ondelete="CASCADE")
    )
    version: Mapped[int] = mapped_column(Integer, default=1)
    request_id: Mapped[uuid.UUID] = mapped_column(unique=True, default=uuid.uuid4)
    status: Mapped[str] = mapped_column(String(24), default=RehabPlanStatus.DRAFT)
    summary_text: Mapped[str] = mapped_column(Text)
    hospital: Mapped[str] = mapped_column(Text, default="")
    department: Mapped[str] = mapped_column(Text, default="")
    start_date: Mapped[dt.date] = mapped_column(Date)
    share_with_family: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    draft: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    agent_trace: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    confirmation: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    booking_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("escort_bookings.booking_id", ondelete="SET NULL")
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RehabPlanItem(Base):
    __tablename__ = "rehab_plan_items"
    __table_args__ = (
        CheckConstraint(
            "category IN ('followup', 'medication', 'family')",
            name="category",
        ),
        Index("ix_rehab_plan_items_plan_id_version", "plan_id", "version"),
    )

    item_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rehab_plans.plan_id", ondelete="CASCADE")
    )
    version: Mapped[int] = mapped_column(Integer, default=1)
    category: Mapped[str] = mapped_column(String(24))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(Text)
    day: Mapped[dt.date | None] = mapped_column(Date)
    time_slot: Mapped[str] = mapped_column(String(64), default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    source_quote: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="draft")


class RehabCheckpoint(Base):
    __tablename__ = "rehab_checkpoints"

    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rehab_plans.plan_id", ondelete="CASCADE"), primary_key=True
    )
    checkpoint_ns: Mapped[str] = mapped_column(Text, primary_key=True, default="")
    checkpoint_id: Mapped[str] = mapped_column(Text, primary_key=True)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(Text)
    checkpoint_type: Mapped[str] = mapped_column(Text)
    checkpoint_blob: Mapped[bytes] = mapped_column(LargeBinary)
    metadata_type: Mapped[str] = mapped_column(Text)
    metadata_blob: Mapped[bytes] = mapped_column(LargeBinary)


class RehabCheckpointWrite(Base):
    __tablename__ = "rehab_checkpoint_writes"

    plan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rehab_plans.plan_id", ondelete="CASCADE"), primary_key=True
    )
    checkpoint_ns: Mapped[str] = mapped_column(Text, primary_key=True, default="")
    checkpoint_id: Mapped[str] = mapped_column(Text, primary_key=True)
    task_id: Mapped[str] = mapped_column(Text, primary_key=True)
    idx: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel: Mapped[str] = mapped_column(Text)
    value_type: Mapped[str] = mapped_column(Text)
    value_blob: Mapped[bytes] = mapped_column(LargeBinary)
    task_path: Mapped[str] = mapped_column(Text, default="")
