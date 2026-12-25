"""陪诊教学订单的范围、预约和状态推进。"""

import datetime as dt
import uuid
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from sqlalchemy import Select, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.escort import BookingStatus, EscortBooking, EscortProfile, EscortStep
from app.models.identity import Account, Patient, PatientGuardian, Role

SLOT_HOURS = (8, 10, 13, 15)
SHANGHAI = ZoneInfo("Asia/Shanghai")
ACTIVE_STATES = (
    BookingStatus.REQUESTED,
    BookingStatus.ACCEPTED,
    BookingStatus.IN_SERVICE,
)
TRANSITIONS: dict[str, tuple[tuple[BookingStatus, ...], BookingStatus]] = {
    "accept": ((BookingStatus.REQUESTED,), BookingStatus.ACCEPTED),
    "decline": ((BookingStatus.REQUESTED,), BookingStatus.DECLINED),
    "start": ((BookingStatus.ACCEPTED,), BookingStatus.IN_SERVICE),
    "finish": ((BookingStatus.IN_SERVICE,), BookingStatus.COMPLETED),
    "cancel": ((BookingStatus.REQUESTED, BookingStatus.ACCEPTED), BookingStatus.CANCELLED),
}


class EscortError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class CompanionView:
    companion_id: uuid.UUID
    name: str
    service_focus: str


@dataclass(frozen=True)
class BookingRequest:
    companion_id: uuid.UUID
    request_id: uuid.UUID
    hospital: str
    department: str
    scheduled_at: dt.datetime
    steps: list[EscortStep]
    share_with_family: bool


@dataclass(frozen=True)
class BookingView:
    booking_id: uuid.UUID
    patient_name: str
    companion_name: str
    hospital: str
    department: str
    scheduled_at: dt.datetime
    share_with_family: bool
    status: BookingStatus
    steps: list[EscortStep]
    events: list[dict[str, str]]


def _visible_bookings() -> Select[tuple[EscortBooking, str, str]]:
    return (
        select(EscortBooking, Patient.name, Account.name)
        .join(Patient, Patient.patient_id == EscortBooking.patient_id)
        .join(Account, Account.account_id == EscortBooking.companion_id)
    )


def _view(row: EscortBooking, patient_name: str, companion_name: str) -> BookingView:
    return BookingView(
        booking_id=row.booking_id,
        patient_name=patient_name,
        companion_name=companion_name,
        hospital=row.hospital,
        department=row.department,
        scheduled_at=row.scheduled_at,
        share_with_family=row.share_with_family,
        status=BookingStatus(row.status),
        steps=[EscortStep(step) for step in row.steps],
        events=row.events,
    )


async def _list(
    session: AsyncSession, query: Select[tuple[EscortBooking, str, str]]
) -> list[BookingView]:
    return [
        _view(booking, patient_name, companion_name)
        for booking, patient_name, companion_name in await session.execute(
            query.order_by(EscortBooking.created_at.desc(), EscortBooking.booking_id.desc())
        )
    ]


def _bookable_profiles() -> Select[tuple[EscortProfile, str]]:
    return (
        select(EscortProfile, Account.name)
        .join(Account, Account.account_id == EscortProfile.account_id)
        .where(
            EscortProfile.is_available.is_(True),
            Account.role == Role.COMPANION,
            Account.is_active.is_(True),
        )
    )


async def add_demo_profile(
    session: AsyncSession, *, account_id: uuid.UUID, service_focus: str
) -> None:
    await session.execute(
        insert(EscortProfile)
        .values(account_id=account_id, service_focus=service_focus)
        .on_conflict_do_nothing(index_elements=[EscortProfile.account_id])
    )


async def list_companions(session: AsyncSession) -> list[CompanionView]:
    return [
        CompanionView(profile.account_id, name, profile.service_focus)
        for profile, name in await session.execute(_bookable_profiles().order_by(Account.name))
    ]


async def list_patient(session: AsyncSession, patient_id: uuid.UUID) -> list[BookingView]:
    return await _list(session, _visible_bookings().where(EscortBooking.patient_id == patient_id))


async def list_staff(session: AsyncSession, companion_id: uuid.UUID | None) -> list[BookingView]:
    query = _visible_bookings()
    if companion_id is not None:
        query = query.where(EscortBooking.companion_id == companion_id)
    return await _list(session, query)


async def list_family(session: AsyncSession, guardian_id: uuid.UUID) -> list[BookingView]:
    return await _list(
        session,
        _visible_bookings()
        .join(PatientGuardian, PatientGuardian.patient_id == EscortBooking.patient_id)
        .where(
            PatientGuardian.guardian_id == guardian_id,
            PatientGuardian.is_active.is_(True),
            Patient.is_active.is_(True),
            EscortBooking.share_with_family.is_(True),
        ),
    )


def _event(action: str, *, step: EscortStep | None = None) -> dict[str, str]:
    event = {"action": action, "at": dt.datetime.now(dt.UTC).isoformat()}
    if step is not None:
        event["step"] = step.value
    return event


async def create_booking(
    session: AsyncSession, patient_id: uuid.UUID, request: BookingRequest
) -> BookingView:
    patient = await session.scalar(
        select(Patient)
        .where(Patient.patient_id == patient_id, Patient.is_active.is_(True))
        .with_for_update()
    )
    if patient is None:
        raise EscortError(403, "当前演示账号未绑定可用的就诊人。")

    # 同一就诊人锁定后才查请求，重试仍可返回已结束或已过预约时间的原订单。
    query = _visible_bookings().where(
        EscortBooking.patient_id == patient_id, EscortBooking.request_id == request.request_id
    )
    existing = (await session.execute(query)).one_or_none()
    steps = [step.value for step in EscortStep if step in request.steps]
    if existing is not None:
        booking, patient_name, companion_name = existing
        if (
            booking.hospital != request.hospital
            or booking.department != request.department
            or booking.companion_id != request.companion_id
            or booking.scheduled_at != request.scheduled_at
            or booking.steps != steps
            or booking.share_with_family != request.share_with_family
        ):
            raise EscortError(409, "同一次提交的预约信息已变更，请刷新查看原订单。")
        return _view(booking, patient_name, companion_name)

    slot = request.scheduled_at.astimezone(SHANGHAI)
    if slot.hour not in SLOT_HOURS or slot.minute or slot.second or slot.microsecond:
        raise EscortError(422, "请选择预约页面提供的陪诊时段。")
    if slot <= dt.datetime.now(dt.UTC):
        raise EscortError(422, "请选择未来的陪诊时段。")

    # 同一陪诊师的并发下单在档案行上串行，部分唯一索引同时保护库内约束。
    profile = (
        await session.execute(
            _bookable_profiles()
            .where(EscortProfile.account_id == request.companion_id)
            .with_for_update(of=EscortProfile)
        )
    ).one_or_none()
    if profile is None:
        raise EscortError(409, "该陪诊师暂不可预约，请选择其他陪诊师。")
    _, companion_name = profile
    occupied = await session.scalar(
        select(EscortBooking.booking_id).where(
            EscortBooking.companion_id == request.companion_id,
            EscortBooking.scheduled_at == request.scheduled_at,
            EscortBooking.status.in_(ACTIVE_STATES),
        )
    )
    if occupied is not None:
        raise EscortError(409, "该陪诊师在所选时段已有预约，请更换时段。")

    booking = EscortBooking(
        patient_id=patient_id,
        companion_id=request.companion_id,
        request_id=request.request_id,
        hospital=request.hospital,
        department=request.department,
        scheduled_at=request.scheduled_at,
        steps=steps,
        events=[_event("booked")],
        share_with_family=request.share_with_family,
    )
    session.add(booking)
    await session.flush()
    return _view(booking, patient.name, companion_name)


def _apply_action(booking: EscortBooking, action: str, step: EscortStep | None) -> None:
    completed = {event.get("step") for event in booking.events if event["action"] == "step"}
    if action == "step":
        if step not in booking.steps:
            raise EscortError(422, "该环节不在本次预约范围内。")
        if step in completed:
            return
        if booking.status != BookingStatus.IN_SERVICE:
            raise EscortError(409, "请先开始陪诊，再记录服务环节。")
    else:
        allowed, destination = TRANSITIONS[action]
        if booking.status == destination:
            return
        if booking.status not in allowed:
            raise EscortError(409, "预约状态已变化，请刷新后查看。")
        if action == "finish" and not set(booking.steps).issubset(completed):
            raise EscortError(409, "请先记录所有已预约的服务环节。")
        booking.status = destination
    booking.events = [*booking.events, _event(action, step=step)]


async def update_booking(
    session: AsyncSession,
    *,
    booking_id: uuid.UUID,
    actor_id: uuid.UUID,
    action: str,
    step: EscortStep | None = None,
) -> BookingView:
    owner = EscortBooking.patient_id if action == "cancel" else EscortBooking.companion_id
    result = (
        await session.execute(
            _visible_bookings()
            .where(EscortBooking.booking_id == booking_id, owner == actor_id)
            .with_for_update(of=EscortBooking)
        )
    ).one_or_none()
    if result is None:
        raise EscortError(404, "找不到该陪诊预约。")
    booking, patient_name, companion_name = result
    _apply_action(booking, action, step)
    await session.flush()
    return _view(booking, patient_name, companion_name)
