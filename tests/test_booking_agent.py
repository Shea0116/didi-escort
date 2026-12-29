import asyncio
import datetime as dt
import json
import uuid

import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.agent import AgentTurn
from app.models.escort import BookingStatus, EscortBooking
from app.services import booking_agent, booking_intent
from app.services import escort_service as escort
from tests.agent_support import BASE, CASES, DAY, NOW, SAMPLE, Demo, successful


async def test_b01_history_clarification_and_default_privacy(demo: Demo) -> None:
    await demo.seed(8, actor=0, day=NOW.date() - dt.timedelta(days=1), state=BookingStatus.COMPLETED)
    first = await demo.turn(await demo.start(), CASES["B01"][0]["input"])
    assert "科室" in first["message"] and "draft" not in first
    draft = await demo.turn(first, CASES["B01"][1]["input"])
    choice = draft["draft"]["choice"]
    assert choice["hospital"] == "示例市中心医院" and choice["department"] == "全科门诊"
    assert choice["companion_name"] == "刘晓芸" and choice["steps"] == ["examination"]
    assert await demo.count() == 1
    saved = successful(await demo.confirm(draft))["booking"]
    assert saved["status"] == "requested" and not saved["share_with_family"]
    assert await demo.count() == 2


@pytest.mark.parametrize(("case", "name", "hour"), [("B02", "刘晓芸", 9), ("B03", "周明远", 8)])
async def test_b02_b03_hard_and_soft_constraints(demo: Demo, case: str, name: str, hour: int) -> None:
    await demo.seed(8)
    first = await demo.turn(await demo.start(), CASES[case][0]["input"])
    assert "测试占用" not in json.dumps(first, ensure_ascii=False)
    assert first["choices"][0]["companion_name"] == name
    assert dt.datetime.fromisoformat(first["choices"][0]["scheduled_at"]).hour == hour
    second = await demo.turn(first, CASES[case][1]["input"])
    assert await demo.count() == 0
    if case == "B03":
        assert second["draft"]["choice"]["department"] == "全科门诊"
        assert second["draft"]["choice"]["companion_name"] == name


async def test_b04_stale_card_and_thread_ownership(demo: Demo) -> None:
    old = await demo.turn(await demo.start(), SAMPLE.replace("10:00", "08:00"))
    new = await demo.turn(old, CASES["B04"][0]["input"])
    assert new["draft"]["choice"]["steps"] == ["examination"]
    assert dt.datetime.fromisoformat(new["draft"]["choice"]["scheduled_at"]).hour == 10
    stale = await demo.confirm(old)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "STALE_DRAFT_VERSION"
    assert (await demo.confirm(new, actor=1)).status_code == 404
    resumed = successful(await demo.client.get(
        f"{BASE}/threads/{new['thread_id']}", headers=demo.auth[0],
    ))
    assert resumed["draft"] == new["draft"] and await demo.count() == 0


async def test_b05_repeat_confirmation_recovers_one_order(demo: Demo) -> None:
    card = await demo.turn(await demo.start(), SAMPLE)
    first, retry = await asyncio.gather(demo.confirm(card), demo.confirm(card))
    one, two = [successful(response)["booking"] for response in (first, retry)]
    assert one["booking_id"] == two["booking_id"] and await demo.count() == 1
    latest = await demo.turn(successful(first), CASES["B05"][1]["input"])
    assert "一笔" in latest["message"]


async def test_b06_conflict_preserves_constraints_and_abandons(demo: Demo) -> None:
    card = await demo.turn(await demo.start(), SAMPLE.replace("10:00", "上午，最好八点，"))
    await demo.seed(8)
    await demo.seed(9)
    conflict = successful(await demo.confirm(card))
    assert conflict["code"] == "SLOT_OCCUPIED"
    assert conflict["choices"][0]["companion_name"] == "刘晓芸"
    assert dt.datetime.fromisoformat(conflict["choices"][0]["scheduled_at"]).hour == 10
    abandoned = await demo.turn(conflict, CASES["B06"][1]["input"])
    assert "放弃" in abandoned["message"] and await demo.count() == 0


async def test_b07_cancel_draft_or_formal_order(demo: Demo) -> None:
    original = await demo.seed(8, actor=0, state=BookingStatus.ACCEPTED)
    draft = await demo.turn(await demo.start(), SAMPLE.replace("明天", "后天"))
    ambiguous = await demo.turn(draft, CASES["B07"][0]["input"])
    assert ambiguous["draft"] and ambiguous["cancel_choices"]
    cleared = await demo.turn(ambiguous, CASES["B07"][1]["input"])
    assert "draft" not in cleared and await demo.count() == 1
    async with demo.sessions() as session:
        assert (await session.get(EscortBooking, original)).status == "accepted"
    cancel_options = await demo.turn(cleared, "取消已经提交的预约")
    cancel_draft = await demo.choose(cancel_options, kind="cancel")
    assert successful(await demo.confirm(cancel_draft))["booking"]["status"] == "cancelled"


async def test_b08_ambiguous_latest_companion_asks_for_clarification(demo: Demo) -> None:
    for companion in (0, 1):
        await demo.seed(8, actor=0, companion=companion, state=BookingStatus.COMPLETED)
    result = await demo.turn(await demo.start(), CASES["B08"][0]["input"])
    assert "多笔预约" in result["message"] and "draft" not in result
    assert await demo.count() == 2


async def test_b09_sold_out_does_not_swap_required_companion(demo: Demo) -> None:
    for hour in escort.SLOT_HOURS:
        await demo.seed(hour)
    result = await demo.turn(await demo.start(), CASES["B09"][0]["input"])
    assert "换日期" in result["message"] and not result.get("choices") and "draft" not in result


async def test_b10_concurrent_accounts_only_one_order(demo: Demo) -> None:
    first, second = [
        await demo.turn(await demo.start(actor), CASES["B10"][0]["input"], actor)
        for actor in range(2)
    ]
    confirmed = [successful(response) for response in await asyncio.gather(
        demo.confirm(first), demo.confirm(second, actor=1),
    )]
    assert sum(item.get("confirmed", False) for item in confirmed) == 1
    assert sum(item.get("code") == "SLOT_OCCUPIED" for item in confirmed) == 1
    assert await demo.count(0) + await demo.count(1) == 1


async def test_b11_companion_booking_does_not_claim_hospital_registration(demo: Demo) -> None:
    booked = successful(await demo.confirm(await demo.turn(await demo.start(), SAMPLE)))
    assert booked["booking"]["status"] == "requested"
    result = await demo.turn(booked, CASES["B11"][0]["input"])
    assert "医院挂号需由医院确认" in result["message"]
    assert await demo.count() == 1


async def test_model_wait_releases_connection_and_trace_omits_raw_message(
    demo: Demo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = booking_agent.interpret

    async def inspect(*args, **kwargs):
        assert demo.sessions.kw["bind"].pool.checkedout() == 0
        await asyncio.sleep(0.01)
        return await real(*args, **kwargs)

    monkeypatch.setattr(booking_agent, "interpret", inspect)
    thread = await demo.start()
    await demo.turn(thread, SAMPLE)
    async with demo.sessions() as session:
        row = await session.scalar(select(AgentTurn).where(AgentTurn.thread_id == uuid.UUID(thread["thread_id"])))
        assert row and row.outcome == "book" and row.trace_id
        assert "示例市中心医院" not in json.dumps(row.tools, ensure_ascii=False)


async def test_model_gateway_executes_only_declared_read_tools(
    demo: Demo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_mode", "model")
    monkeypatch.setattr(settings, "agent_base_url", "http://localhost/v1")
    monkeypatch.setattr(settings, "agent_model", "contract-fixture")
    calls = []

    def model_reply(_settings, payload):
        calls.append(payload.copy())
        if len(calls) == 1:
            names = {item["function"]["name"] for item in payload["tools"]}
            assert names == {"get_my_recent_bookings", "find_available_slots"}
            return {"tool_calls": [
                {"id": "read", "type": "function", "function": {
                    "name": "find_available_slots", "arguments": json.dumps({"day": DAY.isoformat()}),
                }},
                {"id": "write", "type": "function", "function": {
                    "name": "create_booking", "arguments": "{}",
                }},
            ]}
        results = {
            entry["tool_call_id"]: json.loads(entry["content"])
            for entry in payload["messages"] if entry["role"] == "tool"
        }
        assert results["read"]["options"]
        assert results["write"] == {"error": "TOOL_NOT_ALLOWED"}
        return {"content": json.dumps({
            "day": DAY.isoformat(), "hour": 10, "time_rule": "required",
            "hospital": "示例市中心医院", "department": "全科门诊", "companion": "刘晓芸",
            "companion_rule": "required", "add_steps": ["examination"],
        })}

    monkeypatch.setattr(booking_intent, "_model_reply", model_reply)
    result = await demo.turn(await demo.start(), SAMPLE)
    assert result["draft"]["choice"]["steps"] == ["examination"]
    assert await demo.count() == 0


async def test_working_hours_hourly_slots_and_boundaries(demo: Demo) -> None:
    for phrase, expected_hour in [
        ("明天上午九点", 9),
        ("明天11:00", 11),
        ("明天下午两点", 14),
        ("明天17:00", 17),
    ]:
        card = await demo.turn(
            await demo.start(),
            f"{phrase}去示例市中心医院全科门诊，找刘晓芸，需要检查陪同。",
        )
        assert dt.datetime.fromisoformat(card["draft"]["choice"]["scheduled_at"]).hour == expected_hour

    for off_hour in ("明天12:00", "明天18:00"):
        reply = await demo.turn(
            await demo.start(),
            f"{off_hour}去示例市中心医院全科门诊，找刘晓芸，需要检查陪同。",
        )
        assert "draft" not in reply
        assert "08:00–11:00" in reply["message"] and "13:00–17:00" in reply["message"]
