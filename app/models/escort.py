"""陪诊教学域的可预约档案和订单。"""

import datetime
import uuid
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class BookingStatus(StrEnum):
    REQUESTED = "requested"
    ACCEPTED = "accepted"
    IN_SERVICE = "in_service"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    DECLINED = "declined"


class EscortStep(StrEnum):
    REGISTRATION = "registration"
    PAYMENT = "payment"
    EXAMINATION = "examination"
    MEDICINE_PICKUP = "medicine_pickup"
    COMMUNICATION = "communication"
    COMPANIONSHIP = "companionship"


ACTIVE_SLOT = "status IN ('requested', 'accepted', 'in_service')"
ACTIVE_SLOT_INDEX = "uq_escort_bookings_companion_slot"


class EscortProfile(Base):
    __tablename__ = "escort_profiles"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("accounts.account_id", ondelete="CASCADE"), primary_key=True
    )
    service_focus: Mapped[str] = mapped_column(Text)
    is_available: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))


class EscortBooking(Base):
    __tablename__ = "escort_bookings"
    __table_args__ = (
        CheckConstraint(
            "status IN ('requested', 'accepted', 'in_service', 'completed', 'interrupted', 'cancelled', 'declined')",
            name="status",
        ),
        UniqueConstraint("patient_id", "request_id"),
        Index(
            ACTIVE_SLOT_INDEX,
            "companion_id",
            "scheduled_at",
            unique=True,
            postgresql_where=text(ACTIVE_SLOT),
        ),
        Index("ix_escort_bookings_patient_id_scheduled_at", "patient_id", "scheduled_at"),
        Index("ix_escort_bookings_companion_id_scheduled_at", "companion_id", "scheduled_at"),
    )

    booking_id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()")
    )
    patient_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("patients.patient_id", ondelete="CASCADE")
    )
    companion_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("accounts.account_id"))
    request_id: Mapped[uuid.UUID]
    hospital: Mapped[str] = mapped_column(Text)
    department: Mapped[str] = mapped_column(Text)
    scheduled_at: Mapped[datetime.datetime] = mapped_column(DateTime(timezone=True))
    share_with_family: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'requested'"))
    steps: Mapped[list[str]] = mapped_column(JSONB)
    events: Mapped[list[dict[str, str]]] = mapped_column(JSONB)
    record_proposal: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    interruption: Mapped[dict[str, str] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
