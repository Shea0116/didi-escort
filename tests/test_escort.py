from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import AsyncIterator

import pytest
from fastapi import Header
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.api.agent import agent_clock
from app.core.auth import Identity, current_identity
from app.db import get_session
from app.main import create_app
from app.models import Account, Patient, PatientGuardian, Role
from app.models.escort import BookingStatus, EscortBooking, EscortStep
from app.services.escort_service import SHANGHAI, EscortError, _apply_action, add_demo_profile


async def test_escort_requires_session() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        for route in ("companions", "patient/bookings", "staff/bookings", "family/bookings"):
            assert (await client.get(f"/api/escort/{route}")).status_code == 401


def test_escort_steps_are_required_and_idempotent() -> None:
    booking = EscortBooking(status=BookingStatus.REQUESTED, steps=[EscortStep.PAYMENT], events=[])
    with pytest.raises(EscortError, match="请先开始"):
        _apply_action(booking, "step", EscortStep.PAYMENT)

    _apply_action(booking, "accept", None)
    _apply_action(booking, "accept", None)
    booking.scheduled_at = dt.datetime.now(dt.UTC)
    with pytest.raises(EscortError, match="会合"):
        _apply_action(booking, "start", None)
    for minutes in (-1, 60):
        with pytest.raises(EscortError, match="一小时"):
            _apply_action(booking, "start", None, now=booking.scheduled_at + dt.timedelta(minutes=minutes), met=True)
    _apply_action(booking, "start", None, met=True)
    with pytest.raises(EscortError, match="所有已预约"):
        _apply_action(booking, "finish", None)
    with pytest.raises(EscortError, match="预约范围"):
        _apply_action(booking, "step", EscortStep.MEDICINE_PICKUP)

    _apply_action(booking, "step", EscortStep.PAYMENT)
    _apply_action(booking, "step", EscortStep.PAYMENT)
    _apply_action(booking, "finish", None)
    assert booking.status == BookingStatus.COMPLETED
    assert [event["action"] for event in booking.events] == ["accept", "start", "step", "finish"]


@pytest.mark.asyncio
async def test_escort_appointment_flow_and_isolation(db_conn: AsyncConnection) -> None:
    async with AsyncSession(db_conn, join_transaction_mode="create_savepoint") as session:
        patient, other = Patient(name="演示甲"), Patient(name="演示乙")
        companion = Account(
            name="陪诊员甲", phone="demo-companion", role=Role.COMPANION, password_hash="fixture"
        )
        guardian = Account(
            name="绑定家属", phone="demo-guardian", role=Role.GUARDIAN, password_hash="fixture"
        )
        unbound = Account(
            name="未绑定家属", phone="demo-unbound", role=Role.GUARDIAN, password_hash="fixture"
        )
        session.add_all([patient, other, companion, guardian, unbound])
        await session.flush()
        session.add(PatientGuardian(patient_id=patient.patient_id, guardian_id=guardian.account_id))
        await add_demo_profile(session, account_id=companion.account_id, service_focus="演示用")
        companion_id = str(companion.account_id)
        identities = {
            "patient": Identity("device", uuid.uuid4(), patient_id=patient.patient_id),
            "other": Identity("device", uuid.uuid4(), patient_id=other.patient_id),
            "companion": Identity("staff", companion.account_id, role=Role.COMPANION),
            "other-companion": Identity("staff", uuid.uuid4(), role=Role.COMPANION),
            "admin": Identity("staff", uuid.uuid4(), role=Role.ADMIN),
            "guardian": Identity("guardian", guardian.account_id, role=Role.GUARDIAN),
            "unbound": Identity("guardian", unbound.account_id, role=Role.GUARDIAN),
        }
        await session.commit()

    async def identity(x_demo_actor: str = Header()) -> Identity:
        return identities[x_demo_actor]

    async def request_session() -> AsyncIterator[AsyncSession]:
        async with (
            AsyncSession(db_conn, join_transaction_mode="create_savepoint") as session,
            session.begin(),
        ):
            yield session

    app = create_app()
    app.dependency_overrides[current_identity] = identity
    app.dependency_overrides[get_session] = request_session
    tomorrow = dt.datetime.now(SHANGHAI).date() + dt.timedelta(days=1)
    start = dt.datetime.combine(tomorrow, dt.time(8), SHANGHAI)
    app.dependency_overrides[agent_clock] = lambda: lambda: start
    body = {
        "request_id": str(uuid.uuid4()),
        "companion_id": companion_id,
        "hospital": "演示医院",
        "department": "全科门诊",
        "scheduled_at": start.isoformat(),
        "share_with_family": True,
        "steps": ["payment", "communication"],
    }
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test/api/escort/"
    ) as client:
        patient_header = {"X-Demo-Actor": "patient"}
        companion_header = {"X-Demo-Actor": "companion"}
        guardian_header = {"X-Demo-Actor": "guardian"}
        catalogue = await client.get("companions", headers=patient_header)
        assert [item["companion_id"] for item in catalogue.json()] == [companion_id]

        created = await client.post("patient/bookings", json=body, headers=patient_header)
        assert created.status_code == 201, created.text
        booking = created.json()
        booking_id = booking["booking_id"]
        assert booking["status"] == "requested"
        retried = await client.post("patient/bookings", json=body, headers=patient_header)
        assert retried.json()["booking_id"] == booking_id
        changed = await client.post(
            "patient/bookings", json={**body, "department": "改变科室"}, headers=patient_header
        )
        assert changed.status_code == 409
        occupied = await client.post(
            "patient/bookings",
            json={**body, "request_id": str(uuid.uuid4())},
            headers=patient_header,
        )
        assert occupied.status_code == 409

        hidden = await client.post(
            "patient/bookings",
            json={
                **body,
                "request_id": str(uuid.uuid4()),
                "scheduled_at": (start + dt.timedelta(hours=1)).isoformat(),
                "share_with_family": False,
            },
            headers=patient_header,
        )
        assert hidden.status_code == 201, hidden.text
        for boundary_offset in (4, 10):
            off_duty = await client.post(
                "patient/bookings",
                json={
                    **body,
                    "request_id": str(uuid.uuid4()),
                    "scheduled_at": (start + dt.timedelta(hours=boundary_offset)).isoformat(),
                },
                headers=patient_header,
            )
            assert off_duty.status_code == 422
        shared = await client.get("family/bookings", headers=guardian_header)
        assert [patient_booking["booking_id"] for patient_booking in shared.json()] == [booking_id]
        unrelated = await client.get("family/bookings", headers={"X-Demo-Actor": "unbound"})
        assert unrelated.json() == []
        cancel = await client.post(
            f"patient/bookings/{booking_id}/cancel", headers={"X-Demo-Actor": "other"}
        )
        assert cancel.status_code == 404

        url = f"staff/bookings/{booking_id}/actions"
        for actor, status in (("other-companion", 404), ("admin", 403)):
            foreign = await client.post(
                url, json={"action": "accept"}, headers={"X-Demo-Actor": actor}
            )
            assert foreign.status_code == status
        for action in (
            {"action": "accept"},
            {"action": "start", "met": True},
            {"action": "step", "step": "payment"},
            {"action": "step", "step": "communication"},
            {"action": "finish"},
        ):
            updated = await client.post(url, json=action, headers=companion_header)
            assert updated.status_code == 200, updated.text
        shared = await client.get("family/bookings", headers=guardian_header)
        assert shared.json()[0]["status"] == "completed"
