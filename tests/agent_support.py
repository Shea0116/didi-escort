import datetime as dt
import json
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import SecretStr
from sqlalchemy import delete, func, make_url, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.agent import agent_clock, agent_sessions
from app.core.config import get_settings
from app.core.security import Credential, issue
from app.db import get_session
from app.main import create_app
from app.models import Account, DemoDevice, Patient, Role
from app.models.escort import BookingStatus, EscortBooking, EscortProfile
from app.services import escort_service as escort

NOW = dt.datetime(2026, 12, 25, 12, tzinfo=escort.SHANGHAI)
DAY = NOW.date() + dt.timedelta(days=1)
BASE = "/api/agent/patient"
SAMPLE = "明天10:00去示例市中心医院全科门诊，找刘晓芸，需要检查陪同和取药协助。"
SOURCE = Path(__file__).resolve().parents[1] / "docs/examples/agent-business-cases.jsonl"
CASES = {
    case["id"]: case["turns"]
    for line in SOURCE.read_text().splitlines()
    if (case := json.loads(line))
}
REHAB_SOURCE = Path(__file__).resolve().parents[1] / "docs/examples/rehab-cases.jsonl"
REHAB_CASES = {
    case["id"]: case
    for line in REHAB_SOURCE.read_text().splitlines()
    if line.strip() and (case := json.loads(line))
}


def successful(response: Response) -> dict:
    assert response.is_success, response.text
    return response.json()


@dataclass
class Demo:
    app: FastAPI
    client: AsyncClient
    sessions: async_sessionmaker[AsyncSession]
    patients: tuple[uuid.UUID, uuid.UUID]
    companions: tuple[uuid.UUID, uuid.UUID]
    auth: tuple[dict[str, str], dict[str, str]]

    async def start(self, actor: int = 0) -> dict:
        return successful(await self.client.post(f"{BASE}/threads", headers=self.auth[actor]))

    async def turn(self, thread: dict, message: str, actor: int = 0) -> dict:
        return successful(
            await self.client.post(
                f"{BASE}/threads/{thread['thread_id']}/chat",
                headers=self.auth[actor],
                json={"revision": thread["revision"], "message": message},
            )
        )

    async def choose(self, thread: dict, index: int = 0, kind: str = "book") -> dict:
        return successful(
            await self.client.post(
                f"{BASE}/threads/{thread['thread_id']}/choices",
                headers=self.auth[0],
                json={"revision": thread["revision"], "index": index, "kind": kind},
            )
        )

    async def confirm(self, thread: dict, actor: int = 0, share: bool = False) -> Response:
        draft = thread["draft"]
        return await self.client.post(
            f"{BASE}/drafts/{draft['id']}/confirm",
            headers=self.auth[actor],
            json={"version": draft["version"], "share_with_family": share},
        )

    async def seed(
        self,
        hour: int,
        *,
        actor: int = 1,
        companion: int = 0,
        state: BookingStatus = BookingStatus.REQUESTED,
        day: dt.date = DAY,
    ) -> uuid.UUID:
        async with self.sessions.begin() as session:
            row = EscortBooking(
                patient_id=self.patients[actor],
                companion_id=self.companions[companion],
                request_id=uuid.uuid4(),
                hospital="测试占用医院",
                department="测试占用科室",
                scheduled_at=dt.datetime.combine(day, dt.time(hour), escort.SHANGHAI),
                status=state,
                steps=["examination"],
                events=[],
                share_with_family=True,
            )
            session.add(row)
            await session.flush()
            return row.booking_id

    async def count(self, actor: int = 0) -> int:
        async with self.sessions() as session:
            return (
                await session.scalar(
                    select(func.count())
                    .select_from(EscortBooking)
                    .where(EscortBooking.patient_id == self.patients[actor])
                )
                or 0
            )


@pytest_asyncio.fixture
async def demo(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest):
    settings = get_settings()
    if not request.config.pluginmanager.hasplugin("evals.probe"):
        monkeypatch.setattr(settings, "agent_mode", "local")
    if not settings.database_url_test:
        pytest.skip("需要隔离 PostgreSQL 测试库，才能验证真实订单和并发。")
    url = make_url(settings.database_url_test)
    assert url.host in {"127.0.0.1", "localhost", "::1"} and (url.database or "").endswith("_test")
    monkeypatch.setattr(
        settings, "jwt_secret", SecretStr("test-only-booking-agent-key-at-least-32")
    )
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    patient_ids = (uuid.uuid4(), uuid.uuid4())
    companion_ids = (uuid.uuid4(), uuid.uuid4())
    devices = (uuid.uuid4(), uuid.uuid4())
    try:
        async with sessions.begin() as session:
            if settings.agent_mode == "model" and await session.scalar(select(EscortProfile).limit(1)):
                pytest.fail("真实模型回放需要空白独立测试库，请勿使用已有演示档案。")
            session.add_all([Patient(patient_id=id_, name="就诊人") for id_ in patient_ids])
            for id_, name in zip(companion_ids, ("刘晓芸", "周明远"), strict=True):
                session.add(
                    Account(
                        account_id=id_,
                        name=name,
                        phone=str(id_),
                        password_hash="fixture",
                        role=Role.COMPANION,
                    )
                )
            await session.flush()
            for device, patient in zip(devices, patient_ids, strict=True):
                session.add(DemoDevice(device_id=device, patient_id=patient))
            for id_ in companion_ids:
                await escort.add_demo_profile(session, account_id=id_, service_focus="陪诊")
        headers = tuple(
            {
                "Authorization": "Bearer "
                + issue(Credential(device, "device", 0), "device", dt.timedelta(hours=1))
            }
            for device in devices
        )

        async def session_override():
            async with sessions.begin() as session:
                yield session

        app = create_app()
        app.dependency_overrides[get_session] = session_override
        app.dependency_overrides[agent_sessions] = lambda: sessions
        app.dependency_overrides[agent_clock] = lambda: lambda: NOW
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            yield Demo(app, client, sessions, patient_ids, companion_ids, headers)
    finally:
        async with sessions.begin() as session:
            await session.execute(delete(Patient).where(Patient.patient_id.in_(patient_ids)))
            await session.execute(delete(Account).where(Account.account_id.in_(companion_ids)))
        await engine.dispose()
