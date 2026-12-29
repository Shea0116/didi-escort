"""出院康复协调多 Agent 模块 API，仅处理身份校验、请求参数验证与响应。"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.api.agent import Clock, Patient, Sessions
from app.api.escort import Guardian, Session
from app.core.config import get_settings
from app.models.escort import EscortStep
from app.services import escort_service, rehab_service
from app.services.booking_intent import ModelUnavailable

router = APIRouter(prefix="/api/rehab", tags=["康复协调"])

WeekdayKey = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
PeriodKey = Literal["am", "pm"]
SlotHour = Literal[8, 9, 10, 11, 13, 14, 15, 16, 17]


class CreatePlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    summary_text: str = Field(min_length=6, max_length=2000)


class ModifyPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version: int = Field(ge=1)
    target: Literal["schedule", "medication", "family"]
    day: dt.date | None = None
    hour: SlotHour | None = None
    companion_name: str | None = Field(default=None, min_length=1, max_length=80)
    steps: list[EscortStep] | None = Field(default=None, min_length=1, max_length=6)
    medicine_name: str | None = Field(default=None, min_length=1, max_length=80)
    time_preference: str | None = Field(default=None, min_length=1, max_length=120)
    weekday: WeekdayKey | None = None
    period: PeriodKey | None = None
    task_note: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def validate_target_fields(self) -> ModifyPlanInput:
        if self.target == "schedule" and not any(
            v is not None for v in (self.day, self.hour, self.companion_name, self.steps)
        ):
            raise ValueError("修改复诊安排时请提供日期、时段、陪诊师或服务环节。")
        if self.target == "medication" and (
            not self.medicine_name or not self.time_preference
        ):
            raise ValueError("修改服药提醒时请指定药品名称和提醒时段备注。")
        if self.target == "family" and not any(
            v is not None for v in (self.weekday, self.period, self.task_note)
        ):
            raise ValueError("修改家属分工时请提供星期、上下午或分工说明。")
        return self


class ConfirmPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    share_with_family: bool = False


class AbandonPlanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)


class AvailabilityInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    guardian_id: uuid.UUID | None = None
    availability: dict[WeekdayKey, list[PeriodKey]] | None = None


def _rehab_http_error(exc: escort_service.EscortError) -> HTTPException:
    code = (
        exc.rehab_code
        if isinstance(exc, rehab_service.RehabError)
        else (exc.code.value if exc.code else "REHAB_REJECTED")
    )
    return HTTPException(
        exc.status_code,
        {"code": code, "message": str(exc)},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/patient/guardians")
async def read_patient_guardians(
    patient: Patient,
    sessions: Sessions,
    response: Response,
) -> list[dict]:
    response.headers["Cache-Control"] = "no-store"
    async with sessions.begin() as session:
        return await rehab_service.list_patient_guardians(session, patient)


@router.put("/patient/guardians/availability")
async def update_guardian_availability(
    body: AvailabilityInput,
    patient: Patient,
    sessions: Sessions,
    response: Response,
) -> list[dict]:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with sessions.begin() as session:
            raw_avail: dict[str, list[str]] | None = (
                {k: list(v) for k, v in body.availability.items()}
                if body.availability is not None
                else None
            )
            return await rehab_service.set_patient_guardian_availability(
                session, patient, raw_avail, body.guardian_id
            )
    except escort_service.EscortError as exc:
        raise _rehab_http_error(exc) from exc


@router.post("/patient/plans", status_code=201)
async def create_plan(
    body: CreatePlanInput,
    patient: Patient,
    sessions: Sessions,
    clock: Clock,
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await rehab_service.create_plan(
            sessions, get_settings(), patient, body.summary_text, clock()
        )
    except escort_service.EscortError as exc:
        raise _rehab_http_error(exc) from exc
    except ModelUnavailable as exc:
        raise HTTPException(
            503,
            {"code": "MODEL_UNAVAILABLE", "message": str(exc)},
            headers={"Cache-Control": "no-store"},
        ) from exc


@router.get("/patient/plans")
async def list_plans(
    patient: Patient,
    sessions: Sessions,
    response: Response,
) -> list[dict]:
    response.headers["Cache-Control"] = "no-store"
    async with sessions.begin() as session:
        return await rehab_service.list_patient_plans(session, patient)


@router.get("/patient/plans/{plan_id}")
async def read_plan(
    plan_id: uuid.UUID,
    patient: Patient,
    sessions: Sessions,
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with sessions.begin() as session:
            return await rehab_service.get_patient_plan(session, patient, plan_id)
    except escort_service.EscortError as exc:
        raise _rehab_http_error(exc) from exc


@router.post("/patient/plans/{plan_id}/modify")
async def modify_plan(
    plan_id: uuid.UUID,
    body: ModifyPlanInput,
    patient: Patient,
    sessions: Sessions,
    clock: Clock,
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    edit_payload = body.model_dump(mode="json", exclude={"version"}, exclude_none=True)
    try:
        return await rehab_service.modify_plan(
            sessions,
            get_settings(),
            patient,
            plan_id,
            body.version,
            edit_payload,
            clock(),
        )
    except escort_service.EscortError as exc:
        raise _rehab_http_error(exc) from exc
    except ModelUnavailable as exc:
        raise HTTPException(
            503,
            {"code": "MODEL_UNAVAILABLE", "message": str(exc)},
            headers={"Cache-Control": "no-store"},
        ) from exc


@router.post("/patient/plans/{plan_id}/confirm")
async def confirm_plan(
    plan_id: uuid.UUID,
    body: ConfirmPlanInput,
    patient: Patient,
    sessions: Sessions,
    clock: Clock,
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await rehab_service.confirm_plan(
            sessions,
            get_settings(),
            patient,
            plan_id,
            body.version,
            body.share_with_family,
            clock(),
        )
    except escort_service.EscortError as exc:
        raise _rehab_http_error(exc) from exc


@router.post("/patient/plans/{plan_id}/abandon")
async def abandon_plan(
    plan_id: uuid.UUID,
    body: AbandonPlanInput,
    patient: Patient,
    sessions: Sessions,
    clock: Clock,
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await rehab_service.abandon_plan(
            sessions,
            get_settings(),
            patient,
            plan_id,
            body.version,
            clock(),
        )
    except escort_service.EscortError as exc:
        raise _rehab_http_error(exc) from exc


@router.get("/family/plans")
async def family_plans(
    guardian: Guardian,
    session: Session,
    response: Response,
) -> list[dict]:
    response.headers["Cache-Control"] = "no-store"
    return await rehab_service.list_family_plans(session, guardian.principal_id)


@router.get("/family/plans/{plan_id}")
async def family_plan_detail(
    plan_id: uuid.UUID,
    guardian: Guardian,
    session: Session,
    response: Response,
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        return await rehab_service.get_family_plan(
            session, guardian.principal_id, plan_id
        )
    except escort_service.EscortError as exc:
        raise _rehab_http_error(exc) from exc
