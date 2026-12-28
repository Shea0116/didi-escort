import datetime as dt
import uuid
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class AgentThread(Base):
    __tablename__ = "agent_threads"

    thread_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.patient_id", ondelete="CASCADE"))
    revision: Mapped[int] = mapped_column(default=0)
    state: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class AgentDraft(Base):
    __tablename__ = "agent_drafts"
    __table_args__ = (UniqueConstraint("thread_id", "version"),)

    draft_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    thread_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_threads.thread_id", ondelete="CASCADE")
    )
    version: Mapped[int]
    request_id: Mapped[uuid.UUID] = mapped_column(unique=True, default=uuid.uuid4)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    booking_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("escort_bookings.booking_id", ondelete="SET NULL")
    )


class AgentTurn(Base):
    __tablename__ = "agent_turns"
    __table_args__ = (Index("ix_agent_turns_thread_id", "thread_id"),)

    turn_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    thread_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agent_threads.thread_id", ondelete="CASCADE")
    )
    trace_id: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(16))
    outcome: Mapped[str] = mapped_column(String(32))
    latency_ms: Mapped[int]
    tools: Mapped[list[str]] = mapped_column(JSONB)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
