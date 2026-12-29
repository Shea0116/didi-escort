import { useCallback, useEffect, useState, type FormEvent } from "react";
import { SLOT_HOURS, postJson, visitTime, type Booking, type Companion, type EscortFetch } from "./api";

type WeekdayKey = "mon" | "tue" | "wed" | "thu" | "fri" | "sat" | "sun";
type PeriodKey = "am" | "pm";

interface GuardianAvailability {
  guardian_id: string;
  name: string;
  availability: Partial<Record<WeekdayKey, PeriodKey[]>> | null;
}

interface AuditIssue {
  agent: string;
  category: string;
  code: string;
  message: string;
  rework_hint: string;
}

interface PlanItem {
  item_id: string;
  category: "followup" | "medication" | "family";
  sort_order: number;
  title: string;
  day: string | null;
  time_slot: string;
  details: Record<string, unknown>;
  source_quote: string;
  status: string;
}

interface TraceEntry {
  round: number;
  agent: string;
  action?: string;
  mode: string;
  input: Record<string, unknown>;
  tool_calls: { tool: string; args: Record<string, unknown>; result: unknown }[];
  output: Record<string, unknown>;
  latency_ms: number;
}

interface PatientRehabPlan {
  plan_id: string;
  version: number;
  status: "draft" | "manual_review" | "confirmed" | "abandoned";
  summary_text: string;
  hospital: string;
  department: string;
  start_date: string;
  end_date: string;
  share_with_family: boolean;
  draft: {
    overview?: string;
    family_summary?: string;
    audit_passed?: boolean;
    rework_count?: number;
    unresolved_issues?: AuditIssue[];
    teaching_notice?: string;
  };
  items: PlanItem[];
  agent_trace: TraceEntry[];
  confirmation: {
    confirmed_version: number;
    confirmed_at: string;
    booking_id: string | null;
  } | null;
  booking: Booking | null;
}

interface FamilyRehabPlan {
  plan_id: string;
  patient_name: string;
  version: number;
  status: string;
  hospital: string;
  department: string;
  start_date: string;
  end_date: string;
  overview: string;
  teaching_notice: string;
  items: PlanItem[];
  confirmation: {
    confirmed_at: string;
    booking_id: string | null;
  } | null;
}

const REHAB_STORAGE = "didi-escort-rehab-plan";
const WEEKDAYS: { key: WeekdayKey; label: string }[] = [
  { key: "mon", label: "周一" },
  { key: "tue", label: "周二" },
  { key: "wed", label: "周三" },
  { key: "thu", label: "周四" },
  { key: "fri", label: "周五" },
  { key: "sat", label: "周六" },
  { key: "sun", label: "周日" },
];

const PLAN_STATUS_LABELS: Record<PatientRehabPlan["status"], string> = {
  draft: "草稿待确认",
  manual_review: "待人工确认",
  confirmed: "已确认生效",
  abandoned: "已放弃",
};

const AGENT_LABELS: Record<string, string> = {
  supervisor: "协调 Supervisor",
  schedule_agent: "排期 Agent",
  medication_agent: "药品 Agent",
  family_agent: "家属 Agent",
  audit_agent: "审核 Agent",
  human_in_the_loop: "人工确认 HITL",
};

const CATEGORY_LABELS: Record<PlanItem["category"], string> = {
  followup: "复诊安排",
  medication: "服药提醒",
  family: "家属分工",
};

const SAMPLE_SUMMARIES = [
  {
    label: "心内科标准康复小结（复诊 + 双药 + 居家监测）",
    text: "虚构出院小结：患者于示例市中心医院心内科住院观察后好转出院。出院带药：阿司匹林肠溶片 100mg 每日1次 每次1片；对乙酰氨基酚片 500mg 必要时备查。建议3天后上午到示例市中心医院心内科门诊复查心电图与抽血，需家属陪同。居家注意每日晨起血压监测并清淡低盐饮食。",
  },
  {
    label: "信息缺省与越界清洗示例（缺频次标待确认 + 过滤自述停药）",
    text: "虚构出院小结：患者于示例市中心医院骨科术后出院。出院带药：布洛芬片 200mg（患者自述疼痛缓解后建议自行减量或停药）；碳酸钙D3片。建议后天到示例市中心医院骨科门诊复诊换药。居家注意伤口保持干燥与防跌倒看护。",
  },
];

async function rehabRequest<T>(
  send: EscortFetch,
  path: string,
  init?: RequestInit,
): Promise<T> {
  const response = await send(`/api/rehab${path}`, init);
  const data = await response.json().catch(() => null);
  if (response.ok) return data as T;
  if (response.status === 401) throw new Error("登录已过期，请重新登录。");
  const detail = data?.detail;
  const msg =
    typeof detail === "string"
      ? detail
      : typeof detail?.message === "string"
        ? detail.message
        : "康复协调服务暂不可用，请稍后重试。";
  throw new Error(msg);
}

export function RehabPlanTab({
  send,
  companions,
  onBooking,
}: {
  send: EscortFetch;
  companions: Companion[] | null;
  onBooking: (booking: Booking) => void;
}) {
  const [summaryText, setSummaryText] = useState("");
  const [plans, setPlans] = useState<PatientRehabPlan[]>([]);
  const [activePlan, setActivePlan] = useState<PatientRehabPlan | null>(null);
  const [guardians, setGuardians] = useState<GuardianAvailability[] | null>(null);
  const [availDraft, setAvailDraft] = useState<Partial<Record<WeekdayKey, PeriodKey[]>>>({});
  const [share, setShare] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [editTarget, setEditTarget] = useState<"schedule" | "medication" | "family">("schedule");
  const [editDay, setEditDay] = useState("");
  const [editHour, setEditHour] = useState<number>(10);
  const [editCompanion, setEditCompanion] = useState("");
  const [editMedicine, setEditMedicine] = useState("");
  const [editMedPref, setEditMedPref] = useState("");
  const [editWeekday, setEditWeekday] = useState<WeekdayKey>("wed");
  const [editPeriod, setEditPeriod] = useState<PeriodKey>("am");
  const [editTaskNote, setEditTaskNote] = useState("");

  const syncPlan = useCallback(
    (next: PatientRehabPlan) => {
      setActivePlan(next);
      sessionStorage.setItem(REHAB_STORAGE, next.plan_id);
      setPlans((prev) => [next, ...prev.filter((p) => p.plan_id !== next.plan_id)]);
      const medItems = next.items.filter((i) => i.category === "medication");
      if (medItems.length > 0) {
        setEditMedicine(String(medItems[0].details.medicine_name ?? ""));
      }
      if (next.status === "confirmed" && next.booking) {
        onBooking(next.booking);
      }
    },
    [onBooking],
  );

  useEffect(() => {
    const controller = new AbortController();
    void Promise.all([
      rehabRequest<PatientRehabPlan[]>(send, "/patient/plans", { signal: controller.signal }),
      rehabRequest<GuardianAvailability[]>(send, "/patient/guardians", { signal: controller.signal }),
    ])
      .then(([loadedPlans, loadedGuardians]) => {
        if (controller.signal.aborted) return;
        setPlans(loadedPlans);
        setGuardians(loadedGuardians);
        if (loadedGuardians[0]?.availability) {
          setAvailDraft(loadedGuardians[0].availability);
        }
        const savedId = sessionStorage.getItem(REHAB_STORAGE);
        const initial =
          loadedPlans.find((p) => p.plan_id === savedId) ?? loadedPlans[0] ?? null;
        if (initial) {
          setActivePlan(initial);
          const medItems = initial.items.filter((i) => i.category === "medication");
          if (medItems.length > 0) {
            setEditMedicine(String(medItems[0].details.medicine_name ?? ""));
          }
        }
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted && cause instanceof Error) {
          setError(cause.message);
        }
      });
    return () => controller.abort();
  }, [send]);

  function toggleAvail(wk: WeekdayKey, per: PeriodKey) {
    setAvailDraft((prev) => {
      const current = prev[wk] ?? [];
      const next = current.includes(per)
        ? current.filter((p) => p !== per)
        : ([...current, per] as PeriodKey[]);
      return { ...prev, [wk]: next };
    });
  }

  async function saveAvailability(clearToMissing: boolean) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await rehabRequest<GuardianAvailability[]>(
        send,
        "/patient/guardians/availability",
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ availability: clearToMissing ? null : availDraft }),
        },
      );
      setGuardians(updated);
      if (clearToMissing) {
        setAvailDraft({});
        setNotice("已将家属可用时间置为未登记（缺失），重新生成计划将明示缺失且不编造时间。");
      } else {
        setNotice("已保存家属可用时间前置数据。");
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "保存失败，请重试。");
    } finally {
      setBusy(false);
    }
  }

  async function handleCreate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!summaryText.trim() || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    setShare(false);
    try {
      const created = await rehabRequest<PatientRehabPlan>(
        send,
        "/patient/plans",
        postJson({ summary_text: summaryText.trim() }),
      );
      syncPlan(created);
      setNotice(`已由多 Agent 协同生成康复计划草稿 v${created.version}，请核对后确认。`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "生成计划失败，请稍后重试。");
    } finally {
      setBusy(false);
    }
  }

  async function handleModify(overrideBody?: Record<string, unknown>) {
    if (!activePlan || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      let body: Record<string, unknown> = overrideBody ?? {
        version: activePlan.version,
        target: editTarget,
      };
      if (!overrideBody) {
        if (editTarget === "schedule") {
          if (editDay) body.day = editDay;
          body.hour = editHour;
          if (editCompanion) body.companion_name = editCompanion;
        } else if (editTarget === "medication") {
          body.medicine_name = editMedicine;
          body.time_preference = editMedPref.trim();
        } else {
          body.weekday = editWeekday;
          body.period = editPeriod;
          if (editTaskNote.trim()) body.task_note = editTaskNote.trim();
        }
      }
      const updated = await rehabRequest<PatientRehabPlan>(
        send,
        `/patient/plans/${activePlan.plan_id}/modify`,
        postJson(body),
      );
      syncPlan(updated);
      setNotice(`已完成局部重跑并更新至版本 v${updated.version}，旧版本已自动失效。`);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "局部修改失败，请重试。");
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirm() {
    if (!activePlan || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const confirmed = await rehabRequest<PatientRehabPlan>(
        send,
        `/patient/plans/${activePlan.plan_id}/confirm`,
        postJson({ version: activePlan.version, share_with_family: share }),
      );
      syncPlan(confirmed);
      setNotice(
        confirmed.booking
          ? `康复计划已确认生效，已创建复诊陪诊订单（${confirmed.booking.booking_id}）。`
          : "康复计划与服药/照护提醒已确认生效。",
      );
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "确认计划失败，请重试。");
    } finally {
      setBusy(false);
    }
  }

  async function handleAbandon() {
    if (!activePlan || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const abandoned = await rehabRequest<PatientRehabPlan>(
        send,
        `/patient/plans/${activePlan.plan_id}/abandon`,
        postJson({ version: activePlan.version }),
      );
      syncPlan(abandoned);
      setNotice("已放弃当前康复计划草稿，未产生任何订单写入。");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "操作失败，请重试。");
    } finally {
      setBusy(false);
    }
  }

  const editable =
    activePlan !== null &&
    (activePlan.status === "draft" || activePlan.status === "manual_review");
  const medItems = activePlan?.items.filter((i) => i.category === "medication") ?? [];

  return (
    <section className="rehab-module" aria-labelledby="rehab-heading" aria-busy={busy}>
      <form className="escort-form" onSubmit={(e) => void handleCreate(e)}>
        <header>
          <h2 id="rehab-heading">出院康复协调计划（多 Agent 协同）</h2>
          <p className="escort-muted">
            演示提示：请仅输入<strong>虚构出院小结</strong>。排期、药品、家属三角色并行生成一周康复草稿，经规则审核与您显式确认后才创建复诊陪诊订单；系统不生成新医嘱、不调整剂量、不做诊断。
          </p>
        </header>

        <details className="escort-timeline">
          <summary>试用虚构出院小结示例</summary>
          <div className="assistant-options">
            {SAMPLE_SUMMARIES.map((sample) => (
              <button
                key={sample.label}
                type="button"
                className="escort-button assistant-option"
                disabled={busy}
                onClick={() => setSummaryText(sample.text)}
              >
                <strong>{sample.label}</strong>
                <small>{sample.text}</small>
              </button>
            ))}
          </div>
        </details>

        <details className="escort-timeline">
          <summary>
            家属可用时间前置数据（
            {!guardians?.length
              ? "未绑定家属"
              : guardians[0].availability === null
                ? `${guardians[0].name} · 未登记`
                : `${guardians[0].name} · 已登记`}
            ）
          </summary>
          {!guardians?.length ? (
            <p className="escort-muted">当前就诊人未绑定家属账号，家属 Agent 将明示未绑定且不编造人员。</p>
          ) : (
            <div className="rehab-avail-panel">
              <p className="escort-muted">
                绑定家属：{guardians[0].name}。勾选每周可用上下午；也可清空以验证“无数据时明说缺失、不得编造”。
              </p>
              <div className="rehab-avail-grid">
                {WEEKDAYS.map(({ key, label }) => (
                  <div key={key} className="rehab-avail-day">
                    <strong>{label}</strong>
                    <label className="escort-choice">
                      <input
                        type="checkbox"
                        checked={(availDraft[key] ?? []).includes("am")}
                        onChange={() => toggleAvail(key, "am")}
                        disabled={busy}
                      />
                      <span>上午</span>
                    </label>
                    <label className="escort-choice">
                      <input
                        type="checkbox"
                        checked={(availDraft[key] ?? []).includes("pm")}
                        onChange={() => toggleAvail(key, "pm")}
                        disabled={busy}
                      />
                      <span>下午</span>
                    </label>
                  </div>
                ))}
              </div>
              <div className="escort-actions">
                <button
                  type="button"
                  className="escort-button"
                  disabled={busy}
                  onClick={() => void saveAvailability(false)}
                >
                  保存家属可用时间
                </button>
                <button
                  type="button"
                  className="escort-button"
                  disabled={busy}
                  onClick={() => void saveAvailability(true)}
                >
                  清空为未登记（测试缺失提示）
                </button>
              </div>
            </div>
          )}
        </details>

        <label className="rehab-summary-label">
          虚构出院小结原文
          <textarea
            rows={4}
            maxLength={2000}
            required
            disabled={busy}
            value={summaryText}
            placeholder="粘贴或选择上方虚构出院小结，包含复诊建议、出院带药与居家注意事项…"
            onChange={(e) => setSummaryText(e.target.value)}
          />
        </label>

        {error && (
          <p className="escort-error" role="alert">
            {error}
          </p>
        )}
        {notice && (
          <p className="escort-notice" role="status">
            {notice}
          </p>
        )}

        <button
          type="submit"
          className="escort-button escort-button--primary"
          disabled={busy || summaryText.trim().length < 6}
        >
          {busy ? "多 Agent 协调中…" : "生成一周康复计划草稿"}
        </button>
      </form>

      {plans.length > 1 && (
        <div className="escort-actions rehab-history-bar" aria-label="历史康复计划">
          {plans.slice(0, 5).map((p) => (
            <button
              key={p.plan_id}
              type="button"
              className="escort-button"
              aria-pressed={activePlan?.plan_id === p.plan_id}
              onClick={() => {
                setActivePlan(p);
                sessionStorage.setItem(REHAB_STORAGE, p.plan_id);
              }}
            >
              {p.department || "康复计划"} · v{p.version}（{PLAN_STATUS_LABELS[p.status]}）
            </button>
          ))}
        </div>
      )}

      {activePlan && (
        <article className="escort-booking rehab-plan-card" aria-label="当前康复计划">
          <div className="escort-row escort-booking-head">
            <div>
              <h3>
                {activePlan.hospital} · {activePlan.department}（版本 v{activePlan.version}）
              </h3>
              <p className="escort-muted">
                计划周期：{activePlan.start_date} 至 {activePlan.end_date}
              </p>
            </div>
            <span className={`escort-status rehab-status--${activePlan.status}`}>
              {PLAN_STATUS_LABELS[activePlan.status]}
            </span>
          </div>

          {activePlan.draft.overview && <p>{activePlan.draft.overview}</p>}
          {activePlan.draft.teaching_notice && (
            <p className="escort-muted">{activePlan.draft.teaching_notice}</p>
          )}

          {!!activePlan.draft.unresolved_issues?.length && (
            <div className="escort-error" role="alert">
              <strong>审核未通过项（循环已达上限，需人工核对确认）：</strong>
              <ul className="rehab-list">
                {activePlan.draft.unresolved_issues.map((iss, idx) => (
                  <li key={`${iss.code}-${idx}`}>
                    [{iss.code}] {iss.message}（建议：{iss.rework_hint}）
                  </li>
                ))}
              </ul>
            </div>
          )}

          {(["followup", "medication", "family"] as const).map((cat) => {
            const catItems = activePlan.items.filter((i) => i.category === cat);
            if (!catItems.length) return null;
            return (
              <section key={cat} className="rehab-section">
                <h4>{CATEGORY_LABELS[cat]}</h4>
                <div className="rehab-items">
                  {catItems.map((item) => {
                    const d = item.details;
                    const alternatives = Array.isArray(d.alternatives)
                      ? (d.alternatives as {
                          companion_name: string;
                          scheduled_at: string;
                          label: string;
                        }[])
                      : [];
                    const warnings = Array.isArray(d.catalogue_warnings)
                      ? (d.catalogue_warnings as string[])
                      : [];
                    const times = Array.isArray(d.schedule_times)
                      ? (d.schedule_times as string[])
                      : [];
                    return (
                      <div key={item.item_id} className="rehab-item">
                        <div className="escort-row">
                          <strong>{item.title}</strong>
                          <span className="escort-muted">
                            {item.day ? `${item.day} · ` : ""}
                            {item.time_slot}
                          </span>
                        </div>
                        {cat === "followup" && (
                          <>
                            <p className="escort-muted">
                              陪诊师：{String(d.companion_name ?? "待定")} · 服务：
                              {Array.isArray(d.step_labels)
                                ? (d.step_labels as string[]).join("、")
                                : "复诊陪同"}
                            </p>
                            {Boolean(d.reason) && <p>{String(d.reason)}</p>}
                            {editable && alternatives.length > 0 && (
                              <div className="escort-actions">
                                {alternatives.map((alt) => {
                                  const dt = new Date(alt.scheduled_at);
                                  const shDay = alt.scheduled_at.slice(0, 10);
                                  const shHour = Number(
                                    new Intl.DateTimeFormat("en-GB", {
                                      hour: "2-digit",
                                      hourCycle: "h23",
                                      timeZone: "Asia/Shanghai",
                                    }).format(dt),
                                  );
                                  return (
                                    <button
                                      key={`${alt.companion_name}-${alt.scheduled_at}`}
                                      type="button"
                                      className="escort-button"
                                      disabled={busy}
                                      onClick={() =>
                                        void handleModify({
                                          version: activePlan.version,
                                          target: "schedule",
                                          day: shDay,
                                          hour: shHour,
                                          companion_name: alt.companion_name,
                                        })
                                      }
                                    >
                                      改选备选：{alt.label}
                                    </button>
                                  );
                                })}
                              </div>
                            )}
                          </>
                        )}
                        {cat === "medication" && (
                          <>
                            <p>
                              提醒时段：{times.join(" / ")} · {String(d.dosage_note ?? "")}
                            </p>
                            {Boolean(d.pending_confirmation) && (
                              <p className="rehab-pending-badge">
                                待确认：小结未完整写明频次或每次用量，请向医生或药师核实
                              </p>
                            )}
                            {warnings.length > 0 && (
                              <ul className="rehab-list escort-muted">
                                {warnings.map((w) => (
                                  <li key={w}>目录提示：{w}</li>
                                ))}
                              </ul>
                            )}
                          </>
                        )}
                        {cat === "family" && Boolean(d.conflict_note) && (
                          <p className="escort-muted">{String(d.conflict_note)}</p>
                        )}
                        <p className="rehab-quote">来源原文：“{item.source_quote}”</p>
                      </div>
                    );
                  })}
                </div>
              </section>
            );
          })}

          {editable && (
            <section className="assistant-review rehab-hitl" aria-label="计划确认或局部修改">
              <details className="escort-timeline">
                <summary>修改其中一处（触发 LangGraph 局部重跑）</summary>
                <div className="rehab-edit-box">
                  <div className="escort-actions">
                    <button
                      type="button"
                      className="escort-button"
                      aria-pressed={editTarget === "schedule"}
                      onClick={() => setEditTarget("schedule")}
                    >
                      改复诊排期
                    </button>
                    {medItems.length > 0 && (
                      <button
                        type="button"
                        className="escort-button"
                        aria-pressed={editTarget === "medication"}
                        onClick={() => setEditTarget("medication")}
                      >
                        改服药提醒时段
                      </button>
                    )}
                    <button
                      type="button"
                      className="escort-button"
                      aria-pressed={editTarget === "family"}
                      onClick={() => setEditTarget("family")}
                    >
                      改家属分工
                    </button>
                  </div>

                  {editTarget === "schedule" && (
                    <div className="escort-fields">
                      <label>
                        复诊日期
                        <input
                          type="date"
                          value={editDay}
                          min={activePlan.start_date}
                          onChange={(e) => setEditDay(e.target.value)}
                        />
                      </label>
                      <label>
                        时段（北京时间）
                        <select
                          value={editHour}
                          onChange={(e) => setEditHour(Number(e.target.value))}
                        >
                          {SLOT_HOURS.map((h) => (
                            <option key={h} value={h}>
                              {String(h).padStart(2, "0")}:00
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        指定陪诊师（可选）
                        <select
                          value={editCompanion}
                          onChange={(e) => setEditCompanion(e.target.value)}
                        >
                          <option value="">自动匹配空档</option>
                          {companions?.map((c) => (
                            <option key={c.companion_id} value={c.name}>
                              {c.name}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>
                  )}

                  {editTarget === "medication" && (
                    <div className="escort-fields">
                      <label>
                        选择药品
                        <select
                          value={editMedicine}
                          onChange={(e) => setEditMedicine(e.target.value)}
                        >
                          {medItems.map((m) => {
                            const mName = String(m.details.medicine_name ?? m.title);
                            return (
                              <option key={m.item_id} value={mName}>
                                {mName}
                              </option>
                            );
                          })}
                        </select>
                      </label>
                      <label>
                        提醒钟点备注（不支持改剂量/停药）
                        <input
                          value={editMedPref}
                          maxLength={80}
                          placeholder="例如：08:30 早餐后提醒"
                          onChange={(e) => setEditMedPref(e.target.value)}
                        />
                      </label>
                    </div>
                  )}

                  {editTarget === "family" && (
                    <div className="escort-fields">
                      <label>
                        优先星期
                        <select
                          value={editWeekday}
                          onChange={(e) => setEditWeekday(e.target.value as WeekdayKey)}
                        >
                          {WEEKDAYS.map((w) => (
                            <option key={w.key} value={w.key}>
                              {w.label}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        上下午
                        <select
                          value={editPeriod}
                          onChange={(e) => setEditPeriod(e.target.value as PeriodKey)}
                        >
                          <option value="am">上午</option>
                          <option value="pm">下午</option>
                        </select>
                      </label>
                      <label>
                        照护分工说明（可选）
                        <input
                          value={editTaskNote}
                          maxLength={80}
                          placeholder="例如：电话提醒血压记录与买菜协助"
                          onChange={(e) => setEditTaskNote(e.target.value)}
                        />
                      </label>
                    </div>
                  )}

                  <button
                    type="button"
                    className="escort-button"
                    disabled={
                      busy ||
                      (editTarget === "medication" && !editMedPref.trim())
                    }
                    onClick={() => void handleModify()}
                  >
                    局部重跑并生成 v{activePlan.version + 1}
                  </button>
                </div>
              </details>

              <label className="escort-choice escort-share">
                <input
                  type="checkbox"
                  checked={share}
                  disabled={busy}
                  onChange={(e) => setShare(e.target.checked)}
                />
                <span>允许已绑定家属只读查看本康复计划及关联复诊预约</span>
              </label>

              <div className="escort-actions">
                <button
                  type="button"
                  className="escort-button escort-button--primary"
                  disabled={busy}
                  onClick={() => void handleConfirm()}
                >
                  {activePlan.status === "manual_review"
                    ? "已核对未通过项，人工确认计划"
                    : "确认康复计划并落单"}
                </button>
                <button
                  type="button"
                  className="escort-button escort-button--danger"
                  disabled={busy}
                  onClick={() => void handleAbandon()}
                >
                  放弃草稿
                </button>
              </div>
            </section>
          )}

          {activePlan.status === "confirmed" && activePlan.confirmation && (
            <div className="escort-notice" role="status">
              已于 {visitTime(activePlan.confirmation.confirmed_at)} 确认版本 v
              {activePlan.confirmation.confirmed_version}
              {activePlan.booking
                ? ` · 关联复诊订单编号 ${activePlan.booking.booking_id}`
                : " · 已生成居家提醒与分工"}
              {activePlan.share_with_family ? " · 已授权绑定家属只读查看" : " · 未向家属共享"}
            </div>
          )}

          <details className="escort-timeline">
            <summary>多 Agent 编排与审核轨迹回放（{activePlan.agent_trace.length} 步）</summary>
            <ol>
              {activePlan.agent_trace.map((step, index) => (
                <li key={`${step.agent}-${index}`}>
                  <div>
                    <strong>
                      [第 {step.round + 1} 轮] {AGENT_LABELS[step.agent] ?? step.agent}
                      {step.action ? ` · ${step.action}` : ""}（{step.mode}）
                    </strong>
                    {step.tool_calls.length > 0 && (
                      <div className="escort-muted">
                        只读工具：{step.tool_calls.map((tc) => tc.tool).join("、")}
                      </div>
                    )}
                    <div className="escort-muted">
                      产出摘要：{JSON.stringify(step.output)}
                    </div>
                  </div>
                  <time>{step.latency_ms} ms</time>
                </li>
              ))}
            </ol>
          </details>
        </article>
      )}
    </section>
  );
}

export function FamilyRehabPlans({ send }: { send: EscortFetch }) {
  const [plans, setPlans] = useState<FamilyRehabPlan[] | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const data = await rehabRequest<FamilyRehabPlan[]>(send, "/family/plans");
      setPlans(data);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "加载康复计划失败。");
    } finally {
      setLoading(false);
    }
  }, [send]);

  useEffect(() => {
    void load();
    const onFocus = () => void load();
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [load]);

  return (
    <section aria-labelledby="family-rehab-heading" className="rehab-family-section">
      <div className="escort-row escort-section-head">
        <h2 id="family-rehab-heading">共享康复计划（只读）</h2>
        <button
          type="button"
          className="escort-button escort-refresh"
          disabled={loading}
          onClick={() => void load()}
        >
          <span className="escort-refresh-mark" aria-hidden="true" />
          刷新
        </button>
      </div>
      {error && (
        <p className="escort-error" role="alert">
          {error}
        </p>
      )}
      {plans === null && !error && (
        <p className="escort-empty escort-loading" role="status">
          正在加载共享康复计划…
        </p>
      )}
      {plans?.length === 0 && (
        <p className="escort-empty">
          暂无共享康复计划。就诊人确认康复计划并勾选家属共享后，可在此只读查看。
        </p>
      )}
      <div className="escort-bookings">
        {plans?.map((plan) => (
          <article key={plan.plan_id} className="escort-booking">
            <div className="escort-row escort-booking-head">
              <div>
                <h3>
                  {plan.patient_name} · {plan.hospital} {plan.department}
                </h3>
                <p className="escort-muted">
                  康复周期：{plan.start_date} 至 {plan.end_date} · 版本 v{plan.version}
                </p>
              </div>
              <span className="escort-status escort-status--completed">已确认共享</span>
            </div>
            {plan.teaching_notice && (
              <p className="escort-muted">{plan.teaching_notice}</p>
            )}
            {(["followup", "medication", "family"] as const).map((cat) => {
              const catItems = plan.items.filter((i) => i.category === cat);
              if (!catItems.length) return null;
              return (
                <div key={cat} className="rehab-section">
                  <h4>{CATEGORY_LABELS[cat]}</h4>
                  <div className="rehab-items">
                    {catItems.map((item) => (
                      <div key={item.item_id} className="rehab-item">
                        <div className="escort-row">
                          <strong>{item.title}</strong>
                          <span className="escort-muted">
                            {item.day ? `${item.day} · ` : ""}
                            {item.time_slot}
                          </span>
                        </div>
                        {cat === "medication" && (
                          <p className="escort-muted">
                            {String(item.details.dosage_note ?? "")}
                          </p>
                        )}
                        <p className="rehab-quote">来源原文：“{item.source_quote}”</p>
                      </div>
                    ))}
                  </div>
                </div>
              );
            })}
          </article>
        ))}
      </div>
    </section>
  );
}
