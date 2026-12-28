import uuid
from typing import Literal

from fastapi import APIRouter, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.api.agent import Clock
from app.api.escort import Companion, Guardian, Patient, Session, _patient_id, _result
from app.models.escort import EscortStep
from app.services import guide_service
from app.services import visit_assistant as service
from app.services.escort_service import SHANGHAI, BookingView

router = APIRouter(prefix="/api/escort", tags=["陪诊协作"])


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=400)


class Selected(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: uuid.UUID
    steps: list[EscortStep] = Field(min_length=1, max_length=len(EscortStep))


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["close", "rebook"]
    scheduled_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_slot(self) -> "Decision":
        if (self.action == "rebook") != (self.scheduled_at is not None):
            raise ValueError("仅重约时需要提供新的预约时间。")
        return self


class Question(Message):
    booking_id: uuid.UUID | None = None


@router.post("/staff/bookings/{booking_id}/preview")
async def preview(
    booking_id: uuid.UUID,
    body: Message,
    staff: Companion,
    session: Session,
    clock: Clock,
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return await _result(
        service.preview(session, staff.principal_id, booking_id, body.message, clock())
    )


@router.post("/staff/bookings/{booking_id}/confirm")
async def confirm(
    booking_id: uuid.UUID, body: Selected, staff: Companion, session: Session, clock: Clock
) -> BookingView:
    return await _result(
        service.confirm(
            session, staff.principal_id, booking_id, body.proposal_id, body.steps, clock()
        )
    )


@router.post("/patient/bookings/{booking_id}/resolve")
async def resolve(
    booking_id: uuid.UUID, body: Decision, patient: Patient, session: Session, clock: Clock
) -> dict:
    return await _result(
        service.resolve(session, _patient_id(patient), booking_id, body.scheduled_at, clock())
    )


@router.post("/family/ask")
async def ask(body: Question, guardian: Guardian, session: Session, response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return await service.family_answer(
        session, guardian.principal_id, body.message, body.booking_id
    )


class GuideRequest(Message):
    campus: Literal["东院区", "西院区"] | None = None


@router.post("/patient/guide")
async def guide(body: GuideRequest, patient: Patient, clock: Clock, response: Response) -> dict:
    _patient_id(patient)
    response.headers["Cache-Control"] = "no-store"
    return guide_service.answer(body.message, body.campus, clock().astimezone(SHANGHAI).date())
