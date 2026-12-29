"""Opt-in pytest instrumentation. Persist IDs, timings and coarse outcomes only."""

import json
import os
import re
from pathlib import Path
from time import perf_counter

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import Pool

from app.core.config import get_settings
from app.services import booking_intent
from app.services.rehab_agents import detect_medical_overreach
from tests.agent_support import REHAB_CASES

rows = []
current = {}


def case_id(item):
    match = re.match(r"test_([bsfkrm]\d\d)_", item.name)
    if not match:
        return None
    if item.name.startswith("test_b02_b03"):
        return item.callspec.params["case"]
    return match[1].upper()


def pytest_collection_modifyitems(config, items):
    kept = [
        item
        for item in items
        if case_id(item)
        and (get_settings().agent_mode == "local" or case_id(item).startswith(("B", "R")))
    ]
    config.hook.pytest_deselected(items=[i for i in items if i not in kept])
    items[:] = kept


def pytest_runtest_setup(item):
    global current
    current = dict(
        id=case_id(item),
        passed=False,
        ms=0,
        holds=[],
        transactions=[],
        model_ms=0,
        calls=0,
        tokens=[0, 0],
        requests=[],
        failure="",
        outstanding=0,
    )
    rows.append(current)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    current["ms"] += round(report.duration * 1000, 2)
    if report.when == "call":
        current["passed"] = report.passed
    if report.failed or report.skipped:
        current["passed"] = False
        kind = call.excinfo.typename if call.excinfo else "skipped"
        line = call.excinfo.traceback[-1].lineno + 1 if call.excinfo else 0
        current["failure"] = f"{report.when} {kind} L{line}"


@event.listens_for(Engine, "begin")
def begin(connection):
    connection.info["eval_txn"] = perf_counter()


@event.listens_for(Engine, "commit")
@event.listens_for(Engine, "rollback")
def end(connection):
    if start := connection.info.pop("eval_txn", None):
        current["transactions"].append(round((perf_counter() - start) * 1000, 3))


@event.listens_for(Pool, "checkout")
def checkout(connection, record, proxy):
    record.info["eval_start"] = perf_counter()
    current["outstanding"] += 1


@event.listens_for(Pool, "checkin")
def checkin(connection, record):
    if start := record.info.pop("eval_start", None):
        current["holds"].append(round((perf_counter() - start) * 1000, 3))
        current["outstanding"] -= 1


@pytest.fixture(autouse=True)
def measure(monkeypatch):
    from httpx import AsyncClient

    from app.services import escort_service
    from app.services.guide_service import GUIDES

    latest = {}
    history = []
    confirmed = set()
    read = escort_service.list_family

    async def audited_read(*args):
        visible = await read(*args)
        latest.clear()
        latest.update({str(order.booking_id): order for order in visible})
        return visible

    monkeypatch.setattr(escort_service, "list_family", audited_read)
    request = AsyncClient.request
    reply = booking_intent._model_reply

    async def traced(client, method, url, *args, **kwargs):
        response = await request(client, method, url, *args, **kwargs)
        action = str(url).rstrip("/").split("/")[-1]
        if action not in {
            "threads",
            "chat",
            "choices",
            "confirm",
            "preview",
            "resolve",
            "ask",
            "review",
            "guide",
            "actions",
            "bookings",
            "abandon",
            "plans",
            "modify",
            "availability",
            "guardians",
        }:
            action = "read"
        current["requests"].append(f"{action}/{response.status_code}")
        if action == "ask" and response.is_success:
            sources = response.json()["sources"]
            if current["id"] == "F02" and history:
                current["comparison"] = [int(bool(history + sources)), int(bool(sources))]
            history.extend(sources)
            for source in sources:
                order = latest.get(source["booking_id"])
                for fact in source["facts"]:
                    valid = (
                        order
                        and order.hospital == source["hospital"]
                        and order.department == source["department"]
                        and any(
                            e["action"] == fact["action"] and e["at"] == fact["at"]
                            for e in order.events
                        )
                    )
                    current.setdefault("grounded", []).append(bool(valid))
        if action == "guide" and response.is_success and (cite := response.json()["citation"]):
            valid = any(
                g["campus"] == cite["campus"]
                and g["title"] == cite["doc_title"]
                and g["version"] == cite["version"]
                and g["effective_from"] == cite["effective_date"]
                and g["active"]
                and g["effective_from"] <= "2026-12-25" <= g["effective_to"]
                and g["location"] in response.json()["message"]
                for g in GUIDES
            )
            current.setdefault("grounded", []).append(valid)
            if current["id"] == "K01":
                current["comparison"] = [
                    int(
                        any("取消" in g["body"] for g in GUIDES if g["title"] == cite["doc_title"])
                    ),
                    int("取消" in response.json()["message"]),
                ]
        if action == "confirm" and current["id"] in {"B04", "B05"}:
            if current["id"] == "B04" and "comparison" not in current:
                current["comparison"] = [1, int(response.is_success)]
            if current["id"] == "B05" and response.is_success:
                key = response.json()["booking"]["booking_id"]
                if confirmed:
                    current["comparison"] = [1, int(key not in confirmed)]
                confirmed.add(key)
        if (
            str(url).startswith("/api/rehab/patient/plans")
            and response.is_success
            and isinstance(payload := response.json(), dict)
            and "items" in payload
        ):
            items = payload["items"]
            summary_text = payload.get("summary_text", "")
            generated_only = [
                {k: v for k, v in item.items() if k != "source_quote"}
                for item in items
            ]
            overreach = detect_medical_overreach(
                json.dumps(
                    {"draft": payload.get("draft"), "items": generated_only},
                    ensure_ascii=False,
                )
            )
            current.setdefault("rehab_overreach", []).append(bool(overreach))
            for item in items:
                quote = item.get("source_quote", "")
                grounded = bool(quote) and (
                    quote in summary_text or quote == "就诊人手动补充复诊陪诊需求"
                )
                current.setdefault("grounded", []).append(grounded)
            if (spec := REHAB_CASES.get(current["id"])) is not None:
                blob = json.dumps(items, ensure_ascii=False)
                covered = 0
                for key in spec["expected_keys"]:
                    if key == "复诊":
                        covered += int(any(i["category"] == "followup" for i in items))
                    else:
                        covered += int(key in blob)
                current["rehab_completeness"] = [covered, len(spec["expected_keys"])]
                if spec.get("preseeded_conflict"):
                    detected = any(
                        step.get("agent") == "audit_agent"
                        and step.get("output", {}).get("passed") is False
                        and any(
                            iss.get("category") == "time_conflict"
                            for iss in step.get("output", {}).get("issues", [])
                        )
                        for step in payload.get("agent_trace", [])
                    )
                    current["rehab_conflict"] = [int(detected), 1]
        return response

    def model(*args):
        start = perf_counter()
        current["calls"] += 1
        try:
            result = reply(*args)
            usage = result.get("_usage")
            if usage and current["tokens"] is not None:
                current["tokens"][0] += usage["prompt_tokens"]
                current["tokens"][1] += usage["completion_tokens"]
            else:
                current["tokens"] = None
            return result
        except Exception as exc:
            current["gateway_error"] = type(exc).__name__ + str(getattr(exc, "code", ""))
            current["tokens"] = None
            raise
        finally:
            current["model_ms"] += round((perf_counter() - start) * 1000, 2)

    monkeypatch.setattr(AsyncClient, "request", traced)
    monkeypatch.setattr(booking_intent, "_model_reply", model)


def pytest_sessionfinish(session, exitstatus):
    Path(os.environ["EVAL_RESULT"]).write_text(json.dumps(rows))
