"""Booking assistance. Conversations propose actions and confirmed cards execute them."""

import datetime as dt
import re
import time
import uuid
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.models.agent import AgentDraft, AgentThread, AgentTurn
from app.models.escort import BookingStatus, EscortStep
from app.services import escort_service as escort
from app.services.booking_intent import Intent, interpret


class AgentError(escort.EscortError):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(status, message)
        self.agent_code = code


class Needs(BaseModel):
    hospital: str | None = None
    department: str | None = None
    day: dt.date | None = None
    steps: list[EscortStep] = Field(default_factory=list)
    companion: str | None = None
    companion_rule: Literal["required", "preferred"] = "preferred"
    hour: int | None = None
    time_rule: Literal["required", "preferred"] = "preferred"
    period: Literal["am", "pm", "any"] = "any"
    missing: str | None = None


class Choice(BaseModel):
    kind: Literal["book", "cancel"] = "book"
    companion_id: uuid.UUID | None = None
    companion_name: str
    hospital: str
    department: str
    scheduled_at: dt.datetime
    steps: list[EscortStep]
    booking_id: uuid.UUID | None = None


INITIAL = "告诉我哪天、去哪里、需要哪些陪同。“跟上次一样”也可以。"
QUESTIONS = {
    "hospital": "这次去哪家医院？",
    "department": "这次去哪个科室？",
    "day": "您想约哪天？预约按北京时间安排。",
    "steps": "您需要哪些陪同？可以说检查陪同、缴费协助、取药协助、医患沟通协助、挂号协助或情感陪伴。",
}
CAN_CANCEL = {BookingStatus.REQUESTED, BookingStatus.ACCEPTED}


def new_thread(session: AsyncSession, patient_id: uuid.UUID) -> AgentThread:
    thread = AgentThread(patient_id=patient_id, result={"message": INITIAL})
    session.add(thread)
    return thread


async def owned_thread(
    session: AsyncSession, patient_id: uuid.UUID, thread_id: uuid.UUID, *, lock: bool = False
) -> AgentThread:
    query = select(AgentThread).where(
        AgentThread.thread_id == thread_id, AgentThread.patient_id == patient_id
    )
    thread = await session.scalar(query.with_for_update() if lock else query)
    if thread is None:
        raise AgentError(404, "THREAD_NOT_FOUND", "找不到这次预约对话。")
    return thread


async def view(session: AsyncSession, thread: AgentThread, now: dt.datetime) -> dict:
    result = {**thread.result, "thread_id": thread.thread_id, "revision": thread.revision}
    if draft_id := result.get("draft_id"):
        draft = await session.get(AgentDraft, uuid.UUID(draft_id))
        if draft and draft.status == "pending" and draft.expires_at > now:
            result["draft"] = {
                "id": draft.draft_id, "version": draft.version,
                "expires_at": draft.expires_at.astimezone(dt.UTC).isoformat(),
                "choice": draft.payload,
            }
        elif draft and draft.status == "pending":
            result["message"] = "这张确认卡已过期，请重新说明要预约的时间或选择其他方案。"
    result.pop("draft_id", None)
    if booking_id := result.pop("booking_id", None):
        result["booking"] = await escort.patient_booking(
            session, thread.patient_id, uuid.UUID(booking_id)
        )
    return result


def _check_revision(thread: AgentThread, revision: int) -> None:
    if thread.revision != revision:
        raise AgentError(409, "STALE_THREAD", "对话已更新，请查看最新内容后重试。")


async def _advance(session: AsyncSession, thread: AgentThread, result: dict) -> None:
    await session.execute(
        update(AgentDraft)
        .where(AgentDraft.thread_id == thread.thread_id, AgentDraft.status == "pending")
        .values(status="superseded")
    )
    thread.revision += 1
    thread.result = result


async def _stage(
    session: AsyncSession, thread: AgentThread, choice: Choice, now: dt.datetime
) -> None:
    message = (
        "请核对要取消的正式预约。"
        if choice.kind == "cancel"
        else "请核对陪诊安排。点击确认后才会提交预约。"
    )
    await _advance(session, thread, {"message": message})
    draft = AgentDraft(
        draft_id=uuid.uuid4(),
        thread_id=thread.thread_id, version=thread.revision,
        payload=choice.model_dump(mode="json"), expires_at=now + dt.timedelta(minutes=30),
    )
    session.add(draft)
    thread.result = {"message": message, "draft_id": str(draft.draft_id)}
    await session.flush()


def apply_intent(needs: Needs, intent: Intent) -> None:
    for field in ("hospital", "department", "day"):
        if (value := getattr(intent, field)) is not None:
            setattr(needs, field, value)
    if intent.period != "keep":
        needs.period = intent.period
    elif intent.hour is not None and (
        (needs.period == "am" and intent.hour >= 12) or (needs.period == "pm" and intent.hour < 12)
    ):
        needs.period = "any"
    if intent.hour is not None:
        needs.hour = intent.hour
        needs.time_rule = "preferred" if intent.time_rule == "preferred" else "required"
    elif intent.time_rule == "any":
        needs.hour = None
    if intent.companion_rule == "any":
        needs.companion = None
    elif intent.companion:
        needs.companion = intent.companion
        needs.companion_rule = "preferred" if intent.companion_rule == "preferred" else "required"
    elif intent.companion_rule in ("required", "preferred"):
        needs.companion_rule = intent.companion_rule
    steps = set() if intent.replace_steps else set(needs.steps)
    steps.update(intent.add_steps)
    steps.difference_update(intent.remove_steps)
    needs.steps = [step for step in EscortStep if step in steps]


async def _reuse(session: AsyncSession, patient_id: uuid.UUID, needs: Needs, intent: Intent) -> str | None:
    historical = await escort.recent_completed(session, patient_id)
    if not historical:
        return "没有找到您本人已完成的预约。请告诉我想找哪位陪诊师，或说“谁都行”。"
    booking, name = historical[0]
    if len(historical) > 1:
        second, other_name = historical[1]
        if booking.scheduled_at == second.scheduled_at and (
            name != other_name or (intent.reuse == "all" and (
                booking.hospital, booking.department, booking.steps
            ) != (second.hospital, second.department, second.steps))
        ):
            return "您最近同一时段有多笔预约。请告诉我本次医院、科室和想找的陪诊师。"
    needs.companion = name
    needs.companion_rule = "preferred" if intent.reuse == "all" else "required"
    if intent.reuse == "all":
        needs.hospital = booking.hospital
        needs.department = booking.department
        needs.steps = [EscortStep(step) for step in booking.steps]
    return None


def _eligible(needs: Needs, profile: escort.CompanionView, slot: dt.datetime) -> bool:
    if needs.companion and needs.companion_rule == "required" and needs.companion != profile.name:
        return False
    if needs.hour is not None and needs.time_rule == "required" and needs.hour != slot.hour:
        return False
    return needs.period == "any" or (needs.period == "am") == (slot.hour < 12)


async def _recommend(
    session: AsyncSession, thread: AgentThread, needs: Needs, now: dt.datetime,
    *, conflict: bool = False,
) -> None:
    for field, question in QUESTIONS.items():
        if not getattr(needs, field):
            needs.missing = field
            await _advance(session, thread, {"message": question})
            return
    needs.missing = None
    assert needs.day and needs.hospital and needs.department
    if needs.day < now.astimezone(escort.SHANGHAI).date():
        await _advance(session, thread, {"message": "这个日期已经过去，请提供新的预约日期。"})
        return
    if needs.hour is not None and needs.hour not in escort.SLOT_HOURS and needs.time_rule == "required":
        await _advance(
            session,
            thread,
            {"message": "陪诊仅支持上班时间（08:00–11:00、13:00–17:00）的整点时段，请选择一个时段。"},
        )
        return
    profiles = await escort.list_companions(session)
    slots = await escort.list_available_slots(session, needs.day, now)
    choices = [
        Choice(
            companion_id=profile.companion_id, companion_name=profile.name,
            hospital=needs.hospital, department=needs.department, scheduled_at=slot,
            steps=needs.steps,
        )
        for profile in profiles
        for slot in slots.get(profile.companion_id, [])
        if _eligible(needs, profile, slot)
    ]
    if not choices:
        await _advance(session, thread, {
            "message": "当前没有符合你明确条件的空档。可以告诉我是否愿意换日期、时段或陪诊师。",
        })
        return

    def matches(choice: Choice) -> tuple[bool, bool]:
        return (
            needs.companion is None or choice.companion_name == needs.companion,
            needs.hour is None or choice.scheduled_at.hour == needs.hour,
        )

    choices.sort(key=lambda item: (-sum(matches(item)), item.scheduled_at, item.companion_name))
    first = choices[0]
    if not conflict and len(choices) == 1 and all(matches(first)):
        await _stage(session, thread, first, now)
        return
    exact = [choice for choice in choices if all(matches(choice))]
    if not conflict and len(exact) == 1 and needs.companion and needs.hour is not None:
        await _stage(session, thread, exact[0], now)
        return
    selected = [first]
    alternate = next((option for option in choices[1:] if matches(option) != matches(first)), None)
    if alternate is None and len(choices) > 1:
        alternate = choices[1]
    if alternate is not None:
        selected.append(alternate)
    message = "刚才的安排已经不可用。请重新选择并确认。" if conflict else "这些是符合你明确条件的空档，请选择。"
    if not conflict and not all(matches(first)):
        message = "原偏好无法同时满足。下面是保留你明确条件的备选，请选择。"
    await _advance(session, thread, {
        "message": message,
        "choices": [choice.model_dump(mode="json") for choice in selected],
    })


async def _cancel_options(session: AsyncSession, thread: AgentThread, now: dt.datetime) -> None:
    choices = [
        Choice(
            kind="cancel", booking_id=row.booking_id, companion_name=row.companion_name,
            hospital=row.hospital, department=row.department, scheduled_at=row.scheduled_at,
            steps=row.steps,
        )
        for row in await escort.list_patient(session, thread.patient_id)
        if row.status in CAN_CANCEL
    ][:5]
    # Preserve the current proposal, while invalidating stale buttons for the changed menu.
    if draft_id := thread.result.get("draft_id"):
        draft = await session.get(AgentDraft, uuid.UUID(draft_id))
        if draft and draft.status == "pending":
            await _stage(session, thread, Choice.model_validate(draft.payload), now)
    elif thread.result.get("choices"):
        await _advance(session, thread, {"choices": thread.result["choices"]})
    if thread.result.get("draft_id") or thread.result.get("choices"):
        thread.result = {
            **thread.result,
            "message": (
                "您想放弃这份草稿，还是取消一笔正式预约？请选择对应操作。"
                if choices else "您可以放弃当前草稿。目前没有可取消的正式预约。"
            ),
            "cancel_choices": [choice.model_dump(mode="json") for choice in choices],
        }
        return
    await _advance(session, thread, {
        "message": "请选择要取消的正式预约。" if choices else "目前没有可取消的正式预约。",
        "cancel_choices": [choice.model_dump(mode="json") for choice in choices],
        "cancelling": True,
    })


async def chat(
    sessions: async_sessionmaker[AsyncSession], settings: Settings, patient_id: uuid.UUID,
    thread_id: uuid.UUID, revision: int, message: str, now: dt.datetime, trace_id: str,
) -> dict:
    if re.search(r"医嘱|药盒|每片|每粒|服用|一次吃|剂量|[0-9]\s*(?:mg|毫克|微克)", message, re.I):
        raise AgentError(422, "MEDICINE_ONLY", "药品规格请在拍照识药中核对，服法与剂量请咨询医生或药师。")
    async with sessions.begin() as session:
        thread = await owned_thread(session, patient_id, thread_id)
        _check_revision(thread, revision)
        state = thread.state
        names = [item.name for item in await escort.list_companions(session)]

    tools = ["list_companions"]

    async def read_tool(name: str, args: dict) -> dict:
        if name == "get_my_recent_bookings" and not args:
            tools.append(name)
            async with sessions.begin() as session:
                rows = await escort.recent_completed(session, patient_id)
                return {"visits": [
                    {"companion": companion, "hospital": booking.hospital, "department": booking.department,
                     "steps": booking.steps, "scheduled_at": booking.scheduled_at.isoformat()}
                    for booking, companion in rows
                ]}
        if name == "find_available_slots" and set(args) == {"day"}:
            try:
                day = dt.date.fromisoformat(args["day"])
            except (TypeError, ValueError):
                return {"error": "INVALID_DAY"}
            tools.append(name)
            async with sessions.begin() as session:
                slots = await escort.list_available_slots(session, day, now)
                profiles = await escort.list_companions(session)
                return {"options": [
                    {"companion": profile.name,
                     "times": [slot.isoformat() for slot in slots.get(profile.companion_id, [])]}
                    for profile in profiles
                ]}
        return {"error": "TOOL_NOT_ALLOWED"}

    start = time.monotonic()
    intent = await interpret(
        settings, message, now.astimezone(escort.SHANGHAI).date(), names, state, read_tool
    )
    latency = round((time.monotonic() - start) * 1000)
    async with sessions.begin() as session:
        thread = await owned_thread(session, patient_id, thread_id, lock=True)
        _check_revision(thread, revision)
        keeping_order = (thread.result.get("draft_id") and thread.result.get("cancel_choices")
                         and re.search("不约了|放弃草稿", message) and re.search("照旧|保留|不变", message))
        if keeping_order:
            intent = Intent(action="abandon")
        if intent.action == "abandon":
            await abandon(session, thread)
        elif intent.action == "cancel":
            tools.append("list_patient")
            await _cancel_options(session, thread, now)
        elif intent.action == "status":
            if thread.result.get("booking_id") and thread.result.get("confirmed"):
                message_text = "本次确认对应一笔陪诊订单，当前状态可在右侧查看。医院挂号需由医院确认。"
            else:
                message_text = "本轮尚未确认新的陪诊预约。医院挂号需由医院确认。"
            thread.result = {**thread.result, "message": message_text}
        elif intent.action == "other" or not intent.model_fields_set:
            thread.result = {**thread.result, "message": "可以继续告诉我预约需求，或查看当前方案。"}
        else:
            needs = Needs.model_validate(thread.state)
            followup = None
            if intent.reuse != "none":
                tools.append("recent_completed")
                followup = await _reuse(session, patient_id, needs, intent)
            apply_intent(needs, intent)
            if followup and not intent.companion:
                await _advance(session, thread, {"message": followup})
            else:
                tools.append("list_available_slots")
                await _recommend(session, thread, needs, now)
            thread.state = needs.model_dump(mode="json")
        session.add(AgentTurn(
            thread_id=thread_id, trace_id=trace_id, mode=settings.agent_mode,
            outcome=intent.action, latency_ms=latency, tools=tools,
        ))
        return await view(session, thread, now)


async def choose(
    session: AsyncSession, thread: AgentThread, revision: int, index: int,
    kind: Literal["book", "cancel"], now: dt.datetime,
) -> dict:
    _check_revision(thread, revision)
    options = thread.result.get("choices" if kind == "book" else "cancel_choices", [])
    if not 0 <= index < len(options):
        raise AgentError(409, "CHOICE_UNAVAILABLE", "这个选项已失效，请查看最新方案。")
    choice = Choice.model_validate(options[index])
    await _stage(session, thread, choice, now)
    return await view(session, thread, now)


async def abandon(session: AsyncSession, thread: AgentThread) -> None:
    await _advance(session, thread, {"message": "已放弃当前草稿。可以重新描述新的陪诊需求。"})
    thread.state = {}


async def confirm(
    session: AsyncSession, patient_id: uuid.UUID, draft_id: uuid.UUID, version: int,
    share: bool, now: dt.datetime,
) -> dict:
    draft_thread_id = await session.scalar(select(AgentDraft.thread_id).where(AgentDraft.draft_id == draft_id))
    if draft_thread_id is None:
        raise AgentError(404, "DRAFT_NOT_FOUND", "找不到这张确认卡。")
    thread = await owned_thread(session, patient_id, draft_thread_id, lock=True)
    draft = await session.get(AgentDraft, draft_id, with_for_update=True)
    assert draft is not None
    if draft.version != version:
        raise AgentError(409, "STALE_DRAFT_VERSION", "确认卡已更新，请查看最新方案。")
    if draft.status == "confirmed" and draft.booking_id:
        booking = await escort.patient_booking(session, patient_id, draft.booking_id)
        if booking:
            return {**await view(session, thread, now), "booking": booking, "confirmed": True}
    if draft.status != "pending" or thread.revision != version:
        raise AgentError(409, "STALE_DRAFT_VERSION", "确认卡已更新，请查看最新方案。")
    if draft.expires_at <= now:
        raise AgentError(409, "DRAFT_EXPIRED", "确认卡已过期，请重新选择。")
    choice = Choice.model_validate(draft.payload)
    if choice.kind == "cancel":
        assert choice.booking_id
        booking = await escort.update_booking(
            session, booking_id=choice.booking_id, actor_id=patient_id, action="cancel"
        )
        message = "预约已取消。"
    else:
        assert choice.companion_id
        try:
            booking = await escort.create_booking(
                session, patient_id,
                escort.BookingRequest(
                    companion_id=choice.companion_id, request_id=draft.request_id,
                    hospital=choice.hospital, department=choice.department,
                    scheduled_at=choice.scheduled_at, steps=choice.steps, share_with_family=share,
                ),
                now=now,
            )
        except escort.EscortError as error:
            if error.code not in {
                escort.EscortErrorCode.SLOT_OCCUPIED, escort.EscortErrorCode.COMPANION_UNAVAILABLE,
                escort.EscortErrorCode.INVALID_SLOT,
            }:
                raise
            draft.status = "conflict"
            await _recommend(session, thread, Needs.model_validate(thread.state), now, conflict=True)
            return {**await view(session, thread, now), "code": error.code}
        message = "陪诊预约已提交，等待陪诊师接单。"
    draft.status = "confirmed"
    draft.booking_id = booking.booking_id
    thread.result = {"message": message, "booking_id": str(booking.booking_id), "confirmed": True}
    thread.revision += 1
    thread.state = {}
    return await view(session, thread, now)
