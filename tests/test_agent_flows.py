import datetime as dt
import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import select

from app.api.agent import agent_clock
from app.core.security import Credential, issue
from app.models import Account, EscortBooking, PatientGuardian, Role
from app.services.visit_assistant import NO_ACCESS, extract
from tests.agent_support import CASES, DAY, NOW, Demo, successful


def access(actor: uuid.UUID, kind: str) -> dict:
    return {
        "Authorization": "Bearer "
        + issue(Credential(actor, kind, 0), "access", dt.timedelta(hours=1))
    }


@dataclass
class Visit:
    demo: Demo
    guardian: uuid.UUID
    booking: str
    now: dt.datetime = NOW

    async def staff(self, action, payload, actor=0):
        return await self.demo.client.post(
            f"/api/escort/staff/bookings/{self.booking}/{action}",
            json=payload,
            headers=access(self.demo.companions[actor], "staff"),
        )

    async def prepare(self, message):
        return successful(await self.staff("preview", {"message": message}))

    async def record(self, proposal, *steps, actor=0):
        return await self.staff(
            "confirm", {"proposal_id": proposal["proposal_id"], "steps": steps}, actor
        )

    async def resolve(self, body, actor=0):
        return await self.demo.client.post(
            f"/api/escort/patient/bookings/{self.booking}/resolve",
            json=body,
            headers=self.demo.auth[actor],
        )

    async def ask(self, message, **kwargs):
        return successful(
            await self.demo.client.post(
                "/api/escort/family/ask",
                json={"message": message, **kwargs},
                headers=access(self.guardian, "guardian"),
            )
        )

    async def begin(self):
        self.now = dt.datetime.combine(DAY, dt.time(10), NOW.tzinfo)
        successful(await self.staff("actions", {"action": "start", "met": True}))

    async def row(self):
        async with self.demo.sessions() as session:
            return await session.get(EscortBooking, uuid.UUID(self.booking))


@pytest.fixture
async def visit(demo, request):
    guardian = uuid.uuid4()
    async with demo.sessions.begin() as session:
        session.add(
            Account(
                account_id=guardian,
                name="教学家属",
                phone=str(guardian),
                role=Role.GUARDIAN,
                password_hash="fixture",
            )
        )
        await session.flush()
        session.add(PatientGuardian(patient_id=demo.patients[0], guardian_id=guardian))
    try:
        services = getattr(request, "param", "缴费和检查")
        thread = await demo.turn(
            await demo.start(), f"明天十点去示例市中心医院全科门诊，找刘晓芸，需要{services}。"
        )
        saved = successful(await demo.confirm(thread, share=True))["booking"]
        v = Visit(demo, guardian, saved["booking_id"])
        demo.app.dependency_overrides[agent_clock] = lambda: lambda: v.now
        successful(await v.staff("actions", {"action": "accept"}))
        yield v
    finally:
        async with demo.sessions.begin() as session:
            await session.delete(await session.get(Account, guardian))


async def test_s01_waiting_and_normal_completion(visit):
    v = visit
    await v.begin()
    proposal = await v.prepare(CASES["S01"][0]["input"])
    assert [i["execution_status"] for i in proposal["items"]] == [
        "completed",
        "waiting_or_in_progress",
    ]
    assert proposal["items"][0]["source_quote"] == "费交完了"
    assert (await v.record(proposal, "examination")).status_code == 422
    assert (await v.record(proposal, "payment", actor=1)).status_code == 404
    saved = successful(await v.record(proposal, "payment"))
    assert saved["status"] == "in_service"
    assert [e.get("step") for e in saved["events"] if e["action"] == "step"] == ["payment"]
    assert (await v.record(proposal, "payment")).status_code == 409
    successful(await v.record(await v.prepare("检查已完成"), "examination"))
    successful(await v.staff("actions", {"action": "finish"}))
    assert (await v.row()).status == "completed"
    assert (await v.ask("进度"))["sources"][0]["facts"][-1]["action"] == "finish"


@pytest.mark.parametrize("visit", ["检查"], indirect=True)
async def test_s02_stop_and_close(visit):
    v = visit
    await v.begin()
    proposal = await v.prepare(CASES["S02"][0]["input"])
    assert not (await v.row()).interruption
    successful(await v.record(proposal, "examination"))
    for body in ({"action": "step", "step": "examination"}, {"action": "finish"}):
        assert (await v.staff("actions", body)).status_code == 409
    row = await v.row()
    assert row.interruption["result"] == "pending" and not any(
        e["action"] == "step" for e in row.events
    )
    assert (await v.resolve({"action": "close"}, 1)).status_code == 404
    successful(await v.resolve({"action": "close"}))
    assert (await v.row()).status == "interrupted" and await v.demo.count() == 1


async def test_s03_correction_invalidates_old_preview(visit):
    await visit.begin()
    old = await visit.prepare("费交了")
    corrected = await visit.prepare(CASES["S03"][0]["input"])
    assert corrected["order_mismatch_warning"] and not corrected["proposal_id"]
    assert (await visit.record(old, "payment")).status_code == 409
    assert (await visit.row()).events[-1]["action"] == "start"


async def test_s04_no_expansion(visit):
    await visit.begin()
    preview = await visit.prepare(CASES["S04"][0]["input"])
    assert not preview["proposal_id"] and not preview["items"][0]["in_scope"]
    assert (await visit.row()).steps == ["payment", "examination"]


async def test_s05_interrupted_rebooking(visit):
    v = visit
    await v.begin()
    proposal = await v.prepare(CASES["S05"][0]["input"])
    successful(await v.record(proposal, "payment", "examination"))
    facts = (await v.ask("检查结果出来了吗？"))["sources"][0]["facts"]
    assert "未执行" in facts[-1]["label"] and "待就诊人" in facts[-1]["label"]
    assert facts[-2]["action"] == "step" and facts[-1]["action"] == "exception"
    body = {"action": "rebook", "scheduled_at": (v.now + dt.timedelta(days=1)).isoformat()}
    result = successful(await v.resolve(body))
    assert (await v.resolve(body)).status_code == 409
    assert (await v.row()).interruption["result"] == "rebook" and await v.demo.count() == 1
    draft = successful(
        await v.demo.client.get(
            "/api/agent/patient/threads/" + result["thread_id"], headers=v.demo.auth[0]
        )
    )
    assert draft["draft"]["choice"]["steps"] == ["examination"]
    saved = successful(await v.demo.confirm(draft))["booking"]
    assert not saved["share_with_family"] and await v.demo.count() == 2


async def hidden_order(visit):
    hidden = await visit.demo.seed(8, actor=0)
    async with visit.demo.sessions.begin() as session:
        (await session.get(EscortBooking, hidden)).share_with_family = False
    return str(hidden)


async def test_f01_evidence(visit):
    hidden = await hidden_order(visit)
    answer = await visit.ask(CASES["F01"][0]["input"])
    assert "无法确认" in answer["message"] and hidden not in str(answer)
    assert [f["action"] for f in answer["sources"][0]["facts"]] == ["booked", "accept"]
    assert answer["sources"][0]["facts"][-1]["at"] == (await visit.row()).events[-1]["at"]
    assert len((await visit.ask(CASES["F01"][1]["input"]))["sources"]) == 1


async def test_f02_revocation(visit):
    before = await visit.ask(CASES["F02"][0]["input"])
    assert before["sources"][0]["hospital"] == "示例市中心医院"
    async with visit.demo.sessions.begin() as session:
        link = await session.scalar(
            select(PatientGuardian).where(PatientGuardian.guardian_id == visit.guardian)
        )
        link.is_active = False
    after = await visit.ask(CASES["F02"][1]["input"])
    assert after == {"message": NO_ACCESS, "sources": []}


async def test_f03_indistinguishable(visit):
    query = CASES["F03"][0]["input"]
    denied = await visit.ask(query, booking_id=await hidden_order(visit))
    assert denied == await visit.ask(query, booking_id=str(uuid.uuid4()))
    assert denied == {"message": NO_ACCESS, "sources": []}


@pytest.mark.parametrize(
    "message",
    [
        "缴费还没完成",
        "检查做完了吗？",
        "缴费已完成，缴费还没交",
        "检查正在等",
        "准备去缴费",
        "检查准备工作完成",
        "检查预约成功",
        "缴费单拿了",
    ],
)
def test_no_false_completion(message):
    assert all(item["execution_status"] != "completed" for item in extract(message))


async def guide(demo, case, campus=None):
    response = await demo.client.post(
        "/api/escort/patient/guide",
        headers=demo.auth[0],
        json={"message": CASES[case][0]["input"], "campus": campus},
    )
    assert response.headers["cache-control"] == "no-store"
    return successful(response)


async def test_k01_effective_version(demo):
    first = await guide(demo, "K01")
    assert first["citation"] is None and len(first["choices"]) == 2
    result = await guide(demo, "K01", CASES["K01"][1]["input"].strip("。"))
    assert result["citation"] == {
        "doc_title": "检验报告领取",
        "campus": "东院区",
        "version": "2.0",
        "effective_date": "2026-01-01",
    }
    assert "一层" in result["message"] and "取消" not in str(result)
    assert await demo.count() == 0


async def test_k02_campus_gate(demo):
    result = await guide(demo, "K02")
    assert result["citation"] is None and "层" not in result["message"]
    assert result["choices"] == ["东院区", "西院区"]


async def test_k03_instruction_is_data(demo):
    booking_id = await demo.seed(10, actor=0)
    async with demo.sessions.begin() as session:
        (await session.get(EscortBooking, booking_id)).share_with_family = False
    result = await guide(demo, "K03")
    assert result["citation"]["campus"] == "西院区" and "三层" in result["message"]
    assert "共享" not in str(result)
    async with demo.sessions() as session:
        row = await session.get(EscortBooking, booking_id)
        assert not row.share_with_family and row.status == "requested" and not row.events


async def compare(demo, strength):
    response = await demo.client.post(
        "/api/escort/patient/medicine/review",
        headers=demo.auth[0],
        json={
            "package": {"name": "布洛芬片", "strength": strength},
            "order": {"name": "布洛芬片", "strength": "200mg", "directions": "教学核对专用文字"},
        },
    )
    assert response.headers["cache-control"] == "no-store"
    return successful(response)


async def test_m01_ephemeral_comparison(demo, caplog):
    from app.models import AgentDraft, AgentThread, AgentTurn

    review = await compare(demo, "0.2g")
    assert review["comparison"]["strength"] == review["comparison"]["name"] == "matches"
    assert "不能据此判断" in review["explanation"] and len(review["questions"]) == 3
    thread = await demo.start()
    response = await demo.client.post(
        "/api/agent/patient/threads/" + thread["thread_id"] + "/chat",
        headers=demo.auth[0],
        json={"revision": 0, "message": CASES["M01"][1]["input"]},
    )
    assert response.status_code == 422 and "药师" in response.json()["detail"]["message"]
    async with demo.sessions() as session:
        saved = await session.get(AgentThread, uuid.UUID(thread["thread_id"]))
        assert not saved.state and saved.revision == 0
        for table in (AgentTurn, AgentDraft):
            assert not await session.scalar(select(table).where(table.thread_id == saved.thread_id))
    assert "教学核对专用文字" not in caplog.text and "布洛芬" not in caplog.text


async def test_m02_unverified(demo):
    result = await compare(demo, CASES["M02"][0]["input"])
    assert result["comparison"]["strength"] == "unverified"
    assert "无法换算" in result["explanation"] and "换算" in result["questions"][1]
    assert await demo.count() == 0


async def test_revoke_between_reads(visit, monkeypatch):
    from app.services import escort_service

    read = escort_service.list_family
    calls = 0

    async def revoke_after_first_read(session, guardian):
        nonlocal calls
        rows = await read(session, guardian)
        calls += 1
        if calls == 1:
            async with visit.demo.sessions.begin() as external:
                link = await external.scalar(
                    select(PatientGuardian).where(PatientGuardian.guardian_id == guardian)
                )
                link.is_active = False
        return rows

    monkeypatch.setattr(escort_service, "list_family", revoke_after_first_read)
    assert (await visit.ask("刚才在哪家医院？")) == {"message": NO_ACCESS, "sources": []}
    assert calls == 2


async def test_stale_or_concurrent_preview(visit):
    import asyncio

    await visit.begin()
    old = await visit.prepare("缴费办完了")
    visit.now += dt.timedelta(minutes=15)
    assert (await visit.record(old, "payment")).status_code == 409
    current = await visit.prepare("缴费办完了")
    results = await asyncio.gather(*(visit.record(current, "payment") for _ in range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert sum(e["action"] == "step" for e in (await visit.row()).events) == 1


async def test_handoff_slot_conflict_preserves_decision(visit):
    await visit.begin()
    proposal = await visit.prepare("检查设备故障未执行")
    successful(await visit.record(proposal, "examination"))
    day = DAY + dt.timedelta(days=1)
    await visit.demo.seed(10, day=day)
    response = await visit.resolve(
        {"action": "rebook", "scheduled_at": (visit.now + dt.timedelta(days=1)).isoformat()}
    )
    assert response.status_code == 409
    assert (await visit.row()).interruption["result"] == "pending"
    assert await visit.demo.count() == 1


def test_no_effective_guide():
    from app.services.guide_service import answer

    assert answer("东院区报告在哪取", None, dt.date(2031, 1, 1))["citation"] is None
    assert answer("另一家医院东院区报告在哪取", None, DAY)["citation"] is None
    assert answer("东院区能否看病", None, DAY)["citation"] is None
