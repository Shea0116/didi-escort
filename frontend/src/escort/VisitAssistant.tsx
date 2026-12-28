import { useEffect, useRef, useState } from "react";
import { STEPS, postJson, visitRequest, visitTime, type Booking, type EscortFetch, type Step } from "./api";
import { errorText } from "./api";

type Props = { booking: Booking; send: EscortFetch; onUpdate: (next: Booking) => void };
type Item = {
  step: Step; source_quote: string; in_scope: boolean; recorded: boolean;
  execution_status: "completed" | "not_executed" | "waiting_or_in_progress";
};
type Preview = { proposal_id: string | null; order_mismatch_warning: boolean; items: Item[] };

function note(item: Item) {
  if (!item.in_scope) return "不在本次预约内";
  if (item.recorded) return "已记录";
  if (item.execution_status === "waiting_or_in_progress") return "等待中或未确认，不打卡";
  return "";
}

export function RecordAssistant({ booking, send, onUpdate }: Props) {
  const [text, setText] = useState("");
  const [preview, setPreview] = useState<Preview>();
  const [steps, setSteps] = useState<Step[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const path = "/staff/bookings/" + booking.booking_id;
  const interrupted = preview?.items.some(i => steps.includes(i.step) && i.execution_status === "not_executed");

  async function review() {
    setBusy(true);
    setError("");
    setSteps([]);
    setPreview(undefined);
    try {
      setPreview(await visitRequest<Preview>(send, path + "/preview", postJson({ message: text })));
    } catch (cause) { setError(errorText(cause)); }
    finally { setBusy(false); }
  }

  async function save() {
    setBusy(true);
    setError("");
    try {
      onUpdate(await visitRequest<Booking>(send, path + "/confirm", postJson({ proposal_id: preview?.proposal_id, steps })));
      setText("");
      setPreview(undefined);
    } catch (cause) { setError(errorText(cause)); }
    finally { setBusy(false); }
  }

  return <div className="assistant-compose visit-record">
    <label>整理服务记录
      <textarea value={text} maxLength={400} rows={2} disabled={busy}
        placeholder="例如，费交了，检查还在等"
        onChange={event => { setText(event.target.value); setPreview(undefined); setError(""); }} />
    </label>
    <button className="escort-button" type="button" disabled={busy || !text.trim()} onClick={review}>预览记录</button>
    {preview && <div className="assistant-options" aria-live="polite">
      {preview.order_mismatch_warning ? <p className="escort-error">可能说错了订单，已暂停记录。请核对就诊人后重新输入。</p>
        : !preview.items.length && <p>未识别到预约环节，请写明具体服务和进展。</p>}
      {preview.items.map(item => {
        const disabled = note(item);
        return <label key={item.step} className="escort-choice">
          <input type="checkbox" disabled={busy || !!disabled} checked={steps.includes(item.step)}
            onChange={event => setSteps(event.target.checked ? [...steps, item.step] : steps.filter(s => s !== item.step))} />
          <span><strong>{STEPS[item.step]} · {disabled || (item.execution_status === "completed" ? "记录完成" : "未执行，上报中断")}</strong>
            <small>“{item.source_quote}”</small></span>
        </label>;
      })}
      {interrupted && <p>上报后将停止本单打卡，由就诊人决定是否重约。请同时勾选已完成的环节。</p>}
      {preview.proposal_id && <button className="escort-button escort-button--primary" type="button"
        disabled={busy || !steps.length} onClick={save}>{interrupted ? "确认记录并上报中断" : "确认记录所选环节"}</button>}
    </div>}
    {error && <p role="alert" className="escort-error">{error}</p>}
  </div>;
}

export function ResolveVisit({ booking, send, onUpdate, resume }: Props & { resume: (id: string) => void }) {
  const [action, setAction] = useState<"close" | "rebook">();
  const [date, setDate] = useState("");
  const [hour, setHour] = useState("10:00");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function confirm() {
    setBusy(true);
    setError("");
    try {
      const result = await visitRequest<{ booking: Booking; thread_id: string | null }>(
        send, "/patient/bookings/" + booking.booking_id + "/resolve",
        postJson({ action, scheduled_at: action === "rebook" ? date + "T" + hour + ":00+08:00" : undefined }),
      );
      onUpdate(result.booking);
      if (result.thread_id) resume(result.thread_id);
    } catch (cause) { setError(errorText(cause)); }
    finally { setBusy(false); }
  }
  return <div className="assistant-options">
    <div className="escort-actions">
      <button type="button" className="escort-button" disabled={busy} aria-pressed={action === "close"} onClick={() => setAction("close")}>结束本次陪诊</button>
      <button type="button" className="escort-button" disabled={busy} aria-pressed={action === "rebook"} onClick={() => setAction("rebook")}>重约剩余环节</button>
    </div>
    {action === "rebook" && <>
      <p>沿用原陪诊师。原单将以中断结束，新预约需在对话预约中另行确认。</p>
      <div className="escort-fields visit-slot">
        <label>就医日期<input type="date" value={date} onChange={e => setDate(e.target.value)} /></label>
        <label>北京时间<select value={hour} onChange={e => setHour(e.target.value)}>
          {["08:00", "10:00", "13:00", "15:00"].map(t => <option key={t}>{t}</option>)}
        </select></label>
      </div>
    </>}
    {action && <button type="button" className="escort-button escort-button--primary"
      disabled={busy || (action === "rebook" && !date)} onClick={confirm}>
      {action === "close" ? "确认结束，不再重约" : "结束本单并生成重约草稿"}
    </button>}
    {error && <p className="escort-error" role="alert">{error}</p>}
  </div>;
}

type Answer = { message: string; sources: {
  booking_id: string; hospital: string; department: string; facts: { at: string; label: string }[];
}[] };

export function FamilyQuestions({ send, reload, items }: {
  send: EscortFetch; reload: () => Promise<void>; items: Booking[] | null;
}) {
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [answer, setAnswer] = useState<Answer>();
  const [error, setError] = useState("");
  const current = useRef<AbortController | null>(null);
  useEffect(() => {
    const reset = () => {
      current.current?.abort();
      setBusy(false);
      setAnswer(undefined);
      void reload();
    };
    window.addEventListener("focus", reset);
    return () => { window.removeEventListener("focus", reset); current.current?.abort(); };
  }, [reload]);

  async function ask() {
    const controller = new AbortController();
    current.current = controller;
    setBusy(true);
    setError("");
    setAnswer(undefined);
    try {
      const next = await visitRequest<Answer>(send, "/family/ask", { ...postJson({ message: query }), signal: controller.signal });
      await reload();
      if (!controller.signal.aborted) { setAnswer(next); setQuery(""); }
    } catch (cause) {
      if (!controller.signal.aborted) { setError(errorText(cause)); await reload(); }
    } finally { if (!controller.signal.aborted) setBusy(false); }
  }
  const valid = answer && answer.sources.every(source => items?.some(b => b.booking_id === source.booking_id &&
    source.facts.at(-1)?.at === b.events.at(-1)?.at));
  return <form className="escort-form family-query" onSubmit={e => { e.preventDefault(); void ask(); }}>
    <label><span>询问共享进度</span>
      <input value={query} maxLength={400} disabled={busy} placeholder="例如：家人见到医生了吗？"
        onChange={e => { setQuery(e.target.value); setAnswer(undefined); }} />
    </label>
    <button className="escort-button escort-button--primary" disabled={busy || !query.trim()}>{busy ? "查询中…" : "查询进度"}</button>
    {valid && <div className="assistant-options" role="status">
      <p>{answer.message}</p>
      {answer.sources.map(s => <div key={s.booking_id}>
        <strong>{s.hospital} · {s.department}</strong>
        {s.facts.map((f, i) => <p key={i}><time className="escort-muted" dateTime={f.at}>{visitTime(f.at)}</time>　{f.label}</p>)}
      </div>)}
    </div>}
    {error && <p role="alert" className="escort-error">{error}</p>}
  </form>;
}
