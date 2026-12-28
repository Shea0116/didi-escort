"""陪诊三端的演示 API，按就诊人、陪诊师和家属分配权限。"""

import uuid
from collections.abc import Awaitable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.agent import Clock
from app.core.auth import Identity, current_device, current_guardian, require_roles
from app.db import get_session
from app.models.escort import EscortStep
from app.models.identity import Role
from app.services import escort_service as service

router = APIRouter(prefix="/api/escort", tags=["escort"])
Patient = Annotated[Identity, Depends(current_device)]
Guardian = Annotated[Identity, Depends(current_guardian)]
Workstation = Annotated[Identity, Depends(require_roles(Role.COMPANION, Role.ADMIN))]
Companion = Annotated[Identity, Depends(require_roles(Role.COMPANION))]
Session = Annotated[AsyncSession, Depends(get_session)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class BookVisit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: uuid.UUID
    companion_id: uuid.UUID
    hospital: ShortText
    department: ShortText
    scheduled_at: AwareDatetime
    steps: Annotated[list[EscortStep], Field(min_length=1, max_length=len(EscortStep))]
    share_with_family: bool = False


class CompanionAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["accept", "decline", "start", "step", "finish"]
    step: EscortStep | None = None
    met: bool = False

    @model_validator(mode="after")
    def check_step(self) -> "CompanionAction":
        if (self.action == "step") != (self.step is not None):
            raise ValueError("只有记录环节时需要提供环节字段。")
        return self


def _patient_id(identity: Identity) -> uuid.UUID:
    if identity.patient_id is None:
        raise HTTPException(status_code=403, detail="当前演示账号未绑定就诊人。")
    return identity.patient_id


async def _result[T](request: Awaitable[T]) -> T:
    try:
        return await request
    except service.EscortError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@router.get("/companions")
async def companions(patient: Patient, session: Session) -> list[service.CompanionView]:
    _patient_id(patient)
    return await service.list_companions(session)


@router.get("/patient/bookings")
async def patient_bookings(patient: Patient, session: Session) -> list[service.BookingView]:
    return await service.list_patient(session, _patient_id(patient))


@router.post("/patient/bookings", status_code=201)
async def book_visit(body: BookVisit, patient: Patient, session: Session) -> service.BookingView:
    request = service.BookingRequest(
        companion_id=body.companion_id,
        request_id=body.request_id,
        hospital=body.hospital,
        department=body.department,
        scheduled_at=body.scheduled_at,
        steps=body.steps,
        share_with_family=body.share_with_family,
    )
    return await _result(service.create_booking(session, _patient_id(patient), request))


@router.post("/patient/bookings/{booking_id}/cancel")
async def cancel_booking(
    booking_id: uuid.UUID, patient: Patient, session: Session
) -> service.BookingView:
    return await _result(
        service.update_booking(
            session, booking_id=booking_id, actor_id=_patient_id(patient), action="cancel"
        )
    )


@router.get("/staff/bookings")
async def staff_bookings(staff: Workstation, session: Session) -> list[service.BookingView]:
    companion_id = None if staff.role == Role.ADMIN else staff.principal_id
    return await service.list_staff(session, companion_id)


@router.post("/staff/bookings/{booking_id}/actions")
async def staff_update(
    booking_id: uuid.UUID, body: CompanionAction, staff: Companion, session: Session, clock: Clock
) -> service.BookingView:
    return await _result(
        service.update_booking(
            session,
            booking_id=booking_id,
            actor_id=staff.principal_id,
            action=body.action,
            step=body.step, met=body.met, now=clock(),
        )
    )


@router.get("/family/bookings")
async def family_bookings(guardian: Guardian, session: Session, response: Response) -> list[service.BookingView]:
    response.headers["Cache-Control"] = "no-store"
    return await service.list_family(session, guardian.principal_id)
