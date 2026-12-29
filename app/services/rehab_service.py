"""出院康复协调计划编排调度、版本化确认、确定性落单与家属只读授权服务。"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from langgraph.types import Command
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.models.escort import EscortStep
from app.models.identity import Account, Patient, PatientGuardian, Role
from app.models.rehab import RehabPlan, RehabPlanItem, RehabPlanStatus
from app.services import escort_service as escort
from app.services.booking_intent import ModelUnavailable
from app.services.rehab_agents import (
    WEEKDAY_KEYS,
    build_rehab_graph,
    detect_medical_overreach,
)
from app.services.rehab_checkpointer import PostgresCheckpointSaver

FAMILY_NO_ACCESS = "暂无可查看的已共享康复计划。"


class RehabError(escort.EscortError):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(status_code, message)
        self.rehab_code = code


def _serialize_item(row: RehabPlanItem) -> dict[str, Any]:
    return {
        "item_id": str(row.item_id),
        "category": row.category,
        "sort_order": row.sort_order,
        "title": row.title,
        "day": row.day.isoformat() if row.day else None,
        "time_slot": row.time_slot,
        "details": row.details,
        "source_quote": row.source_quote,
        "status": row.status,
    }


async def _load_items(
    session: AsyncSession, plan_id: uuid.UUID, version: int
) -> list[RehabPlanItem]:
    rows = await session.scalars(
        select(RehabPlanItem)
        .where(RehabPlanItem.plan_id == plan_id, RehabPlanItem.version == version)
        .order_by(RehabPlanItem.sort_order, RehabPlanItem.item_id)
    )
    return list(rows.all())


async def _patient_plan_view(session: AsyncSession, plan: RehabPlan) -> dict[str, Any]:
    items = await _load_items(session, plan.plan_id, plan.version)
    booking = None
    if plan.booking_id is not None:
        booking = await escort.patient_booking(session, plan.patient_id, plan.booking_id)
    return {
        "plan_id": str(plan.plan_id),
        "version": plan.version,
        "status": plan.status,
        "summary_text": plan.summary_text,
        "hospital": plan.hospital,
        "department": plan.department,
        "start_date": plan.start_date.isoformat(),
        "end_date": (plan.start_date + dt.timedelta(days=6)).isoformat(),
        "share_with_family": plan.share_with_family,
        "draft": plan.draft,
        "items": [_serialize_item(item) for item in items],
        "agent_trace": plan.agent_trace,
        "confirmation": plan.confirmation,
        "booking": booking,
        "created_at": plan.created_at.isoformat() if plan.created_at else None,
        "updated_at": plan.updated_at.isoformat() if plan.updated_at else None,
    }


async def _family_plan_view(
    session: AsyncSession, plan: RehabPlan, patient_name: str
) -> dict[str, Any]:
    items = await _load_items(session, plan.plan_id, plan.version)
    return {
        "plan_id": str(plan.plan_id),
        "patient_name": patient_name,
        "version": plan.version,
        "status": plan.status,
        "hospital": plan.hospital,
        "department": plan.department,
        "start_date": plan.start_date.isoformat(),
        "end_date": (plan.start_date + dt.timedelta(days=6)).isoformat(),
        "overview": plan.draft.get("overview", ""),
        "teaching_notice": plan.draft.get("teaching_notice", ""),
        "items": [_serialize_item(item) for item in items],
        "confirmation": plan.confirmation,
    }


async def _owned_plan(
    session: AsyncSession,
    patient_id: uuid.UUID,
    plan_id: uuid.UUID,
    *,
    lock: bool = False,
) -> RehabPlan:
    query = select(RehabPlan).where(
        RehabPlan.plan_id == plan_id,
        RehabPlan.patient_id == patient_id,
    )
    if lock:
        query = query.with_for_update()
    plan = await session.scalar(query)
    if plan is None:
        raise RehabError(404, "PLAN_NOT_FOUND", "找不到该康复协调计划。")
    return plan


def _replace_items(
    session: AsyncSession,
    plan_id: uuid.UUID,
    version: int,
    raw_items: list[dict[str, Any]],
) -> None:
    for idx, raw in enumerate(raw_items):
        day_str = raw.get("day")
        session.add(
            RehabPlanItem(
                plan_id=plan_id,
                version=version,
                category=raw["category"],
                sort_order=idx,
                title=raw["title"],
                day=dt.date.fromisoformat(day_str) if day_str else None,
                time_slot=raw.get("time_slot", ""),
                details=raw.get("details", {}),
                source_quote=raw.get("source_quote", ""),
                status=raw.get("status", "draft"),
            )
        )


async def create_plan(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    patient_id: uuid.UUID,
    summary_text: str,
    now: dt.datetime,
) -> dict[str, Any]:
    today = now.astimezone(escort.SHANGHAI).date()
    plan_id = uuid.uuid4()

    async with sessions.begin() as session:
        patient = await session.scalar(
            select(Patient).where(
                Patient.patient_id == patient_id, Patient.is_active.is_(True)
            )
        )
        if patient is None:
            raise RehabError(403, "PATIENT_INACTIVE", "当前演示账号未绑定有效就诊人。")
        plan = RehabPlan(
            plan_id=plan_id,
            patient_id=patient_id,
            version=1,
            request_id=uuid.uuid4(),
            status=RehabPlanStatus.DRAFT,
            summary_text=summary_text,
            hospital="",
            department="",
            start_date=today + dt.timedelta(days=1),
            draft={},
            agent_trace=[],
            created_at=now,
            updated_at=now,
        )
        session.add(plan)

    saver = PostgresCheckpointSaver(sessions)
    graph = build_rehab_graph(sessions, settings, saver)
    config = {"configurable": {"thread_id": str(plan_id)}}
    initial_state = {
        "plan_id": str(plan_id),
        "patient_id": str(patient_id),
        "today": today.isoformat(),
        "now_iso": now.isoformat(),
        "summary_text": summary_text,
        "rework_count": 0,
        "user_edit": None,
        "trace": [],
    }
    try:
        state = await graph.ainvoke(initial_state, config)
    except ModelUnavailable:
        async with sessions.begin() as session:
            await session.execute(delete(RehabPlan).where(RehabPlan.plan_id == plan_id))
        raise

    draft_plan = state["draft_plan"]
    raw_items = draft_plan.get("items", [])
    stored_draft = {k: v for k, v in draft_plan.items() if k != "items"}

    async with sessions.begin() as session:
        plan = await _owned_plan(session, patient_id, plan_id, lock=True)
        plan.status = draft_plan["status"]
        plan.hospital = draft_plan["hospital"]
        plan.department = draft_plan["department"]
        plan.draft = stored_draft
        plan.agent_trace = state.get("trace", [])
        plan.updated_at = now
        _replace_items(session, plan_id, plan.version, raw_items)
        await session.flush()
        return await _patient_plan_view(session, plan)


async def list_patient_plans(
    session: AsyncSession, patient_id: uuid.UUID
) -> list[dict[str, Any]]:
    plans = (
        await session.scalars(
            select(RehabPlan)
            .where(RehabPlan.patient_id == patient_id)
            .order_by(RehabPlan.created_at.desc(), RehabPlan.plan_id.desc())
        )
    ).all()
    return [await _patient_plan_view(session, plan) for plan in plans]


async def get_patient_plan(
    session: AsyncSession, patient_id: uuid.UUID, plan_id: uuid.UUID
) -> dict[str, Any]:
    plan = await _owned_plan(session, patient_id, plan_id)
    return await _patient_plan_view(session, plan)


async def modify_plan(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    patient_id: uuid.UUID,
    plan_id: uuid.UUID,
    version: int,
    edit: dict[str, Any],
    now: dt.datetime,
) -> dict[str, Any]:
    for text_field in ("time_preference", "task_note"):
        val = edit.get(text_field)
        if isinstance(val, str) and detect_medical_overreach(val):
            raise RehabError(
                422,
                "MEDICAL_BOUNDARY",
                "康复计划不支持调整剂量、停药或添加诊断结论，请遵医嘱并咨询医生或药师。",
            )

    if edit.get("target") == "schedule" and edit.get("day"):
        today = now.astimezone(escort.SHANGHAI).date()
        req_day = dt.date.fromisoformat(edit["day"])
        if req_day <= today:
            raise RehabError(422, "INVALID_SLOT", "复诊日期请选择未来的有效日期。")

    async with sessions.begin() as session:
        plan = await _owned_plan(session, patient_id, plan_id, lock=True)
        if plan.status in {RehabPlanStatus.CONFIRMED, RehabPlanStatus.ABANDONED}:
            raise RehabError(
                409, "PLAN_FINALIZED", "该康复计划已结束确认或已放弃，无法继续修改。"
            )
        if plan.version != version:
            raise RehabError(
                409, "STALE_PLAN_VERSION", "计划草稿已更新，请刷新查看最新版本后再修改。"
            )

    saver = PostgresCheckpointSaver(sessions)
    graph = build_rehab_graph(sessions, settings, saver)
    config = {"configurable": {"thread_id": str(plan_id)}}
    state = await graph.ainvoke(
        Command(resume={"action": "modify", "edit": edit}),
        config,
    )

    draft_plan = state["draft_plan"]
    raw_items = draft_plan.get("items", [])
    stored_draft = {k: v for k, v in draft_plan.items() if k != "items"}

    async with sessions.begin() as session:
        plan = await _owned_plan(session, patient_id, plan_id, lock=True)
        if plan.status in {RehabPlanStatus.CONFIRMED, RehabPlanStatus.ABANDONED}:
            raise RehabError(
                409, "PLAN_FINALIZED", "该康复计划已结束确认或已放弃，无法继续修改。"
            )
        if plan.version != version:
            raise RehabError(
                409, "STALE_PLAN_VERSION", "计划草稿已并发更新，请刷新查看最新版本。"
            )
        next_version = plan.version + 1
        await session.execute(
            delete(RehabPlanItem).where(RehabPlanItem.plan_id == plan_id)
        )
        plan.version = next_version
        plan.request_id = uuid.uuid4()
        plan.status = draft_plan["status"]
        plan.hospital = draft_plan["hospital"]
        plan.department = draft_plan["department"]
        plan.draft = stored_draft
        plan.agent_trace = state.get("trace", [])
        plan.updated_at = now
        _replace_items(session, plan_id, next_version, raw_items)
        await session.flush()
        return await _patient_plan_view(session, plan)


async def confirm_plan(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    patient_id: uuid.UUID,
    plan_id: uuid.UUID,
    version: int,
    share_with_family: bool,
    now: dt.datetime,
) -> dict[str, Any]:
    already_confirmed = False
    async with sessions.begin() as session:
        plan = await _owned_plan(session, patient_id, plan_id, lock=True)
        if plan.status == RehabPlanStatus.CONFIRMED:
            if plan.version != version:
                raise RehabError(
                    409,
                    "STALE_PLAN_VERSION",
                    "旧版本草稿已失效，请查看已确认的最新康复计划。",
                )
            if plan.share_with_family != share_with_family:
                raise RehabError(
                    409,
                    "REQUEST_MISMATCH",
                    "该康复计划已按原共享授权确认，请刷新查看结果。",
                )
            already_confirmed = True
            return await _patient_plan_view(session, plan)

        if plan.status == RehabPlanStatus.ABANDONED:
            raise RehabError(
                409, "PLAN_ABANDONED", "该康复计划草稿已放弃，无法提交确认。"
            )
        if plan.version != version:
            raise RehabError(
                409,
                "STALE_PLAN_VERSION",
                "计划草稿已生成新版本，旧版本确认卡已失效。",
            )

        items = await _load_items(session, plan.plan_id, plan.version)
        booking_view: escort.BookingView | None = None
        for item in items:
            if item.category == "followup" and item.details.get("bookable"):
                details = item.details
                booking_req = escort.BookingRequest(
                    companion_id=uuid.UUID(details["companion_id"]),
                    request_id=plan.request_id,
                    hospital=details["hospital"],
                    department=details["department"],
                    scheduled_at=dt.datetime.fromisoformat(details["scheduled_at"]),
                    steps=[EscortStep(s) for s in details["steps"]],
                    share_with_family=share_with_family,
                )
                booking_view = await escort.create_booking(
                    session, patient_id, booking_req, now=now
                )
                break

        reminders = [
            {
                "medicine_name": item.details.get("medicine_name", item.title),
                "strength": item.details.get("strength", ""),
                "frequency": item.details.get("frequency", item.time_slot),
                "schedule_times": item.details.get("schedule_times", []),
                "pending_confirmation": item.details.get("pending_confirmation", False),
                "source_quote": item.source_quote,
            }
            for item in items
            if item.category == "medication"
        ]
        family_tasks = [
            {
                "title": item.title,
                "day": item.day.isoformat() if item.day else None,
                "time_slot": item.time_slot,
                "guardian_name": item.details.get("guardian_name"),
                "availability_status": item.details.get("availability_status"),
                "source_quote": item.source_quote,
            }
            for item in items
            if item.category == "family"
        ]

        acknowledged_manual = plan.status == RehabPlanStatus.MANUAL_REVIEW
        plan.status = RehabPlanStatus.CONFIRMED
        plan.share_with_family = share_with_family
        plan.booking_id = booking_view.booking_id if booking_view else None
        plan.confirmation = {
            "confirmed_version": plan.version,
            "confirmed_at": now.isoformat(),
            "booking_id": str(booking_view.booking_id) if booking_view else None,
            "reminders": reminders,
            "family_tasks": family_tasks,
            "acknowledged_manual_review": acknowledged_manual,
        }
        plan.updated_at = now
        await session.execute(
            update(RehabPlanItem)
            .where(
                RehabPlanItem.plan_id == plan.plan_id,
                RehabPlanItem.version == plan.version,
            )
            .values(status="confirmed")
        )

    if not already_confirmed:
        saver = PostgresCheckpointSaver(sessions)
        graph = build_rehab_graph(sessions, settings, saver)
        config = {"configurable": {"thread_id": str(plan_id)}}
        state = await graph.ainvoke(
            Command(
                resume={
                    "action": "confirm",
                    "version": version,
                    "share_with_family": share_with_family,
                }
            ),
            config,
        )
        async with sessions.begin() as session:
            plan = await _owned_plan(session, patient_id, plan_id, lock=True)
            plan.agent_trace = state.get("trace", plan.agent_trace)
            return await _patient_plan_view(session, plan)

    async with sessions.begin() as session:
        plan = await _owned_plan(session, patient_id, plan_id)
        return await _patient_plan_view(session, plan)


async def abandon_plan(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    patient_id: uuid.UUID,
    plan_id: uuid.UUID,
    version: int,
    now: dt.datetime,
) -> dict[str, Any]:
    already_abandoned = False
    async with sessions.begin() as session:
        plan = await _owned_plan(session, patient_id, plan_id, lock=True)
        if plan.status == RehabPlanStatus.ABANDONED and plan.version == version:
            already_abandoned = True
            return await _patient_plan_view(session, plan)
        if plan.status == RehabPlanStatus.CONFIRMED:
            raise RehabError(
                409, "PLAN_FINALIZED", "该康复计划已确认生效，无法放弃草稿。"
            )
        if plan.version != version:
            raise RehabError(
                409, "STALE_PLAN_VERSION", "计划草稿已更新，请查看最新版本后再操作。"
            )
        plan.status = RehabPlanStatus.ABANDONED
        plan.updated_at = now

    if not already_abandoned:
        saver = PostgresCheckpointSaver(sessions)
        graph = build_rehab_graph(sessions, settings, saver)
        config = {"configurable": {"thread_id": str(plan_id)}}
        state = await graph.ainvoke(
            Command(resume={"action": "abandon", "version": version}),
            config,
        )
        async with sessions.begin() as session:
            plan = await _owned_plan(session, patient_id, plan_id, lock=True)
            plan.agent_trace = state.get("trace", plan.agent_trace)
            return await _patient_plan_view(session, plan)

    async with sessions.begin() as session:
        plan = await _owned_plan(session, patient_id, plan_id)
        return await _patient_plan_view(session, plan)


def _normalize_availability(
    availability: dict[str, list[str]] | None,
) -> dict[str, list[str]] | None:
    if availability is None:
        return None
    normalized: dict[str, list[str]] = {}
    for wk in WEEKDAY_KEYS:
        periods = availability.get(wk)
        if periods:
            valid = [p for p in ("am", "pm") if p in periods]
            if valid:
                normalized[wk] = valid
    return normalized


async def list_patient_guardians(
    session: AsyncSession, patient_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(PatientGuardian, Account.name)
            .join(Account, Account.account_id == PatientGuardian.guardian_id)
            .where(
                PatientGuardian.patient_id == patient_id,
                PatientGuardian.is_active.is_(True),
                Account.is_active.is_(True),
                Account.role == Role.GUARDIAN,
            )
            .order_by(Account.name)
        )
    ).all()
    return [
        {
            "guardian_id": str(link.guardian_id),
            "name": name,
            "availability": link.availability,
        }
        for link, name in rows
    ]


async def set_patient_guardian_availability(
    session: AsyncSession,
    patient_id: uuid.UUID,
    availability: dict[str, list[str]] | None,
    guardian_id: uuid.UUID | None = None,
) -> list[dict[str, Any]]:
    query = (
        select(PatientGuardian)
        .join(Account, Account.account_id == PatientGuardian.guardian_id)
        .where(
            PatientGuardian.patient_id == patient_id,
            PatientGuardian.is_active.is_(True),
            Account.is_active.is_(True),
            Account.role == Role.GUARDIAN,
        )
        .with_for_update(of=PatientGuardian)
    )
    if guardian_id is not None:
        query = query.where(PatientGuardian.guardian_id == guardian_id)
    links = (await session.scalars(query)).all()
    if not links:
        raise RehabError(404, "GUARDIAN_NOT_FOUND", "当前就诊人未绑定有效家属账号。")
    cleaned = _normalize_availability(availability)
    for link in links:
        link.availability = cleaned
    await session.flush()
    return await list_patient_guardians(session, patient_id)


async def list_family_plans(
    session: AsyncSession, guardian_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        await session.execute(
            select(RehabPlan, Patient.name)
            .join(Patient, Patient.patient_id == RehabPlan.patient_id)
            .join(PatientGuardian, PatientGuardian.patient_id == RehabPlan.patient_id)
            .where(
                PatientGuardian.guardian_id == guardian_id,
                PatientGuardian.is_active.is_(True),
                Patient.is_active.is_(True),
                RehabPlan.status == RehabPlanStatus.CONFIRMED,
                RehabPlan.share_with_family.is_(True),
            )
            .execution_options(populate_existing=True)
            .order_by(RehabPlan.updated_at.desc(), RehabPlan.plan_id.desc())
        )
    ).all()
    return [
        await _family_plan_view(session, plan, patient_name)
        for plan, patient_name in rows
    ]


async def get_family_plan(
    session: AsyncSession, guardian_id: uuid.UUID, plan_id: uuid.UUID
) -> dict[str, Any]:
    row = (
        await session.execute(
            select(RehabPlan, Patient.name)
            .join(Patient, Patient.patient_id == RehabPlan.patient_id)
            .join(PatientGuardian, PatientGuardian.patient_id == RehabPlan.patient_id)
            .where(
                RehabPlan.plan_id == plan_id,
                PatientGuardian.guardian_id == guardian_id,
                PatientGuardian.is_active.is_(True),
                Patient.is_active.is_(True),
                RehabPlan.status == RehabPlanStatus.CONFIRMED,
                RehabPlan.share_with_family.is_(True),
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise RehabError(404, "NO_ACCESS", FAMILY_NO_ACCESS)
    plan, patient_name = row
    return await _family_plan_view(session, plan, patient_name)
