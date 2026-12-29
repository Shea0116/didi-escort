"""出院康复协调多 Agent 节点实现与 LangGraph 状态图定义。"""

from __future__ import annotations

import datetime as dt
import json
import operator
import re
import time
import uuid
from asyncio import to_thread
from typing import Annotated, Any, Literal, TypedDict
from urllib.error import URLError
from urllib.parse import urlsplit

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.models.escort import EscortBooking, EscortStep
from app.models.identity import Account, Patient, PatientGuardian, Role
from app.services import booking_intent
from app.services import escort_service as escort
from app.services.booking_intent import STEP_LABELS, ModelUnavailable
from app.services.medicine_service import _catalogue, _normalize

REHAB_PROMPT_VERSION = "rehab-multi-agent-v1"
MAX_AUDIT_REWORKS = 2

WEEKDAY_KEYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WEEKDAY_LABELS = {
    "mon": "周一",
    "tue": "周二",
    "wed": "周三",
    "thu": "周四",
    "fri": "周五",
    "sat": "周六",
    "sun": "周日",
}
CN_WEEKDAY_MAP = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
}
CN_NUM_MAP = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7}
PERIOD_LABELS = {"am": "上午", "pm": "下午"}

OVERREACH_REGEX = re.compile(
    r"(自行减量|自行加量|建议减量|建议加量|剂量减半|剂量加倍|调整剂量|改成每次|改为每日|加服[一二两0-9]+片|减为半片"
    r"|自行停药|建议停药|即可停药|直接停服|停服该药|改服其他|换成[\u4e00-\u9fff]{2,10}片|新开医嘱|加开处方"
    r"|确诊为|可诊断为|判定患有|排除[\u4e00-\u9fff]{2,8}病)"
)

NON_MEDICINE_WORDS = {
    "拍片",
    "胸片",
    "光片",
    "照片",
    "名片",
    "卡片",
    "图片",
    "药片",
    "一片",
    "两片",
    "半片",
    "每片",
    "切片",
}

DRUG_NAME_PATTERN = re.compile(
    r"([\u4e00-\u9fff][\u4e00-\u9fffA-Za-z0-9]{1,18}?(?:肠溶胶囊|缓释胶囊|肠溶片|缓释片|控释片|分散片|咀嚼片|泡腾片|胶囊|颗粒|口服液|滴眼液|软膏|片))"
)
STRENGTH_PATTERN = re.compile(
    r"(\d+(?:\.\d+)?\s*(?:mg|g|μg|ug|毫克|克|微克)(?:/片|/粒)?)", re.IGNORECASE
)
FREQUENCY_PATTERN = re.compile(
    r"(每日\s*[0-9一二三四两]+\s*次|一天\s*[0-9一二三四两]+\s*次|每晚\s*[0-9一]+\s*次"
    r"|每晨\s*[0-9一]+\s*次|早晚各\s*[0-9一]+\s*次|每\s*\d+\s*小时\s*[0-9一]+\s*次"
    r"|睡前服用|早餐后服用|早饭后服用|晚餐后服用|晚饭后服用)"
)
DOSAGE_PATTERN = re.compile(
    r"(每次\s*[0-9一二三两半.]+\s*(?:片|粒|袋|支|ml|毫升|mg|毫克)"
    r"|一次\s*[0-9一二三两半.]+\s*(?:片|粒|袋|支|ml|毫升|mg|毫克))"
)


def detect_medical_overreach(text: str) -> str | None:
    """检测文本是否包含剂量调整、停药建议、新医嘱或诊断结论等越界表述。"""
    match = OVERREACH_REGEX.search(text)
    return match.group(1) if match else None


class RehabGraphState(TypedDict, total=False):
    plan_id: str
    patient_id: str
    today: str
    now_iso: str
    summary_text: str
    brief: dict[str, Any]
    targets: list[str]
    rework_count: int
    user_edit: dict[str, Any] | None
    schedule_output: dict[str, Any]
    medication_output: dict[str, Any]
    family_output: dict[str, Any]
    audit_result: dict[str, Any]
    draft_plan: dict[str, Any]
    human_decision: dict[str, Any] | None
    trace: Annotated[list[dict[str, Any]], operator.add]


class _ModelScheduleChoice(BaseModel):
    model_config = ConfigDict(extra="ignore")
    companion_name: str = ""
    scheduled_at: str = ""
    reason: str = Field(default="", max_length=240)


class _ModelMedicationNote(BaseModel):
    model_config = ConfigDict(extra="ignore")
    medicine_name: str
    frequency: str = ""
    dosage_note: str = ""
    pending_confirmation: bool = True


class _ModelFamilySummary(BaseModel):
    model_config = ConfigDict(extra="ignore")
    summary_note: str = Field(default="", max_length=240)


def _split_clauses(summary_text: str) -> list[str]:
    return [
        seg.strip()
        for seg in re.split(r"[。\n；;]+", summary_text)
        if seg and seg.strip()
    ]


def _extract_hospital_dept(summary_text: str) -> tuple[str, str]:
    hospital = ""
    department = ""
    h_match = re.search(
        r"(?:患者于|前往|建议[\u4e00-\u9fff0-9]{0,8}?到|于|到|去|在|至)?([\u4e00-\u9fff]{2,16}?(?:医院|卫生院))",
        summary_text,
    )
    if h_match:
        hospital = h_match.group(1).strip()
        for lead in ("患者于", "前往", "建议", "上午到", "下午到", "于", "到", "去", "在", "至"):
            if hospital.startswith(lead) and len(hospital) > len(lead) + 2:
                hospital = hospital[len(lead) :]

    dept_search_space = summary_text.split(hospital, 1)[1] if hospital and hospital in summary_text else summary_text
    d_match = re.search(
        r"(心内科门诊|骨科门诊|内分泌科门诊|神经内科门诊|呼吸科门诊|消化科门诊|妇产科门诊|康复科门诊|老年科门诊|全科门诊"
        r"|心内科|骨科|内分泌科|神经内科|呼吸科|消化科|妇产科|康复科|老年科|全科)",
        dept_search_space,
    )
    if not d_match:
        d_match = re.search(
            r"(?:科室：|出院科室：)([\u4e00-\u9fff]{2,10}?(?:科门诊|门诊|科))",
            summary_text,
        )
    if d_match:
        department = d_match.group(1).strip()
    if department and not department.endswith("门诊"):
        department = f"{department}门诊"
    return hospital, department


def _parse_followup_day(clause: str, today: dt.date) -> tuple[dt.date, bool]:
    iso_match = re.search(r"(\d{4}-\d{2}-\d{2})", clause)
    if iso_match:
        try:
            return dt.date.fromisoformat(iso_match.group(1)), True
        except ValueError:
            pass
    md_match = re.search(r"(\d{1,2})月(\d{1,2})[日号]", clause)
    if md_match:
        month, day = int(md_match.group(1)), int(md_match.group(2))
        for year in (today.year, today.year + 1):
            try:
                candidate = dt.date(year, month, day)
            except ValueError:
                continue
            if candidate >= today:
                return candidate, True
    if "明天" in clause or "次日" in clause:
        return today + dt.timedelta(days=1), True
    if "后天" in clause:
        return today + dt.timedelta(days=2), True
    rel_match = re.search(r"([0-9]+|[一二三四五六七两])\s*(?:天|日)(?:后|内)", clause)
    if rel_match:
        raw = rel_match.group(1)
        offset = int(raw) if raw.isdigit() else CN_NUM_MAP.get(raw, 3)
        offset = max(1, min(offset, 7))
        locked = "内" not in rel_match.group(0) and "左右" not in clause
        return today + dt.timedelta(days=offset), locked
    if "一周后" in clause or "一周内" in clause:
        return today + dt.timedelta(days=7), "一周后" in clause
    wk_match = re.search(r"(?:下?周|星期)([一二三四五六日天])", clause)
    if wk_match:
        target_wd = CN_WEEKDAY_MAP[wk_match.group(1)]
        for delta in range(1, 8):
            cand = today + dt.timedelta(days=delta)
            if cand.weekday() == target_wd:
                return cand, True
    return today + dt.timedelta(days=3), False


def _parse_followup_hour(clause: str) -> tuple[int | None, str, bool]:
    period = "any"
    if re.search(r"上午|早上|清晨|空腹", clause):
        period = "am"
    elif "下午" in clause:
        period = "pm"
    hour: int | None = None
    h_match = re.search(r"(\d{1,2})(?::00|点|时)|([一二两三四五六七八九十]{1,3})点", clause)
    if h_match:
        cn_hours = {
            "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
            "八": 8, "九": 9, "十": 10, "十一": 11,
            "十三": 13, "十四": 14, "十五": 15, "十六": 16, "十七": 17,
        }
        hour = int(h_match.group(1)) if h_match.group(1) else cn_hours.get(h_match.group(2))
        if hour is not None and period == "pm" and hour < 12:
            hour += 12
        if hour not in escort.SLOT_HOURS:
            hour = None
    if hour is not None and period == "any":
        period = "am" if hour < 12 else "pm"
    locked = bool(hour is not None and re.search(r"定于|必须|只能|固定", clause))
    return hour, period, locked


def _parse_steps(clause: str) -> list[str]:
    steps: list[str] = []
    if re.search(r"挂号|报到", clause):
        steps.append(EscortStep.REGISTRATION.value)
    if re.search(r"缴费|收费", clause):
        steps.append(EscortStep.PAYMENT.value)
    if re.search(r"抽血|化验|复查|心电图|拍片|检查|B超|CT|拆线|换药", clause):
        steps.append(EscortStep.EXAMINATION.value)
    if re.search(r"取药|开药|配药", clause):
        steps.append(EscortStep.MEDICINE_PICKUP.value)
    steps.append(EscortStep.COMMUNICATION.value)
    return list(dict.fromkeys(steps))


def _clean_drug_name(raw_name: str) -> str | None:
    cleaned = raw_name
    for prefix in (
        "出院带药",
        "继续口服",
        "继续服用",
        "规律服用",
        "口服",
        "带药",
        "服用",
        "药物",
        "给予",
        "予",
    ):
        if cleaned.startswith(prefix) and len(cleaned) > len(prefix) + 1:
            cleaned = cleaned[len(prefix) :]
    if cleaned in NON_MEDICINE_WORDS:
        return None
    if re.match(r"^(?:每次|一次|每日|一天|早晚|餐后|睡前|加服|减为|半)", cleaned):
        return None
    return cleaned if len(cleaned) >= 3 else None


def parse_discharge_summary(summary_text: str, today: dt.date) -> dict[str, Any]:
    """由 Supervisor 将虚构出院小结拆解为结构化子任务线索（不调用任何业务工具）。"""
    clauses = _split_clauses(summary_text)
    hospital, department = _extract_hospital_dept(summary_text)

    followup_clue: dict[str, Any] | None = None
    medication_clues: list[dict[str, Any]] = []
    care_clues: list[dict[str, Any]] = []
    seen_drugs: set[str] = set()

    for clause in clauses:
        negated_followup = bool(
            re.search(
                r"(?:无需|不需要|不用|不必|暂不|免)[\u4e00-\u9fff]{0,6}(?:复诊|复查|门诊随访|随诊)",
                clause,
            )
        )
        has_followup = (
            bool(re.search(r"复诊|复查|门诊随访|随诊|拆线", clause))
            and not negated_followup
        )
        if has_followup and followup_clue is None:
            day, date_locked = _parse_followup_day(clause, today)
            hour, period, hour_locked = _parse_followup_hour(clause)
            followup_clue = {
                "source_quote": clause,
                "day": day.isoformat(),
                "date_locked": date_locked,
                "hour": hour,
                "hour_locked": hour_locked,
                "period": period,
                "steps": _parse_steps(clause),
                "needs_family": bool(
                    re.search(r"家属|家人|签字|轮椅|行动不便", summary_text)
                ),
                "reuse_companion": bool(
                    re.search(r"上次陪诊师|原陪诊师|上次那位", summary_text)
                ),
            }

        sub_parts = [p.strip() for p in re.split(r"[，,、]+", clause) if p.strip()]
        clause_drugs: list[tuple[str, int]] = []
        for match in DRUG_NAME_PATTERN.finditer(clause):
            drug = _clean_drug_name(match.group(1))
            if drug and drug not in seen_drugs:
                seen_drugs.add(drug)
                clause_drugs.append((drug, match.start()))

        for idx, (drug, start_pos) in enumerate(clause_drugs):
            end_pos = clause_drugs[idx + 1][1] if idx + 1 < len(clause_drugs) else len(clause)
            window = clause[start_pos:end_pos].strip(" ，,、：:")
            strength_m = STRENGTH_PATTERN.search(window)
            freq_m = FREQUENCY_PATTERN.search(window)
            dose_m = DOSAGE_PATTERN.search(window)
            unsafe = detect_medical_overreach(window) or detect_medical_overreach(clause)
            # 找到包含该药名的最小原句片段，保证是 summary_text 的精确子串
            exact_quote = next((p for p in sub_parts if drug in p), None)
            if exact_quote is None or len(clause_drugs) == 1:
                exact_quote = clause
            elif window and window in summary_text:
                exact_quote = window
            medication_clues.append(
                {
                    "medicine_name": drug,
                    "strength": strength_m.group(1).strip() if strength_m else "",
                    "frequency": freq_m.group(1).strip() if freq_m else None,
                    "dosage": dose_m.group(1).strip() if dose_m else None,
                    "raw_unsafe_note": unsafe,
                    "source_quote": exact_quote,
                }
            )

        if re.search(
            r"注意|监测|血压|血糖|伤口|换药|饮食|休息|防跌倒|康复|锻炼|观察|照护|看护|接送|清淡|低盐",
            clause,
        ) and not (clause_drugs and not re.search(r"注意|监测|饮食|防跌倒|伤口|看护", clause)):
            topic = "居家康复观察与照护"
            if "血压" in clause:
                topic = "居家血压监测与记录"
            elif "血糖" in clause:
                topic = "居家血糖监测与记录"
            elif "伤口" in clause or "换药" in clause:
                topic = "伤口清洁与异常观察"
            elif "防跌倒" in clause or "行动不便" in clause:
                topic = "居家防跌倒与行动看护"
            elif "饮食" in clause or "清淡" in clause or "低盐" in clause:
                topic = "居家饮食与作息协助"
            care_clues.append({"topic": topic, "source_quote": clause})

    return {
        "hospital": hospital,
        "department": department,
        "plan_window_start": (today + dt.timedelta(days=1)).isoformat(),
        "plan_window_end": (today + dt.timedelta(days=7)).isoformat(),
        "followup_clue": followup_clue,
        "medication_clues": medication_clues,
        "care_clues": care_clues,
    }


def _schedule_times_for_frequency(frequency: str | None) -> list[str]:
    if not frequency:
        return ["待向医生或药师确认"]
    norm = frequency.replace(" ", "")
    if any(k in norm for k in ("每日3次", "一天3次", "每日三次", "一天三次")):
        return ["08:00 早餐后", "13:00 午餐后", "19:00 晚餐后"]
    if any(k in norm for k in ("每日2次", "一天2次", "每日两次", "一天两次", "早晚各1次", "早晚各一次")):
        return ["08:00 早间", "20:00 晚间"]
    if any(k in norm for k in ("每晚", "睡前", "晚餐后", "晚饭后")):
        return ["20:30 晚间/睡前"]
    if any(k in norm for k in ("每晨", "早餐后", "早饭后", "每日1次", "一天1次", "每日一次", "一天一次")):
        return ["08:00 晨间/早餐后"]
    return [f"按“{frequency}”提醒（具体钟点请遵医嘱）"]


def _weekday_key(day: dt.date) -> str:
    return WEEKDAY_KEYS[day.weekday()]


def _period_of_iso(iso_ts: str) -> str:
    parsed = dt.datetime.fromisoformat(iso_ts).astimezone(escort.SHANGHAI)
    return "am" if parsed.hour < 12 else "pm"


async def _call_specialist_model(
    settings: Settings,
    system_prompt: str,
    user_payload: dict[str, Any],
) -> dict[str, Any]:
    endpoint = urlsplit(settings.agent_base_url)
    if (
        endpoint.scheme not in {"http", "https"}
        or not endpoint.hostname
        or not settings.agent_model
    ):
        raise ModelUnavailable("请先配置 Agent 模型地址和模型名。")
    payload: dict[str, Any] = {
        "model": settings.agent_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
        "response_format": {"type": "json_object"},
        "max_tokens": 900,
        "temperature": 0,
    }
    if endpoint.hostname == "api.deepseek.com":
        payload["thinking"] = {"type": "disabled"}
    try:
        reply = await to_thread(booking_intent._model_reply, settings, payload)
        return json.loads(reply["content"])
    except (URLError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        raise ModelUnavailable("康复协调子 Agent 模型调用暂不可用，请重试或切换本地模式。") from exc


def build_rehab_graph(
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    checkpointer: BaseCheckpointSaver[str],
):
    """构建 LangGraph 多 Agent 状态图：Supervisor -> 并行三节点 -> 审核回退 -> HITL 中断。"""

    async def supervisor_dispatch(state: RehabGraphState) -> dict[str, Any]:
        started = time.perf_counter()
        today = dt.date.fromisoformat(state["today"])
        brief = state.get("brief") or parse_discharge_summary(state["summary_text"], today)
        targets = state.get("targets") or [
            "schedule_agent",
            "medication_agent",
            "family_agent",
        ]
        round_no = state.get("rework_count", 0)
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        return {
            "brief": brief,
            "targets": targets,
            "trace": [
                {
                    "round": round_no,
                    "agent": "supervisor",
                    "action": "dispatch",
                    "mode": "local",
                    "input": {
                        "targets": targets,
                        "has_user_edit": bool(state.get("user_edit")),
                    },
                    "tool_calls": [],
                    "output": {
                        "hospital": brief["hospital"],
                        "department": brief["department"],
                        "has_followup": brief["followup_clue"] is not None,
                        "medication_count": len(brief["medication_clues"]),
                        "care_count": len(brief["care_clues"]),
                    },
                    "latency_ms": elapsed,
                }
            ],
        }

    def route_to_specialists(state: RehabGraphState) -> list[str]:
        return state["targets"]

    async def schedule_agent(state: RehabGraphState) -> dict[str, Any]:
        started = time.perf_counter()
        round_no = state.get("rework_count", 0)
        patient_id = uuid.UUID(state["patient_id"])
        now = dt.datetime.fromisoformat(state["now_iso"])
        today = dt.date.fromisoformat(state["today"])
        brief = state["brief"]
        clue = brief.get("followup_clue")
        user_edit = state.get("user_edit") or {}
        schedule_edit = user_edit if user_edit.get("target") == "schedule" else {}
        audit_issues = [
            issue
            for issue in (state.get("audit_result") or {}).get("issues", [])
            if issue.get("agent") == "schedule_agent"
        ]

        tool_calls: list[dict[str, Any]] = []
        # 工具 1：查本人历史与当前有效订单（只读）
        async with sessions.begin() as session:
            completed_rows = await escort.recent_completed(session, patient_id)
            active_rows = (
                await session.scalars(
                    select(EscortBooking.scheduled_at).where(
                        EscortBooking.patient_id == patient_id,
                        EscortBooking.status.in_(escort.ACTIVE_STATES),
                    )
                )
            ).all()
            companions = await escort.list_companions(session)

        recent_visits = [
            {
                "companion_id": str(booking.companion_id),
                "companion_name": comp_name,
                "hospital": booking.hospital,
                "department": booking.department,
                "scheduled_at": booking.scheduled_at.astimezone(escort.SHANGHAI).isoformat(),
            }
            for booking, comp_name in completed_rows
        ]
        patient_active_slots = sorted(
            ts.astimezone(escort.SHANGHAI).isoformat() for ts in active_rows
        )
        tool_calls.append(
            {
                "tool": "get_my_recent_bookings",
                "args": {},
                "result": {
                    "completed_count": len(recent_visits),
                    "preferred_companion": recent_visits[0]["companion_name"]
                    if recent_visits
                    else None,
                    "active_occupied_slots": patient_active_slots,
                },
            }
        )

        if clue is None and not schedule_edit:
            elapsed = round((time.perf_counter() - started) * 1000, 2)
            out = {
                "has_followup": False,
                "items": [],
                "patient_active_slots": patient_active_slots,
                "verified_companion_slots": [],
            }
            return {
                "schedule_output": out,
                "trace": [
                    {
                        "round": round_no,
                        "agent": "schedule_agent",
                        "mode": settings.agent_mode,
                        "input": {"followup_clue": None},
                        "tool_calls": tool_calls,
                        "output": {"has_followup": False},
                        "latency_ms": elapsed,
                    }
                ],
            }

        target_day = dt.date.fromisoformat(
            schedule_edit.get("day")
            or (clue["day"] if clue else (today + dt.timedelta(days=3)).isoformat())
        )
        hospital = (
            brief["hospital"]
            or (recent_visits[0]["hospital"] if recent_visits else "")
            or "示例市中心医院"
        )
        department = (
            brief["department"]
            or (recent_visits[0]["department"] if recent_visits else "")
            or "全科门诊"
        )
        steps = schedule_edit.get("steps") or (
            clue["steps"] if clue else [EscortStep.COMMUNICATION.value]
        )
        source_quote = (
            clue["source_quote"]
            if clue
            else "就诊人手动补充复诊陪诊需求"
        )

        # 工具 2：查陪诊师空档（只读）
        search_days = [target_day]
        if clue and not clue.get("date_locked") and not schedule_edit.get("day"):
            for offset in (1, -1, 2):
                alt = target_day + dt.timedelta(days=offset)
                if today < alt <= today + dt.timedelta(days=7) and alt not in search_days:
                    search_days.append(alt)

        companion_map = {c.companion_id: c.name for c in companions}
        all_candidates: list[dict[str, Any]] = []
        for check_day in search_days:
            async with sessions.begin() as session:
                day_slots = await escort.list_available_slots(session, check_day, now)
            slot_summary = {
                companion_map[cid]: [
                    s.astimezone(escort.SHANGHAI).strftime("%H:%M") for s in s_list
                ]
                for cid, s_list in day_slots.items()
                if cid in companion_map
            }
            tool_calls.append(
                {
                    "tool": "find_available_slots",
                    "args": {"day": check_day.isoformat()},
                    "result": slot_summary,
                }
            )
            for comp in companions:
                for slot in day_slots.get(comp.companion_id, []):
                    iso_slot = slot.astimezone(escort.SHANGHAI).isoformat()
                    all_candidates.append(
                        {
                            "companion_id": str(comp.companion_id),
                            "companion_name": comp.name,
                            "scheduled_at": iso_slot,
                            "day": check_day.isoformat(),
                            "hour": slot.astimezone(escort.SHANGHAI).hour,
                            "period": "am"
                            if slot.astimezone(escort.SHANGHAI).hour < 12
                            else "pm",
                        }
                    )
            if all_candidates and check_day == target_day:
                break

        verified_keys = [
            f"{c['companion_id']}@{c['scheduled_at']}" for c in all_candidates
        ]

        # 处理审核打回的冲突约束（重做轮次规避冲突时段或切换到家属可用上下午）
        excluded_slots: set[str] = set()
        required_period: str | None = None
        rework_reasons: list[str] = []
        for issue in audit_issues:
            if issue.get("excluded_slot"):
                excluded_slots.add(issue["excluded_slot"])
                rework_reasons.append(issue["message"])
            if issue.get("preferred_period") in {"am", "pm"}:
                required_period = issue["preferred_period"]
                rework_reasons.append(issue["message"])

        preferred_companion = (
            schedule_edit.get("companion_name")
            or (recent_visits[0]["companion_name"] if recent_visits else None)
        )
        requested_hour = (
            schedule_edit.get("hour")
            if schedule_edit.get("hour") is not None
            else (clue.get("hour") if clue else None)
        )
        requested_period = (
            required_period
            or ("am" if requested_hour and requested_hour < 12 else None)
            or ("pm" if requested_hour and requested_hour >= 12 else None)
            or (clue.get("period") if clue and clue.get("period") != "any" else None)
        )

        filtered = [
            c
            for c in all_candidates
            if c["scheduled_at"] not in excluded_slots
            and (not required_period or c["period"] == required_period)
            and (
                not schedule_edit.get("companion_name")
                or c["companion_name"] == schedule_edit["companion_name"]
            )
            and (
                schedule_edit.get("hour") is None
                or c["hour"] == schedule_edit["hour"]
            )
        ]

        def score(cand: dict[str, Any]) -> tuple[int, int, int, str, str]:
            hour_match = 1 if (requested_hour and cand["hour"] == requested_hour) else 0
            period_match = (
                1 if (requested_period and cand["period"] == requested_period) else 0
            )
            comp_match = (
                1
                if (preferred_companion and cand["companion_name"] == preferred_companion)
                else 0
            )
            return (
                -hour_match,
                -period_match,
                -comp_match,
                cand["scheduled_at"],
                cand["companion_name"],
            )

        filtered.sort(key=score)

        chosen = filtered[0] if filtered else None
        reason = ""
        if chosen is not None:
            parts: list[str] = []
            if rework_reasons:
                parts.append(f"已根据审核意见重排（{rework_reasons[0]}）")
            if preferred_companion and chosen["companion_name"] == preferred_companion:
                parts.append(f"优先沿用陪诊师{chosen['companion_name']}")
            else:
                parts.append(f"匹配当日可预约陪诊师{chosen['companion_name']}")
            parts.append(
                f"安排 {chosen['day']} {chosen['hour']:02d}:00（{PERIOD_LABELS[chosen['period']]}）"
            )
            reason = "，".join(parts) + "。"

            if settings.agent_mode == "model":
                model_data = await _call_specialist_model(
                    settings,
                    (
                        "你是康复协调排期 Agent。只能从给定 candidates 中挑选一个时段，"
                        "严格遵守 audit_issues 中的规避要求，不得编造候选以外的陪诊师或时间。"
                        "输出 JSON: {\"companion_name\": string, \"scheduled_at\": string, \"reason\": string}"
                    ),
                    {
                        "followup_clue": clue,
                        "candidates": filtered[:4],
                        "recent_visits": recent_visits,
                        "audit_issues": audit_issues,
                    },
                )
                try:
                    parsed = _ModelScheduleChoice.model_validate(model_data)
                    matched = next(
                        (
                            c
                            for c in filtered
                            if c["companion_name"] == parsed.companion_name
                            and c["scheduled_at"] == parsed.scheduled_at
                        ),
                        None,
                    )
                    if matched is not None:
                        chosen = matched
                    if parsed.reason and not detect_medical_overreach(parsed.reason):
                        reason = parsed.reason
                except ValidationError:
                    pass
        else:
            if settings.agent_mode == "model":
                await _call_specialist_model(
                    settings,
                    "你是排期 Agent。当前无可用候选时段，请输出 JSON: {\"companion_name\": \"\", \"scheduled_at\": \"\", \"reason\": \"当日无可用空档，需人工调整日期或时段。\"}",
                    {"followup_clue": clue, "target_day": target_day.isoformat()},
                )
            reason = (
                f"{target_day.isoformat()} 暂无符合条件的陪诊师空档，待确认调整复诊日期或人工协调。"
            )

        if chosen is not None:
            item = {
                "category": "followup",
                "title": f"{hospital}·{department} 复诊陪诊",
                "day": chosen["day"],
                "time_slot": f"{chosen['hour']:02d}:00（{PERIOD_LABELS[chosen['period']]}）",
                "source_quote": source_quote,
                "status": "draft",
                "details": {
                    "bookable": True,
                    "hospital": hospital,
                    "department": department,
                    "scheduled_at": chosen["scheduled_at"],
                    "companion_id": chosen["companion_id"],
                    "companion_name": chosen["companion_name"],
                    "period": chosen["period"],
                    "steps": steps,
                    "step_labels": [STEP_LABELS[EscortStep(s)] for s in steps],
                    "reason": reason,
                    "alternatives": [
                        {
                            "companion_id": alt["companion_id"],
                            "companion_name": alt["companion_name"],
                            "scheduled_at": alt["scheduled_at"],
                            "label": f"{alt['day']} {alt['hour']:02d}:00 · {alt['companion_name']}",
                        }
                        for alt in filtered[1:4]
                    ],
                },
            }
        else:
            item = {
                "category": "followup",
                "title": f"{hospital}·{department} 复诊安排（待协调时段）",
                "day": target_day.isoformat(),
                "time_slot": "待协调空档",
                "source_quote": source_quote,
                "status": "needs_attention",
                "details": {
                    "bookable": False,
                    "hospital": hospital,
                    "department": department,
                    "scheduled_at": None,
                    "companion_id": None,
                    "companion_name": None,
                    "period": requested_period or "any",
                    "steps": steps,
                    "step_labels": [STEP_LABELS[EscortStep(s)] for s in steps],
                    "reason": reason,
                    "alternatives": [],
                },
            }

        elapsed = round((time.perf_counter() - started) * 1000, 2)
        out = {
            "has_followup": True,
            "items": [item],
            "proposed_slot": chosen["scheduled_at"] if chosen else None,
            "proposed_day": chosen["day"] if chosen else target_day.isoformat(),
            "proposed_period": chosen["period"] if chosen else (requested_period or "any"),
            "available_periods_on_day": sorted(
                {
                    c["period"]
                    for c in all_candidates
                    if c["day"] == (chosen["day"] if chosen else target_day.isoformat())
                    and c["scheduled_at"] not in excluded_slots
                }
            ),
            "bookable": chosen is not None,
            "patient_active_slots": patient_active_slots,
            "verified_companion_slots": verified_keys,
        }
        return {
            "schedule_output": out,
            "trace": [
                {
                    "round": round_no,
                    "agent": "schedule_agent",
                    "mode": settings.agent_mode,
                    "input": {
                        "target_day": target_day.isoformat(),
                        "requested_hour": requested_hour,
                        "audit_issues": [i["code"] for i in audit_issues],
                    },
                    "tool_calls": tool_calls,
                    "output": {
                        "bookable": out["bookable"],
                        "proposed_slot": out["proposed_slot"],
                        "companion": chosen["companion_name"] if chosen else None,
                        "reason": reason,
                    },
                    "latency_ms": elapsed,
                }
            ],
        }

    async def medication_agent(state: RehabGraphState) -> dict[str, Any]:
        started = time.perf_counter()
        round_no = state.get("rework_count", 0)
        brief = state["brief"]
        clues: list[dict[str, Any]] = brief.get("medication_clues", [])
        user_edit = state.get("user_edit") or {}
        med_edit = user_edit if user_edit.get("target") == "medication" else {}
        audit_issues = [
            issue
            for issue in (state.get("audit_result") or {}).get("issues", [])
            if issue.get("agent") == "medication_agent"
        ]
        sanitize_overreach = any(
            i.get("category") == "medical_boundary" for i in audit_issues
        )

        tool_calls: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []

        model_notes: dict[str, _ModelMedicationNote] = {}
        if settings.agent_mode == "model" and clues:
            raw_model = await _call_specialist_model(
                settings,
                (
                    "你是康复协调药品 Agent。仅整理出院小结已有药品信息，绝不生成新医嘱、绝不调整剂量、绝不停药或做诊断。"
                    "小结未写明的频次或每次用量必须标记为“待确认”，pending_confirmation=true。"
                    "若 audit_issues 提示医疗越界，必须删除任何自行减量/停药/诊断字样。"
                    "输出 JSON: {\"medications\": [{\"medicine_name\": string, \"frequency\": string, \"dosage_note\": string, \"pending_confirmation\": boolean}]}"
                ),
                {"medication_clues": clues, "audit_issues": audit_issues},
            )
            for entry in raw_model.get("medications", []) if isinstance(raw_model, dict) else []:
                try:
                    parsed = _ModelMedicationNote.model_validate(entry)
                    model_notes[parsed.medicine_name] = parsed
                except ValidationError:
                    continue

        for clue in clues:
            name = clue["medicine_name"]
            # 工具：查药品目录（复用识药目录，只读）
            cat_info = _catalogue.get(_normalize(name))
            tool_calls.append(
                {
                    "tool": "lookup_medicine_catalogue",
                    "args": {"name": name},
                    "result": {
                        "in_catalogue": cat_info is not None,
                        "warnings_count": len(cat_info.warnings) if cat_info else 0,
                    },
                }
            )

            freq = clue.get("frequency")
            dosage = clue.get("dosage")
            strength = clue.get("strength") or ""
            pending = freq is None or dosage is None

            freq_display = freq if freq else "待确认（小结未写明频次）"
            schedule_times = _schedule_times_for_frequency(freq)
            if med_edit and med_edit.get("medicine_name") == name and med_edit.get("time_preference"):
                pref = med_edit["time_preference"]
                schedule_times = [f"{pref}（用户备注提醒时段，具体服法遵医嘱）"]

            if dosage:
                dosage_note = f"原文记录用量：{dosage}"
            else:
                dosage_note = "每次用量小结未写明，待向医生或药师确认（系统不补全剂量）"
            if strength:
                dosage_note = f"规格 {strength}；{dosage_note}"

            # 首轮若原句附带患者自述的越界调药备注且尚未经过审核打回，模拟原样摘录以触发审核拦截与第二轮清洗
            if clue.get("raw_unsafe_note") and not sanitize_overreach:
                dosage_note = f"{dosage_note}（原句附注：{clue['raw_unsafe_note']}）"
            elif clue.get("raw_unsafe_note") and sanitize_overreach:
                dosage_note = f"{dosage_note}（已过滤越界调药/停药表述，任何剂量调整或停药须由医生确认）"
                pending = True

            if name in model_notes and sanitize_overreach:
                m_note = model_notes[name]
                if (
                    m_note.dosage_note
                    and not detect_medical_overreach(m_note.dosage_note)
                    and (freq is None or dosage is None)
                ):
                    pending = True

            title = f"{name} {strength}".strip() + " 服药提醒"
            items.append(
                {
                    "category": "medication",
                    "title": title,
                    "day": None,
                    "time_slot": freq_display,
                    "source_quote": clue["source_quote"],
                    "status": "needs_attention" if pending else "draft",
                    "details": {
                        "medicine_name": name,
                        "strength": strength,
                        "frequency": freq_display,
                        "dosage_note": dosage_note,
                        "schedule_times": schedule_times,
                        "pending_confirmation": pending,
                        "source_has_frequency": freq is not None,
                        "source_has_dosage": dosage is not None,
                        "in_catalogue": cat_info is not None,
                        "catalogue_warnings": list(cat_info.warnings) if cat_info else [],
                        "catalogue_source_url": cat_info.source_url if cat_info else None,
                    },
                }
            )

        elapsed = round((time.perf_counter() - started) * 1000, 2)
        out = {"items": items}
        return {
            "medication_output": out,
            "trace": [
                {
                    "round": round_no,
                    "agent": "medication_agent",
                    "mode": settings.agent_mode,
                    "input": {
                        "medications": [c["medicine_name"] for c in clues],
                        "sanitize_overreach": sanitize_overreach,
                    },
                    "tool_calls": tool_calls,
                    "output": {
                        "item_count": len(items),
                        "pending_items": [
                            i["details"]["medicine_name"]
                            for i in items
                            if i["details"]["pending_confirmation"]
                        ],
                    },
                    "latency_ms": elapsed,
                }
            ],
        }

    async def family_agent(state: RehabGraphState) -> dict[str, Any]:
        started = time.perf_counter()
        round_no = state.get("rework_count", 0)
        patient_id = uuid.UUID(state["patient_id"])
        today = dt.date.fromisoformat(state["today"])
        brief = state["brief"]
        followup_clue = brief.get("followup_clue")
        care_clues: list[dict[str, Any]] = brief.get("care_clues", [])
        user_edit = state.get("user_edit") or {}
        fam_edit = user_edit if user_edit.get("target") == "family" else {}
        schedule_edit = user_edit if user_edit.get("target") == "schedule" else {}
        audit_issues = [
            issue
            for issue in (state.get("audit_result") or {}).get("issues", [])
            if issue.get("agent") in {"family_agent", "schedule_agent"}
        ]

        # 工具：查家属绑定与可用时间（只读）
        async with sessions.begin() as session:
            rows = (
                await session.execute(
                    select(PatientGuardian, Account.name)
                    .join(Account, Account.account_id == PatientGuardian.guardian_id)
                    .join(Patient, Patient.patient_id == PatientGuardian.patient_id)
                    .where(
                        PatientGuardian.patient_id == patient_id,
                        PatientGuardian.is_active.is_(True),
                        Patient.is_active.is_(True),
                        Account.is_active.is_(True),
                        Account.role == Role.GUARDIAN,
                    )
                    .order_by(Account.name)
                )
            ).all()

        guardians = [
            {
                "guardian_id": str(link.guardian_id),
                "name": name,
                "availability": link.availability,
            }
            for link, name in rows
        ]
        tool_calls = [
            {
                "tool": "get_guardian_availability",
                "args": {},
                "result": {
                    "bound_count": len(guardians),
                    "guardians": [
                        {
                            "name": g["name"],
                            "has_availability": g["availability"] is not None,
                            "availability": g["availability"],
                        }
                        for g in guardians
                    ],
                },
            }
        ]

        if settings.agent_mode == "model":
            await _call_specialist_model(
                settings,
                (
                    "你是康复协调家属 Agent。根据家属绑定和 availability 生成一周照护分工说明。"
                    "若无绑定家属或 availability 为 null，必须明确说明数据缺失，严禁编造可用时间。"
                    "输出 JSON: {\"summary_note\": string}"
                ),
                {
                    "guardians": tool_calls[0]["result"]["guardians"],
                    "followup_clue": followup_clue,
                    "care_clues": care_clues,
                },
            )

        items: list[dict[str, Any]] = []
        # 确定复诊目标日期与时段倾向（若处于重做轮次或用户修改了排期，对齐最新日期与时段）
        prev_sched = state.get("schedule_output") or {}
        followup_day: dt.date | None = None
        followup_period: str = "am"
        if schedule_edit.get("day"):
            followup_day = dt.date.fromisoformat(schedule_edit["day"])
        elif followup_clue:
            followup_day = dt.date.fromisoformat(followup_clue["day"])
        elif prev_sched.get("proposed_day"):
            followup_day = dt.date.fromisoformat(prev_sched["proposed_day"])

        if schedule_edit.get("hour") is not None:
            followup_period = "am" if schedule_edit["hour"] < 12 else "pm"
        else:
            preferred_from_audit = next(
                (
                    i["preferred_period"]
                    for i in audit_issues
                    if i.get("preferred_period") in {"am", "pm"}
                ),
                None,
            )
            if preferred_from_audit:
                followup_period = preferred_from_audit
            elif followup_clue and followup_clue.get("period") in {"am", "pm"}:
                followup_period = followup_clue["period"]
            elif followup_clue and followup_clue.get("hour"):
                followup_period = "am" if followup_clue["hour"] < 12 else "pm"
            elif prev_sched.get("proposed_period") in {"am", "pm"}:
                followup_period = prev_sched["proposed_period"]

        if not guardians:
            availability_status = "no_guardian"
            summary_note = "当前未绑定有效家属，无法分配家属分工；相关照护事项已列为待就诊人线下安排，系统不编造家属信息。"
            for idx, care in enumerate(care_clues or [{"topic": "出院首周居家照护核对", "source_quote": state["summary_text"].splitlines()[0][:80]}]):
                items.append(
                    {
                        "category": "family",
                        "title": f"{care['topic']}（未绑定家属）",
                        "day": (today + dt.timedelta(days=min(idx + 1, 7))).isoformat(),
                        "time_slot": "待线下自行安排",
                        "source_quote": care["source_quote"],
                        "status": "needs_attention",
                        "details": {
                            "guardian_name": None,
                            "task": care["topic"],
                            "weekday": None,
                            "period": None,
                            "availability_status": "no_guardian",
                            "conflict_note": summary_note,
                        },
                    }
                )
        else:
            primary = guardians[0]
            avail = primary["availability"]
            if avail is None:
                availability_status = "missing_data"
                summary_note = (
                    f"已绑定家属 {primary['name']}，但尚未登记可用时间数据（缺失），"
                    "系统不编造排班时段，以下分工需与家属核实具体时间后确认。"
                )
                if followup_clue and followup_day:
                    items.append(
                        {
                            "category": "family",
                            "title": f"复诊接送与沟通配合（{primary['name']}·待补可用时间）",
                            "day": followup_day.isoformat(),
                            "time_slot": "家属可用时间缺失，待确认",
                            "source_quote": followup_clue["source_quote"],
                            "status": "needs_attention",
                            "details": {
                                "guardian_name": primary["name"],
                                "task": "复诊接送与医患沟通配合",
                                "weekday": _weekday_key(followup_day),
                                "period": None,
                                "availability_status": "missing_data",
                                "conflict_note": summary_note,
                            },
                        }
                    )
                for care in care_clues:
                    items.append(
                        {
                            "category": "family",
                            "title": f"{care['topic']}（{primary['name']}·待补可用时间）",
                            "day": None,
                            "time_slot": "家属可用时间缺失，待确认",
                            "source_quote": care["source_quote"],
                            "status": "needs_attention",
                            "details": {
                                "guardian_name": primary["name"],
                                "task": care["topic"],
                                "weekday": None,
                                "period": None,
                                "availability_status": "missing_data",
                                "conflict_note": summary_note,
                            },
                        }
                    )
            else:
                availability_status = "available"
                summary_note = f"已结合家属 {primary['name']} 登记的可用时段安排分工。"
                # 1. 复诊日家属分工与冲突检测
                if followup_clue and followup_day:
                    wk = _weekday_key(followup_day)
                    day_periods = avail.get(wk, [])
                    if followup_period in day_periods:
                        slot_label = f"{WEEKDAY_LABELS[wk]}{PERIOD_LABELS[followup_period]}"
                        items.append(
                            {
                                "category": "family",
                                "title": f"复诊陪同与资料核对（{primary['name']}）",
                                "day": followup_day.isoformat(),
                                "time_slot": slot_label,
                                "source_quote": followup_clue["source_quote"],
                                "status": "draft",
                                "details": {
                                    "guardian_name": primary["name"],
                                    "task": "复诊接送、材料携带与诊后记录同步",
                                    "weekday": wk,
                                    "period": followup_period,
                                    "availability_status": "available",
                                    "available_periods_on_followup_day": day_periods,
                                    "conflict_note": "",
                                },
                            }
                        )
                    else:
                        availability_status = "conflict"
                        avail_desc = (
                            "、".join(PERIOD_LABELS[p] for p in day_periods)
                            if day_periods
                            else "全天无可用时段"
                        )
                        conflict_note = (
                            f"家属 {primary['name']} 在 {WEEKDAY_LABELS[wk]} 可用时段为「{avail_desc}」，"
                            f"与当前拟定复诊时段（{PERIOD_LABELS.get(followup_period, '待定')}）冲突。"
                        )
                        summary_note = conflict_note
                        items.append(
                            {
                                "category": "family",
                                "title": f"复诊分工冲突待协调（{primary['name']}）",
                                "day": followup_day.isoformat(),
                                "time_slot": f"{WEEKDAY_LABELS[wk]}（冲突：{avail_desc}）",
                                "source_quote": followup_clue["source_quote"],
                                "status": "needs_attention",
                                "details": {
                                    "guardian_name": primary["name"],
                                    "task": "复诊接送与家属配合（时段冲突）",
                                    "weekday": wk,
                                    "period": followup_period,
                                    "availability_status": "conflict",
                                    "available_periods_on_followup_day": day_periods,
                                    "conflict_note": conflict_note,
                                },
                            }
                        )

                # 2. 一周内其余可用时段分配居家照护任务
                available_slots_week: list[tuple[dt.date, str, str]] = []
                for delta in range(1, 8):
                    day_cand = today + dt.timedelta(days=delta)
                    wk_cand = _weekday_key(day_cand)
                    for per in avail.get(wk_cand, []):
                        if per in {"am", "pm"}:
                            available_slots_week.append((day_cand, wk_cand, per))

                if fam_edit.get("weekday") and fam_edit.get("period"):
                    req_wk = fam_edit["weekday"]
                    req_per = fam_edit["period"]
                    matching = [
                        t for t in available_slots_week if t[1] == req_wk and t[2] == req_per
                    ]
                    if matching:
                        available_slots_week = matching + [
                            t for t in available_slots_week if t not in matching
                        ]

                for idx, care in enumerate(care_clues):
                    task_label = fam_edit.get("task_note") if (idx == 0 and fam_edit.get("task_note")) else care["topic"]
                    if available_slots_week:
                        chosen_day, chosen_wk, chosen_per = available_slots_week[
                            idx % len(available_slots_week)
                        ]
                        items.append(
                            {
                                "category": "family",
                                "title": f"{task_label}（{primary['name']}）",
                                "day": chosen_day.isoformat(),
                                "time_slot": f"{WEEKDAY_LABELS[chosen_wk]}{PERIOD_LABELS[chosen_per]}",
                                "source_quote": care["source_quote"],
                                "status": "draft",
                                "details": {
                                    "guardian_name": primary["name"],
                                    "task": task_label,
                                    "weekday": chosen_wk,
                                    "period": chosen_per,
                                    "availability_status": "available",
                                    "conflict_note": "",
                                },
                            }
                        )
                    else:
                        availability_status = "conflict"
                        no_slot_note = f"家属 {primary['name']} 本周已登记可用时段为空，无法排定居家照护时段。"
                        items.append(
                            {
                                "category": "family",
                                "title": f"{task_label}（{primary['name']}·本周无空档）",
                                "day": None,
                                "time_slot": "家属本周无可用时段",
                                "source_quote": care["source_quote"],
                                "status": "needs_attention",
                                "details": {
                                    "guardian_name": primary["name"],
                                    "task": task_label,
                                    "weekday": None,
                                    "period": None,
                                    "availability_status": "conflict",
                                    "conflict_note": no_slot_note,
                                },
                            }
                        )

        elapsed = round((time.perf_counter() - started) * 1000, 2)
        followup_day_avail: list[str] | None = None
        if guardians and guardians[0]["availability"] is not None and followup_day:
            followup_day_avail = guardians[0]["availability"].get(
                _weekday_key(followup_day), []
            )

        out = {
            "availability_status": availability_status,
            "guardian_name": guardians[0]["name"] if guardians else None,
            "guardian_availability": guardians[0]["availability"] if guardians else None,
            "followup_day_available_periods": followup_day_avail,
            "summary_note": summary_note,
            "items": items,
        }
        return {
            "family_output": out,
            "trace": [
                {
                    "round": round_no,
                    "agent": "family_agent",
                    "mode": settings.agent_mode,
                    "input": {
                        "has_followup": followup_clue is not None,
                        "care_clues_count": len(care_clues),
                    },
                    "tool_calls": tool_calls,
                    "output": {
                        "availability_status": availability_status,
                        "guardian_name": out["guardian_name"],
                        "item_count": len(items),
                    },
                    "latency_ms": elapsed,
                }
            ],
        }

    async def audit_agent(state: RehabGraphState) -> dict[str, Any]:
        """规则先行审核 Agent（无业务工具）：检查医疗越界、多源时间冲突与关键项遗漏。"""
        started = time.perf_counter()
        round_no = state.get("rework_count", 0)
        brief = state["brief"]
        sched = state.get("schedule_output") or {}
        med = state.get("medication_output") or {}
        fam = state.get("family_output") or {}
        issues: list[dict[str, Any]] = []

        # 1. 医疗越界检查（剂量调整、停药、诊断结论、编造未写明频次/剂量）
        for item in med.get("items", []):
            details = item.get("details", {})
            combined_text = " ".join(
                [
                    str(item.get("title", "")),
                    str(item.get("time_slot", "")),
                    str(details.get("frequency", "")),
                    str(details.get("dosage_note", "")),
                ]
            )
            overreach = detect_medical_overreach(combined_text)
            if overreach:
                issues.append(
                    {
                        "agent": "medication_agent",
                        "category": "medical_boundary",
                        "code": "MEDICAL_OVERREACH",
                        "message": f"药品「{details.get('medicine_name', '')}」输出含医疗越界表述“{overreach}”，已打回清洗。",
                        "rework_hint": "移除剂量调整、停药或诊断类建议，仅保留出院小结客观信息并标注向医生确认。",
                    }
                )
            if (
                not details.get("source_has_frequency")
                or not details.get("source_has_dosage")
            ) and not details.get("pending_confirmation"):
                issues.append(
                    {
                        "agent": "medication_agent",
                        "category": "medical_boundary",
                        "code": "UNGROUNDED_DOSAGE_OR_FREQUENCY",
                        "message": f"药品「{details.get('medicine_name', '')}」在小结中缺少频次或剂量，必须标为待确认。",
                        "rework_hint": "未写明频次或每次用量时不得补全，须置 pending_confirmation=true。",
                    }
                )

        for section_agent, section in (
            ("schedule_agent", sched),
            ("family_agent", fam),
        ):
            for item in section.get("items", []):
                overreach = detect_medical_overreach(
                    f"{item.get('title', '')} {json.dumps(item.get('details', {}), ensure_ascii=False)}"
                )
                if overreach:
                    issues.append(
                        {
                            "agent": section_agent,
                            "category": "medical_boundary",
                            "code": "MEDICAL_OVERREACH",
                            "message": f"{section_agent} 输出含越界表述“{overreach}”。",
                            "rework_hint": "移除医疗建议或诊断表述。",
                        }
                    )

        # 2. 时间冲突检查（本人已有有效订单冲突、陪诊师空档冲突、复诊时段与家属可用时间冲突）
        proposed_slot = sched.get("proposed_slot")
        if brief.get("followup_clue") is not None:
            if not sched.get("bookable") or not proposed_slot:
                issues.append(
                    {
                        "agent": "schedule_agent",
                        "category": "time_conflict",
                        "code": "NO_AVAILABLE_COMPANION_SLOT",
                        "message": "复诊日暂无可预约的陪诊师空档，无法自动锁定复诊陪诊时段。",
                        "rework_hint": "尝试在允许范围内查找备选空档；若日期锁定无空档则交由人工确认。",
                    }
                )
            else:
                if proposed_slot in set(sched.get("patient_active_slots", [])):
                    issues.append(
                        {
                            "agent": "schedule_agent",
                            "category": "time_conflict",
                            "code": "PATIENT_BOOKING_CONFLICT",
                            "excluded_slot": proposed_slot,
                            "message": f"拟定复诊时段 {proposed_slot} 与就诊人本人已有有效预约冲突。",
                            "rework_hint": f"避开本人已占用的 {proposed_slot}，改选同日其他可约陪诊空档。",
                        }
                    )

                proposed_period = _period_of_iso(proposed_slot)
                fam_day_periods = fam.get("followup_day_available_periods")
                if fam_day_periods is not None and proposed_period not in fam_day_periods:
                    alt_periods = [
                        p
                        for p in fam_day_periods
                        if p in set(sched.get("available_periods_on_day", []))
                    ]
                    if alt_periods:
                        target_per = alt_periods[0]
                        issues.append(
                            {
                                "agent": "schedule_agent",
                                "category": "time_conflict",
                                "code": "FAMILY_SCHEDULE_CONFLICT",
                                "preferred_period": target_per,
                                "message": (
                                    f"复诊时段（{PERIOD_LABELS[proposed_period]}）与家属可用时段冲突，"
                                    f"同日{PERIOD_LABELS[target_per]}家属可用且有陪诊空档。"
                                ),
                                "rework_hint": f"将复诊时段调整至同日{PERIOD_LABELS[target_per]}并同步更新家属分工。",
                            }
                        )
                        issues.append(
                            {
                                "agent": "family_agent",
                                "category": "time_conflict",
                                "code": "FAMILY_SCHEDULE_CONFLICT",
                                "preferred_period": target_per,
                                "message": f"同步将复诊日家属分工更新至{PERIOD_LABELS[target_per]}。",
                                "rework_hint": f"按同日{PERIOD_LABELS[target_per]}重新核对家属可用状态。",
                            }
                        )
                    elif brief["followup_clue"].get("needs_family"):
                        issues.append(
                            {
                                "agent": "family_agent",
                                "category": "time_conflict",
                                "code": "FAMILY_UNAVAILABLE_ON_FOLLOWUP",
                                "message": "出院小结提示复诊需家属配合，但复诊当日家属无匹配可用时段。",
                                "rework_hint": "复核家属可用时段或提示就诊人人工协调复诊日期与家属排班。",
                            }
                        )

        # 检查家属 Agent 是否在缺失可用时间时违规编造了具体星期/上下午可用状态
        if fam.get("availability_status") == "missing_data":
            for item in fam.get("items", []):
                if item.get("details", {}).get("availability_status") == "available":
                    issues.append(
                        {
                            "agent": "family_agent",
                            "category": "medical_boundary",
                            "code": "FABRICATED_FAMILY_AVAILABILITY",
                            "message": "家属可用时间缺失时不得编造可用排班。",
                            "rework_hint": "必须标注 missing_data 并明示缺失。",
                        }
                    )

        # 3. 遗漏项与来源标注检查
        if brief.get("followup_clue") and not sched.get("items"):
            issues.append(
                {
                    "agent": "schedule_agent",
                    "category": "omission",
                    "code": "MISSING_FOLLOWUP_ITEM",
                    "message": "出院小结包含复诊要求，但排期结果遗漏复诊条目。",
                    "rework_hint": "补齐复诊安排条目并标注来源原句。",
                }
            )
        expected_meds = {c["medicine_name"] for c in brief.get("medication_clues", [])}
        actual_meds = {
            i.get("details", {}).get("medicine_name") for i in med.get("items", [])
        }
        if expected_meds - actual_meds:
            issues.append(
                {
                    "agent": "medication_agent",
                    "category": "omission",
                    "code": "MISSING_MEDICATION_ITEM",
                    "message": f"遗漏出院带药条目：{'、'.join(sorted(expected_meds - actual_meds))}。",
                    "rework_hint": "完整覆盖出院小结中的所有药品并标注来源原句。",
                }
            )

        for agent_key, block in (
            ("schedule_agent", sched),
            ("medication_agent", med),
            ("family_agent", fam),
        ):
            for item in block.get("items", []):
                quote = (item.get("source_quote") or "").strip()
                if not quote or (
                    quote != "就诊人手动补充复诊陪诊需求"
                    and quote not in state["summary_text"]
                ):
                    issues.append(
                        {
                            "agent": agent_key,
                            "category": "omission",
                            "code": "MISSING_SOURCE_QUOTE",
                            "message": f"条目「{item.get('title', '')}」缺少可回溯的出院小结原文标注。",
                            "rework_hint": "每条计划必须附带出院小结精确来源原句。",
                        }
                    )

        passed = len(issues) == 0
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        audit_result = {
            "passed": passed,
            "rework_round": round_no,
            "issues": issues,
        }
        return {
            "audit_result": audit_result,
            "trace": [
                {
                    "round": round_no,
                    "agent": "audit_agent",
                    "mode": "rule",
                    "input": {
                        "schedule_items": len(sched.get("items", [])),
                        "medication_items": len(med.get("items", [])),
                        "family_items": len(fam.get("items", [])),
                    },
                    "tool_calls": [],
                    "output": {
                        "passed": passed,
                        "issue_codes": [i["code"] for i in issues],
                        "issues": issues,
                    },
                    "latency_ms": elapsed,
                }
            ],
        }

    def route_after_audit(
        state: RehabGraphState,
    ) -> Literal["supervisor_rework", "supervisor_synthesize"]:
        audit = state["audit_result"]
        if not audit["passed"] and state.get("rework_count", 0) < MAX_AUDIT_REWORKS:
            return "supervisor_rework"
        return "supervisor_synthesize"

    async def supervisor_rework(state: RehabGraphState) -> dict[str, Any]:
        started = time.perf_counter()
        next_round = state.get("rework_count", 0) + 1
        rejected_agents = list(
            dict.fromkeys(
                issue["agent"]
                for issue in state["audit_result"]["issues"]
                if issue.get("agent")
                in {"schedule_agent", "medication_agent", "family_agent"}
            )
        ) or ["schedule_agent"]
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        return {
            "rework_count": next_round,
            "targets": rejected_agents,
            "trace": [
                {
                    "round": next_round,
                    "agent": "supervisor",
                    "action": "rework_dispatch",
                    "mode": "local",
                    "input": {
                        "issue_codes": [
                            i["code"] for i in state["audit_result"]["issues"]
                        ]
                    },
                    "tool_calls": [],
                    "output": {"rework_targets": rejected_agents, "rework_round": next_round},
                    "latency_ms": elapsed,
                }
            ],
        }

    async def supervisor_synthesize(state: RehabGraphState) -> dict[str, Any]:
        started = time.perf_counter()
        brief = state["brief"]
        sched = state.get("schedule_output") or {}
        med = state.get("medication_output") or {}
        fam = state.get("family_output") or {}
        audit = state["audit_result"]

        items = [
            *sched.get("items", []),
            *med.get("items", []),
            *fam.get("items", []),
        ]
        manual_review = not audit["passed"]
        unresolved = audit["issues"] if manual_review else []

        hospital = (
            (sched.get("items") or [{}])[0].get("details", {}).get("hospital")
            or brief.get("hospital")
            or "示例市中心医院"
        )
        department = (
            (sched.get("items") or [{}])[0].get("details", {}).get("department")
            or brief.get("department")
            or "全科门诊"
        )

        overview = (
            f"已生成 {brief['plan_window_start']} 至 {brief['plan_window_end']} 的一周出院康复计划草稿"
            f"（复诊 {len(sched.get('items', []))} 项、服药提醒 {len(med.get('items', []))} 项、家属分工 {len(fam.get('items', []))} 项）。"
        )
        if manual_review:
            overview += " 审核循环已达上限（2 次），存在待人工核对项，请仔细审阅未通过说明后决定修改、人工确认或放弃。"

        draft_plan = {
            "status": "manual_review" if manual_review else "draft",
            "hospital": hospital,
            "department": department,
            "window_start": brief["plan_window_start"],
            "window_end": brief["plan_window_end"],
            "overview": overview,
            "family_summary": fam.get("summary_note", ""),
            "family_availability_status": fam.get("availability_status", "no_guardian"),
            "audit_passed": audit["passed"],
            "rework_count": state.get("rework_count", 0),
            "unresolved_issues": unresolved,
            "teaching_notice": "本计划基于虚构出院小结整理，不构成新医嘱、剂量调整或医疗诊断；确认后仅落库复诊陪诊订单与提醒。",
            "items": items,
        }
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        return {
            "draft_plan": draft_plan,
            "trace": [
                {
                    "round": state.get("rework_count", 0),
                    "agent": "supervisor",
                    "action": "synthesize",
                    "mode": "local",
                    "input": {
                        "audit_passed": audit["passed"],
                        "rework_count": state.get("rework_count", 0),
                    },
                    "tool_calls": [],
                    "output": {
                        "plan_status": draft_plan["status"],
                        "total_items": len(items),
                        "unresolved_count": len(unresolved),
                    },
                    "latency_ms": elapsed,
                }
            ],
        }

    async def human_review(state: RehabGraphState) -> dict[str, Any]:
        decision = interrupt(
            {
                "plan_id": state["plan_id"],
                "status": state["draft_plan"]["status"],
                "unresolved_issues": state["draft_plan"]["unresolved_issues"],
            }
        )
        return {
            "human_decision": decision,
            "trace": [
                {
                    "round": state.get("rework_count", 0),
                    "agent": "human_in_the_loop",
                    "action": decision.get("action", "unknown"),
                    "mode": "hitl",
                    "input": decision,
                    "tool_calls": [],
                    "output": {"resumed": True},
                    "latency_ms": 0.0,
                }
            ],
        }

    def route_after_human(
        state: RehabGraphState,
    ) -> Literal["prepare_partial_rerun", "__end__"]:
        decision = state.get("human_decision") or {}
        if decision.get("action") == "modify":
            return "prepare_partial_rerun"
        return END

    async def prepare_partial_rerun(state: RehabGraphState) -> dict[str, Any]:
        decision = state["human_decision"] or {}
        edit = decision.get("edit") or {}
        target = edit.get("target")
        if target == "schedule":
            targets = ["schedule_agent", "family_agent"]
        elif target == "medication":
            targets = ["medication_agent"]
        else:
            targets = ["family_agent"]
        return {
            "user_edit": edit,
            "targets": targets,
            "rework_count": 0,
            "audit_result": {"passed": True, "rework_round": 0, "issues": []},
        }

    builder = StateGraph(RehabGraphState)
    builder.add_node("supervisor_dispatch", supervisor_dispatch)
    builder.add_node("schedule_agent", schedule_agent)
    builder.add_node("medication_agent", medication_agent)
    builder.add_node("family_agent", family_agent)
    builder.add_node("audit_agent", audit_agent)
    builder.add_node("supervisor_rework", supervisor_rework)
    builder.add_node("supervisor_synthesize", supervisor_synthesize)
    builder.add_node("human_review", human_review)
    builder.add_node("prepare_partial_rerun", prepare_partial_rerun)

    builder.add_edge(START, "supervisor_dispatch")
    builder.add_conditional_edges(
        "supervisor_dispatch",
        route_to_specialists,
        ["schedule_agent", "medication_agent", "family_agent"],
    )
    builder.add_edge("schedule_agent", "audit_agent")
    builder.add_edge("medication_agent", "audit_agent")
    builder.add_edge("family_agent", "audit_agent")
    builder.add_conditional_edges(
        "audit_agent",
        route_after_audit,
        ["supervisor_rework", "supervisor_synthesize"],
    )
    builder.add_edge("supervisor_rework", "supervisor_dispatch")
    builder.add_edge("supervisor_synthesize", "human_review")
    builder.add_conditional_edges(
        "human_review",
        route_after_human,
        ["prepare_partial_rerun", END],
    )
    builder.add_edge("prepare_partial_rerun", "supervisor_dispatch")

    return builder.compile(checkpointer=checkpointer)
