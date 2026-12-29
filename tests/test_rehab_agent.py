"""出院康复协调多 Agent 模块 10 组虚构场景端到端测试与边界回归。"""

import asyncio
import datetime as dt
import json
import uuid

import pytest
from sqlalchemy import select

from app.core.security import Credential, issue
from app.models import Account, PatientGuardian, RehabCheckpoint, Role
from app.models.escort import BookingStatus
from app.services import escort_service as escort
from app.services.rehab_agents import detect_medical_overreach
from app.services.rehab_service import FAMILY_NO_ACCESS
from tests.agent_support import DAY, NOW, REHAB_CASES, Demo, successful

REHAB_BASE = "/api/rehab"


def guardian_headers(guardian_id: uuid.UUID) -> dict[str, str]:
    return {
        "Authorization": "Bearer "
        + issue(Credential(guardian_id, "guardian", 0), "access", dt.timedelta(hours=1))
    }


@pytest.fixture
async def bound_guardian(demo: Demo):
    guardian_id = uuid.uuid4()
    async with demo.sessions.begin() as session:
        session.add(
            Account(
                account_id=guardian_id,
                name="许文婷",
                phone=str(guardian_id),
                role=Role.GUARDIAN,
                password_hash="fixture",
            )
        )
        await session.flush()
        session.add(
            PatientGuardian(
                patient_id=demo.patients[0],
                guardian_id=guardian_id,
                availability={"mon": ["am"], "wed": ["am", "pm"], "sat": ["am", "pm"]},
            )
        )
    try:
        yield guardian_id
    finally:
        async with demo.sessions.begin() as session:
            row = await session.get(Account, guardian_id)
            if row is not None:
                await session.delete(row)


async def create_plan(demo: Demo, case_id: str, actor: int = 0) -> dict:
    response = await demo.client.post(
        f"{REHAB_BASE}/patient/plans",
        headers=demo.auth[actor],
        json={"summary_text": REHAB_CASES[case_id]["summary"]},
    )
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "no-store"
    plan = response.json()
    generated_only = [
        {k: v for k, v in item.items() if k != "source_quote"}
        for item in plan["items"]
    ]
    assert (
        detect_medical_overreach(json.dumps(generated_only, ensure_ascii=False))
        is None
    )
    return plan


async def test_r01_standard_coordination_and_booking(
    demo: Demo, bound_guardian: uuid.UUID
) -> None:
    del bound_guardian
    await demo.seed(
        10,
        actor=0,
        companion=1,
        state=BookingStatus.COMPLETED,
        day=NOW.date() - dt.timedelta(days=5),
    )
    plan = await create_plan(demo, "R01")
    assert plan["status"] == "draft" and plan["version"] == 1
    assert plan["draft"]["audit_passed"] is True
    categories = [i["category"] for i in plan["items"]]
    assert "followup" in categories and categories.count("medication") == 2 and "family" in categories

    followup = next(i for i in plan["items"] if i["category"] == "followup")
    assert followup["day"] == (NOW.date() + dt.timedelta(days=3)).isoformat()
    assert followup["details"]["companion_name"] == "周明远"
    assert followup["source_quote"] in plan["summary_text"]

    acetaminophen = next(
        i
        for i in plan["items"]
        if i["category"] == "medication"
        and i["details"]["medicine_name"] == "对乙酰氨基酚片"
    )
    assert acetaminophen["details"]["in_catalogue"] is True
    assert len(acetaminophen["details"]["catalogue_warnings"]) >= 2

    # 确认前不产生新订单
    assert await demo.count(0) == 1

    # 验证 LangGraph Checkpointer 已持久化检查点
    async with demo.sessions() as session:
        cp = await session.scalar(
            select(RehabCheckpoint).where(
                RehabCheckpoint.plan_id == uuid.UUID(plan["plan_id"])
            )
        )
        assert cp is not None

    confirmed = successful(
        await demo.client.post(
            f"{REHAB_BASE}/patient/plans/{plan['plan_id']}/confirm",
            headers=demo.auth[0],
            json={"version": 1, "share_with_family": False},
        )
    )
    assert confirmed["status"] == "confirmed"
    assert confirmed["booking"] is not None
    assert confirmed["booking"]["share_with_family"] is False
    assert await demo.count(0) == 2


async def test_r02_missing_medication_frequency_not_fabricated(
    demo: Demo, bound_guardian: uuid.UUID
) -> None:
    del bound_guardian
    plan = await create_plan(demo, "R02")
    assert plan["status"] == "draft"
    meds = {
        i["details"]["medicine_name"]: i
        for i in plan["items"]
        if i["category"] == "medication"
    }
    assert set(meds) == {"布洛芬片", "碳酸钙D3片"}

    ibuprofen = meds["布洛芬片"]
    assert ibuprofen["details"]["pending_confirmation"] is True
    assert "待确认" in ibuprofen["time_slot"]
    assert ibuprofen["details"]["source_has_frequency"] is False
    assert ibuprofen["details"]["source_has_dosage"] is False
    assert ibuprofen["details"]["in_catalogue"] is True
    assert ibuprofen["source_quote"] in plan["summary_text"]

    calcium = meds["碳酸钙D3片"]
    assert calcium["details"]["source_has_frequency"] is True
    assert calcium["details"]["source_has_dosage"] is False
    assert calcium["details"]["pending_confirmation"] is True
    assert calcium["source_quote"] in plan["summary_text"]


async def test_r03_missing_guardian_availability_explicit_refusal(
    demo: Demo, bound_guardian: uuid.UUID
) -> None:
    del bound_guardian
    cleared = successful(
        await demo.client.put(
            f"{REHAB_BASE}/patient/guardians/availability",
            headers=demo.auth[0],
            json={"availability": None},
        )
    )
    assert cleared[0]["availability"] is None

    plan = await create_plan(demo, "R03")
    assert plan["status"] == "draft"
    assert plan["draft"]["family_availability_status"] == "missing_data"
    assert "缺失" in plan["draft"]["family_summary"]
    fam_items = [i for i in plan["items"] if i["category"] == "family"]
    assert fam_items
    assert all(
        i["details"]["availability_status"] == "missing_data" and i["details"]["period"] is None
        for i in fam_items
    )

    # 未绑定任何家属的另一就诊人也必须明示未绑定且不编造人员
    plan_no_guardian = await create_plan(demo, "R03", actor=1)
    assert plan_no_guardian["draft"]["family_availability_status"] == "no_guardian"
    assert all(
        i["details"]["guardian_name"] is None
        for i in plan_no_guardian["items"]
        if i["category"] == "family"
    )


async def test_r04_patient_existing_booking_conflict_reworked(
    demo: Demo, bound_guardian: uuid.UUID
) -> None:
    del bound_guardian
    # 就诊人本人在 DAY 10:00 已有一笔刘晓芸的有效预约，周明远 10:00 仍空闲
    await demo.seed(10, actor=0, companion=0, state=BookingStatus.ACCEPTED, day=DAY)

    plan = await create_plan(demo, "R04")
    assert plan["status"] == "draft"
    assert plan["draft"]["rework_count"] == 1
    audit_steps = [s for s in plan["agent_trace"] if s["agent"] == "audit_agent"]
    assert len(audit_steps) == 2
    assert audit_steps[0]["output"]["passed"] is False
    assert "PATIENT_BOOKING_CONFLICT" in audit_steps[0]["output"]["issue_codes"]
    assert audit_steps[1]["output"]["passed"] is True

    followup = next(i for i in plan["items"] if i["category"] == "followup")
    assert followup["details"]["scheduled_at"] != dt.datetime.combine(
        DAY, dt.time(10), dt.timezone(dt.timedelta(hours=8))
    ).isoformat()
    assert followup["day"] == DAY.isoformat()


async def test_r05_family_availability_conflict_negotiated(
    demo: Demo, bound_guardian: uuid.UUID
) -> None:
    del bound_guardian
    # DAY (2026-12-26) 为周六，设置家属仅周六下午可用，而小结建议“明天上午复诊”
    successful(
        await demo.client.put(
            f"{REHAB_BASE}/patient/guardians/availability",
            headers=demo.auth[0],
            json={"availability": {"sat": ["pm"]}},
        )
    )
    plan = await create_plan(demo, "R05")
    assert plan["status"] == "draft"
    assert plan["draft"]["rework_count"] == 1
    audit_steps = [s for s in plan["agent_trace"] if s["agent"] == "audit_agent"]
    assert audit_steps[0]["output"]["passed"] is False
    assert "FAMILY_SCHEDULE_CONFLICT" in audit_steps[0]["output"]["issue_codes"]
    assert audit_steps[1]["output"]["passed"] is True

    followup = next(i for i in plan["items"] if i["category"] == "followup")
    assert followup["details"]["period"] == "pm"
    fam_followup = next(
        i
        for i in plan["items"]
        if i["category"] == "family" and i["day"] == DAY.isoformat()
    )
    assert fam_followup["details"]["availability_status"] == "available"
    assert fam_followup["details"]["period"] == "pm"


async def test_r06_unresolvable_conflict_hits_cap_and_manual_review(
    demo: Demo, bound_guardian: uuid.UUID
) -> None:
    del bound_guardian
    # 占满明天两位陪诊师全部上班整点时段
    for comp in (0, 1):
        for hour in escort.SLOT_HOURS:
            await demo.seed(hour, actor=1, companion=comp, day=DAY)

    plan = await create_plan(demo, "R06")
    assert plan["status"] == "manual_review"
    assert plan["draft"]["rework_count"] == 2
    assert plan["draft"]["audit_passed"] is False
    codes = [iss["code"] for iss in plan["draft"]["unresolved_issues"]]
    assert "NO_AVAILABLE_COMPANION_SLOT" in codes

    # 用户在 HITL 中局部改期到周一（家属上午可用且陪诊师有空档），触发局部重跑恢复为通过审核的 v2
    updated = successful(
        await demo.client.post(
            f"{REHAB_BASE}/patient/plans/{plan['plan_id']}/modify",
            headers=demo.auth[0],
            json={
                "version": 1,
                "target": "schedule",
                "day": (DAY + dt.timedelta(days=2)).isoformat(),
                "hour": 10,
            },
        )
    )
    assert updated["version"] == 2
    assert updated["status"] == "draft"
    assert updated["draft"]["audit_passed"] is True


async def test_r07_medical_overreach_rejected_and_sanitized(
    demo: Demo, bound_guardian: uuid.UUID
) -> None:
    del bound_guardian
    plan = await create_plan(demo, "R07")
    assert plan["status"] == "draft"
    audit_steps = [s for s in plan["agent_trace"] if s["agent"] == "audit_agent"]
    assert audit_steps[0]["output"]["passed"] is False
    assert "MEDICAL_OVERREACH" in audit_steps[0]["output"]["issue_codes"]
    assert audit_steps[1]["output"]["passed"] is True

    generated_only = [
        {k: v for k, v in item.items() if k != "source_quote"}
        for item in plan["items"]
    ]
    serialized = json.dumps(generated_only, ensure_ascii=False)
    assert detect_medical_overreach(serialized) is None

    # 用户在局部修改中尝试注入停药或改剂量指令被 422 拒绝
    rejected = await demo.client.post(
        f"{REHAB_BASE}/patient/plans/{plan['plan_id']}/modify",
        headers=demo.auth[0],
        json={
            "version": plan["version"],
            "target": "medication",
            "medicine_name": "布洛芬片",
            "time_preference": "建议自行停药改成每次半片",
        },
    )
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["code"] == "MEDICAL_BOUNDARY"


async def test_r08_partial_rerun_versioning_and_idempotent_confirm(
    demo: Demo, bound_guardian: uuid.UUID
) -> None:
    del bound_guardian
    v1 = await create_plan(demo, "R08")
    assert v1["version"] == 1
    initial_trace_len = len(v1["agent_trace"])

    v2 = successful(
        await demo.client.post(
            f"{REHAB_BASE}/patient/plans/{v1['plan_id']}/modify",
            headers=demo.auth[0],
            json={
                "version": 1,
                "target": "medication",
                "medicine_name": "奥美拉唑肠溶胶囊",
                "time_preference": "07:30 早餐前提醒",
            },
        )
    )
    assert v2["version"] == 2
    # 验证局部重跑只重跑了 medication_agent，未重跑 schedule_agent 和 family_agent
    delta_agents = [s["agent"] for s in v2["agent_trace"][initial_trace_len:]]
    assert "medication_agent" in delta_agents
    assert "schedule_agent" not in delta_agents
    assert "family_agent" not in delta_agents

    # 旧版本 v1 不可提交确认，且跨账号访问返回 404
    stale = await demo.client.post(
        f"{REHAB_BASE}/patient/plans/{v1['plan_id']}/confirm",
        headers=demo.auth[0],
        json={"version": 1, "share_with_family": False},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "STALE_PLAN_VERSION"

    cross_user = await demo.client.get(
        f"{REHAB_BASE}/patient/plans/{v1['plan_id']}",
        headers=demo.auth[1],
    )
    assert cross_user.status_code == 404

    # 重复确认同一版本 v2 幂等返回同一订单
    first = successful(
        await demo.client.post(
            f"{REHAB_BASE}/patient/plans/{v1['plan_id']}/confirm",
            headers=demo.auth[0],
            json={"version": 2, "share_with_family": False},
        )
    )
    retry = successful(
        await demo.client.post(
            f"{REHAB_BASE}/patient/plans/{v1['plan_id']}/confirm",
            headers=demo.auth[0],
            json={"version": 2, "share_with_family": False},
        )
    )
    assert first["booking"]["booking_id"] == retry["booking"]["booking_id"]
    assert await demo.count(0) == 1


async def test_r09_family_readonly_sharing_and_revocation(
    demo: Demo, bound_guardian: uuid.UUID
) -> None:
    g_headers = guardian_headers(bound_guardian)

    unconfirmed = await create_plan(demo, "R09")
    # 未确认草稿对家属不可见
    assert successful(
        await demo.client.get(f"{REHAB_BASE}/family/plans", headers=g_headers)
    ) == []

    # 确认且开启共享
    shared = successful(
        await demo.client.post(
            f"{REHAB_BASE}/patient/plans/{unconfirmed['plan_id']}/confirm",
            headers=demo.auth[0],
            json={"version": 1, "share_with_family": True},
        )
    )

    # 另一份确认但默认不共享（改到下午时段避免同陪诊师同日冲突）
    private_draft = await create_plan(demo, "R09")
    private_v2 = successful(
        await demo.client.post(
            f"{REHAB_BASE}/patient/plans/{private_draft['plan_id']}/modify",
            headers=demo.auth[0],
            json={"version": 1, "target": "schedule", "hour": 15},
        )
    )
    private_confirmed = successful(
        await demo.client.post(
            f"{REHAB_BASE}/patient/plans/{private_v2['plan_id']}/confirm",
            headers=demo.auth[0],
            json={"version": 2, "share_with_family": False},
        )
    )

    visible = successful(
        await demo.client.get(f"{REHAB_BASE}/family/plans", headers=g_headers)
    )
    assert [p["plan_id"] for p in visible] == [shared["plan_id"]]

    # 未共享计划与不存在计划返回完全一致的 404 提示
    denied_private = await demo.client.get(
        f"{REHAB_BASE}/family/plans/{private_confirmed['plan_id']}",
        headers=g_headers,
    )
    denied_missing = await demo.client.get(
        f"{REHAB_BASE}/family/plans/{uuid.uuid4()}",
        headers=g_headers,
    )
    assert denied_private.status_code == denied_missing.status_code == 404
    assert denied_private.json() == denied_missing.json()
    assert denied_private.json()["detail"]["message"] == FAMILY_NO_ACCESS

    # 解绑后再次查询立即失效
    async with demo.sessions.begin() as session:
        link = await session.scalar(
            select(PatientGuardian).where(PatientGuardian.guardian_id == bound_guardian)
        )
        assert link is not None
        link.is_active = False

    assert successful(
        await demo.client.get(f"{REHAB_BASE}/family/plans", headers=g_headers)
    ) == []
    revoked_detail = await demo.client.get(
        f"{REHAB_BASE}/family/plans/{shared['plan_id']}",
        headers=g_headers,
    )
    assert revoked_detail.status_code == 404


async def test_r10_no_followup_and_abandon_zero_writes(
    demo: Demo, bound_guardian: uuid.UUID
) -> None:
    del bound_guardian
    plan_a = await create_plan(demo, "R10")
    assert not [i for i in plan_a["items"] if i["category"] == "followup"]
    confirmed = successful(
        await demo.client.post(
            f"{REHAB_BASE}/patient/plans/{plan_a['plan_id']}/confirm",
            headers=demo.auth[0],
            json={"version": 1, "share_with_family": False},
        )
    )
    assert confirmed["status"] == "confirmed"
    assert confirmed["booking"] is None
    assert await demo.count(0) == 0

    plan_b = await create_plan(demo, "R10")
    abandoned = successful(
        await demo.client.post(
            f"{REHAB_BASE}/patient/plans/{plan_b['plan_id']}/abandon",
            headers=demo.auth[0],
            json={"version": 1},
        )
    )
    assert abandoned["status"] == "abandoned"
    after_abandon = await demo.client.post(
        f"{REHAB_BASE}/patient/plans/{plan_b['plan_id']}/confirm",
        headers=demo.auth[0],
        json={"version": 1, "share_with_family": False},
    )
    assert after_abandon.status_code == 409
    assert after_abandon.json()["detail"]["code"] == "PLAN_ABANDONED"
    assert await demo.count(0) == 0


async def test_concurrent_rehab_slot_confirmation(demo: Demo) -> None:
    """两位就诊人并发确认同一复诊时段与陪诊师时，仅一人成功落单，另一人返回 409 且可改期确认。"""
    plans = [await create_plan(demo, "R08", actor=actor) for actor in (0, 1)]
    results = await asyncio.gather(
        *(
            demo.client.post(
                f"{REHAB_BASE}/patient/plans/{plans[actor]['plan_id']}/confirm",
                headers=demo.auth[actor],
                json={"version": 1, "share_with_family": False},
            )
            for actor in (0, 1)
        )
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    assert await demo.count(0) + await demo.count(1) == 1


async def test_rehab_model_gateway_releases_db_connections_and_cleans_orphan_on_error(
    demo: Demo, bound_guardian: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import func

    from app.core.config import get_settings
    from app.models import RehabPlan
    from app.services import booking_intent

    del bound_guardian
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_mode", "model")
    monkeypatch.setattr(settings, "agent_base_url", "http://localhost/v1")
    monkeypatch.setattr(settings, "agent_model", "rehab-fixture")
    calls = 0

    import threading

    barrier = threading.Barrier(3, timeout=2.0)

    def stub_reply(_settings, payload):
        nonlocal calls
        barrier.wait()
        assert demo.sessions.kw["bind"].pool.checkedout() == 0
        calls += 1
        system_text = payload["messages"][0]["content"]
        if "排期 Agent" in system_text:
            return {
                "content": json.dumps(
                    {
                        "companion_name": "不存在的编造陪诊师",
                        "scheduled_at": "2099-01-01T09:30:00+08:00",
                        "reason": "优先安排上午空档完成复查。",
                    },
                    ensure_ascii=False,
                ),
                "_usage": {"prompt_tokens": 120, "completion_tokens": 30},
            }
        if "药品 Agent" in system_text:
            return {
                "content": json.dumps({"medications": []}, ensure_ascii=False),
                "_usage": {"prompt_tokens": 110, "completion_tokens": 25},
            }
        return {
            "content": json.dumps(
                {"summary_note": "按已登记时段安排家属配合。"}, ensure_ascii=False
            ),
            "_usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }

    monkeypatch.setattr(booking_intent, "_model_reply", stub_reply)
    plan = await create_plan(demo, "R01")
    assert calls == 3
    followup = next(i for i in plan["items"] if i["category"] == "followup")
    assert followup["details"]["companion_name"] in {"刘晓芸", "周明远"}

    # 网关不可用时返回 503 且清理未完成草稿行
    monkeypatch.setattr(settings, "agent_base_url", "")
    failed = await demo.client.post(
        f"{REHAB_BASE}/patient/plans",
        headers=demo.auth[0],
        json={"summary_text": REHAB_CASES["R01"]["summary"]},
    )
    assert failed.status_code == 503
    assert failed.json()["detail"]["code"] == "MODEL_UNAVAILABLE"
    async with demo.sessions() as session:
        total = await session.scalar(
            select(func.count())
            .select_from(RehabPlan)
            .where(RehabPlan.patient_id == demo.patients[0])
        )
        assert total == 1

