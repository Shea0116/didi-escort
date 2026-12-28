"""Order-bound service proposals, patient handoff and stateless family answers."""

import datetime as dt
import re
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.escort import BookingStatus, EscortStep
from app.services import booking_agent
from app.services import escort_service as escort
from app.services.booking_intent import STEP_LABELS

TERMS = {
    EscortStep.PAYMENT: r"缴费|交费|交钱|费交|付费|付款|交了费",
    EscortStep.EXAMINATION: r"检查|检验|化验",
    EscortStep.REGISTRATION: r"挂号|挂了号",
    EscortStep.MEDICINE_PICKUP: r"取药|拿药|取了药|拿了药|药取|药拿",
    EscortStep.COMMUNICATION: r"沟通",
    EscortStep.COMPANIONSHIP: r"陪伴",
}
MISMATCH = re.compile(
    "上一[个位单笔]|上个订单|上单|上一张|上一个|其他订单|前一单|其实还没|其实没有|另一[个位单笔]|别[人的]|说错|记错|弄错|搞错|不是这|不对|撤回"
)
WAIT = re.compile(
    "还在|排队|正在|没|未|不|等|将|准备|待|打算|需要|可能|如果|再|明天|吗|[?？]|尚|要|想|计划|差点|快|取消|失败|之前|好像|能否|询问|预约|别|差一点|以后|之后|才能|先去"
)
# A generic “完成” elsewhere in the sentence (e.g. 检查准备工作完成) is insufficient.
DONE = {
    EscortStep.PAYMENT: r"费交(?:完|好)?了|交了费|(?:缴费|付费|付款|交钱|交费)(?:办完|交完|缴完|付完|交好|付好|成功|完成|办好|办妥|已办|已完成|了)|已(?:经)?(?:缴费|交费|付款|付费)",
    EscortStep.EXAMINATION: r"(?:检查|检验|化验)(?:已|已经|都)?(?:做完|做好|做了|完成|结束|完了)|(?:完成了?|做完了?|做了)(?:检查|检验|化验)",
    EscortStep.REGISTRATION: r"挂了号|挂号(?:已)?(?:完成|办好|成功|挂完|了)|已挂号",
    EscortStep.MEDICINE_PICKUP: r"(?:取|拿)了药|药(?:取|拿)(?:完|好|到)?了|(?:取药|拿药)(?:已)?(?:完成|取完|拿完|了)|已(?:取药|拿药)",
    EscortStep.COMMUNICATION: r"沟通(?:已)?(?:完成|完了|好了|结束)|已沟通",
    EscortStep.COMPANIONSHIP: r"陪伴(?:已)?(?:完成|结束|完了)|已陪伴",
}
STOP = re.compile("没做成|未执行|做不了|没法|无法|停机|故障|坏了|改期|停诊|中断|取消了|未能|没办成")


def extract(text: str) -> list[dict]:
    """Only unambiguous affirmative clauses can produce completed items."""
    findings = {}
    for quote in re.split(r"[，,。；;\n]|然后|但是|不过", text):
        mentioned = [step for step, pattern in TERMS.items() if re.search(pattern, quote)]
        for step in mentioned:
            status = "waiting_or_in_progress"
            if len(mentioned) == 1 and not re.search("吗|[?？]|如果|可能", quote):
                if STOP.search(quote) or ("没做" in quote and STOP.search(text)):
                    status = "not_executed"
                elif re.search(DONE[step], quote) and not WAIT.search(quote):
                    status = "completed"
            if step in findings:
                status = "waiting_or_in_progress"
            findings[step] = {
                "step": step,
                "execution_status": status,
                "source_quote": quote.strip(),
            }
    return list(findings.values())


async def preview(
    session: AsyncSession, actor: uuid.UUID, booking_id: uuid.UUID, text: str, now: dt.datetime
) -> dict:
    order, _, _ = await escort.locked_booking(session, booking_id, actor)
    if order.status != BookingStatus.IN_SERVICE or order.interruption:
        raise escort.EscortError(409, "只能为进行中的陪诊整理记录。")
    order.record_proposal = None
    if MISMATCH.search(text):
        return {"order_mismatch_warning": True, "items": [], "proposal_id": None}
    done = {e["step"] for e in order.events if e["action"] == "step"}
    items = extract(text)
    actions = {}
    for item in items:
        step = item["step"]
        status = item["execution_status"]
        item["in_scope"] = step in order.steps
        item["recorded"] = step in done
        if item["in_scope"] and step not in done and status != "waiting_or_in_progress":
            actions[step] = "step" if status == "completed" else "exception"
    proposal_id = None
    if actions:
        proposal_id = str(uuid.uuid4())
        reason = (
            "设备故障"
            if re.search("故障|停机|坏了", text)
            else "门诊安排变更"
            if re.search("改期|停诊", text)
            else "现场未能执行"
        )
        # Quotes are only returned to the operator, never persisted on a shared timeline.
        order.record_proposal = {
            "id": proposal_id,
            "actions": actions,
            "reason": reason,
            "expires": (now + dt.timedelta(minutes=15)).isoformat(),
        }
    return {"order_mismatch_warning": False, "items": items, "proposal_id": proposal_id}


async def confirm(
    session: AsyncSession,
    actor: uuid.UUID,
    booking_id: uuid.UUID,
    proposal_id: uuid.UUID,
    steps: list[EscortStep],
    now: dt.datetime,
) -> escort.BookingView:
    order, patient, companion = await escort.locked_booking(session, booking_id, actor)
    proposal = order.record_proposal
    if (
        not proposal
        or proposal["id"] != str(proposal_id)
        or order.interruption
        or order.status != BookingStatus.IN_SERVICE
        or now >= dt.datetime.fromisoformat(proposal["expires"])
    ):
        raise escort.EscortError(409, "预览已失效，请核对订单并重新整理。")
    selected = set(steps)
    actions = proposal["actions"]
    if not selected.issubset(actions) or not selected.issubset(order.steps):
        raise escort.EscortError(422, "只能确认本次预览中可记录的预约环节。")
    stopped = [s for s in selected if actions[s] == "exception"]
    if len(stopped) > 1:
        raise escort.EscortError(422, "请选择一个导致本次服务中断的环节。")
    for step in order.steps:
        if step in selected and actions[step] == "step":
            escort._apply_action(order, "step", EscortStep(step), now=now)
    if stopped:
        event = escort._event("exception", step=stopped[0], now=now)
        event.update(reason=proposal["reason"], responsible="patient")
        order.interruption = {**event, "result": "pending"}
        order.events = [*order.events, event]
    order.record_proposal = None
    return escort._view(order, patient, companion)


async def resolve(
    session: AsyncSession,
    patient_id: uuid.UUID,
    booking_id: uuid.UUID,
    scheduled_at: dt.datetime | None,
    now: dt.datetime,
) -> dict:
    order, patient, companion = await escort.locked_booking(
        session, booking_id, patient_id, patient=True
    )
    issue = order.interruption
    if not issue or issue["result"] != "pending" or order.status != BookingStatus.IN_SERVICE:
        raise escort.EscortError(409, "这笔预约没有待处理的中断，请刷新查看。")
    result = "close"
    thread_id = None
    if scheduled_at:
        slot = scheduled_at.astimezone(escort.SHANGHAI)
        slots = await escort.list_available_slots(session, slot.date(), now)
        if slot not in slots.get(order.companion_id, []):
            raise escort.EscortError(409, "该陪诊师在此时段不可约，请另选未来的空档。")
        done = {e["step"] for e in order.events if e["action"] == "step"}
        steps = [EscortStep(s) for s in order.steps if s not in done]
        thread = booking_agent.new_thread(session, patient_id)
        await session.flush()
        thread.state = booking_agent.Needs(
            hospital=order.hospital,
            department=order.department,
            steps=steps,
            day=slot.date(),
            hour=slot.hour,
            companion=companion,
            companion_rule="required",
        ).model_dump(mode="json")
        await booking_agent._stage(
            session,
            thread,
            booking_agent.Choice(
                hospital=order.hospital,
                department=order.department,
                steps=steps,
                scheduled_at=slot,
                companion_name=companion,
                companion_id=order.companion_id,
            ),
            now,
        )
        thread_id = str(thread.thread_id)
        result = "rebook"
    order.status = BookingStatus.INTERRUPTED
    order.interruption = {**issue, "result": result, "resolved_at": now.isoformat()}
    if thread_id:
        order.interruption["thread_id"] = thread_id
    order.events = [*order.events, escort._event("resolve", now=now)]
    return {"booking": escort._view(order, patient, companion), "thread_id": thread_id}


NO_ACCESS = "当前无法读取共享记录。"
LABELS = {
    "booked": "已提交预约",
    "accept": "陪诊师已接单",
    "start": "已会合并开始陪诊",
    "finish": "陪诊已完成",
    "cancel": "预约已取消",
    "decline": "陪诊师已拒单",
    "resolve": "就诊人已处理，本次服务中断结束",
}


def evidence(order: escort.BookingView, query: str) -> dict:
    facts = []
    for event in order.events:
        action = event["action"]
        label = LABELS.get(action)
        if action == "step":
            label = f"{STEP_LABELS[event['step']]}已记录"
        if action == "exception":
            label = f"{STEP_LABELS[event['step']]}未执行（{event['reason']}）"
            if order.pending_interruption:
                label += "，待就诊人选择结束或重新预约"
        if label:
            facts.append({"action": action, "at": event["at"], "label": label})
    if not re.search("全部|过程|记录|历史|检查|缴费|取药|挂号|沟通|陪伴|还剩", query):
        facts = facts[-1:]
    return {
        "booking_id": order.booking_id,
        "hospital": order.hospital,
        "department": order.department,
        "facts": facts,
    }


async def family_answer(
    session: AsyncSession, guardian: uuid.UUID, query: str, booking_id: uuid.UUID | None
) -> dict:
    denied = {"message": NO_ACCESS, "sources": []}
    visible = await escort.list_family(session, guardian)
    ids = {o.booking_id for o in visible if not booking_id or o.booking_id == booking_id}
    if not ids:
        return denied
    # Rebuild from the final authorized read, even if only the event list changed.
    current = await escort.list_family(session, guardian)
    sources = [evidence(o, query) for o in current if o.booking_id in ids]
    if not sources:
        return denied
    message = f"本次可查看 {len(sources)} 笔共享预约。"
    if re.search("医生|见诊|检查|结果|报告|病情|诊断|药|剂量", query):
        message += "陪诊记录无法确认是否见到医生，也无法提供检查结果或用药建议。"
    return {"message": message, "sources": sources}
