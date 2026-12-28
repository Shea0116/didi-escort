import { useEffect, useRef, useState, type FormEvent } from "react";
import { STEPS, postJson, type Booking, type EscortFetch, type Step } from "./api";

type Choice = {
  kind: "book" | "cancel";
  hospital: string;
  department: string;
  scheduled_at: string;
  companion_name: string;
  steps: Step[];
};

type Draft = { id: string; version: number; expires_at: string; choice: Choice };
type Thread = {
  thread_id: string;
  revision: number;
  message: string;
  choices?: Choice[];
  cancel_choices?: Choice[];
  draft?: Draft;
  booking?: Booking;
  confirmed?: boolean;
};

export const STORAGE = "didi-escort-agent-thread";
const BASE = "/api/agent/patient";
const dateTime = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "long", day: "numeric",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const examples = [
  "明天去示例市中心医院全科门诊，需要检查陪同。只找刘晓芸，最好八点。",
  "明早去示例市中心医院全科门诊，需要缴费协助。只能八点，最好找刘晓芸。",
];

class AssistantError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

async function requestThread(send: EscortFetch, path: string, init?: RequestInit): Promise<Thread> {
  const response = await send(BASE + path, init);
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new AssistantError(data?.detail?.message ?? "暂时无法处理，请重试。", response.status);
  }
  return data as Thread;
}

function ConfirmCard({
  draft, pending, onConfirm,
}: {
  draft: Draft;
  pending: boolean;
  onConfirm: (draft: Draft, share: boolean) => void;
}) {
  const [share, setShare] = useState(false);
  const choice = draft.choice;
  return (
    <section className="assistant-review" aria-label={choice.kind === "cancel" ? "取消确认" : "预约确认"}>
      <h3>{choice.kind === "cancel" ? "核对要取消的预约" : "核对陪诊安排"}</h3>
      <dl className="escort-booking-meta">
        <div><dt>医院与科室</dt><dd>{choice.hospital} · {choice.department}</dd></div>
        <div><dt>时间（北京时间）</dt><dd><time dateTime={choice.scheduled_at}>{dateTime.format(new Date(choice.scheduled_at))}</time></dd></div>
        <div><dt>陪诊师</dt><dd>{choice.companion_name}</dd></div>
        <div><dt>服务环节</dt><dd>{choice.steps.map((step) => STEPS[step]).join("、")}</dd></div>
      </dl>
      {choice.kind === "book" && (
        <label className="escort-choice escort-share">
          <input type="checkbox" checked={share} disabled={pending} onChange={(event) => setShare(event.target.checked)} />
          <span>允许已绑定家属查看本次陪诊进度</span>
        </label>
      )}
      <button type="button"
        className={`escort-button ${choice.kind === "cancel" ? "escort-button--danger" : "escort-button--primary"}`}
        disabled={pending} onClick={() => onConfirm(draft, share)}>
        {choice.kind === "cancel" ? "确认取消预约" : "确认预约"}
      </button>
    </section>
  );
}

export function BookingAssistant({ send, onBooking, hidden }: {
  send: EscortFetch;
  onBooking: (booking: Booking) => void;
  hidden: boolean;
}) {
  const [thread, setThread] = useState<Thread>();
  const [input, setInput] = useState("");
  const [lastInput, setLastInput] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [restoring, setRestoring] = useState(true);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const activeRequest = useRef(false);

  useEffect(() => {
    const id = sessionStorage.getItem(STORAGE);
    const controller = new AbortController();
    if (!id) {
      setRestoring(false);
      return;
    }
    void requestThread(send, `/threads/${id}`, { signal: controller.signal })
      .then((saved) => { if (!controller.signal.aborted) setThread(saved); })
      .catch((cause: unknown) => {
        if (controller.signal.aborted) return;
        if (cause instanceof AssistantError && cause.status === 404) sessionStorage.removeItem(STORAGE);
        else setError("暂时无法恢复对话。可以刷新后重试。");
      })
      .finally(() => { if (!controller.signal.aborted) setRestoring(false); });
    return () => controller.abort();
  }, [send]);

  async function run(action: () => Promise<Thread>) {
    if (activeRequest.current) return false;
    activeRequest.current = true;
    setPending(true);
    setError("");
    try {
      const next = await action();
      sessionStorage.setItem(STORAGE, next.thread_id);
      setThread(next);
      if (next.booking && next.confirmed) onBooking(next.booking);
      return true;
    } catch (cause) {
      setError(cause instanceof AssistantError ? cause.message : "连接中断，请重试。重复确认同一张卡不会重复下单。");
      if (cause instanceof AssistantError && cause.status === 409 && thread) {
        const latest = await requestThread(send, `/threads/${thread.thread_id}`).catch(() => null);
        if (latest) setThread(latest);
      }
      return false;
    } finally {
      activeRequest.current = false;
      setPending(false);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const message = input.trim();
    if (!message) return;
    const ok = await run(async () => {
      const current = thread ?? await requestThread(send, "/threads", postJson());
      sessionStorage.setItem(STORAGE, current.thread_id);
      setThread(current);
      return requestThread(send, `/threads/${current.thread_id}/chat`, postJson({
        revision: current.revision, message,
      }));
    });
    if (ok) {
      setLastInput(message);
      setInput("");
      inputRef.current?.focus();
    }
  }

  function choose(index: number, kind: Choice["kind"]) {
    if (!thread) return;
    void run(() => requestThread(send, `/threads/${thread.thread_id}/choices`, postJson({
      revision: thread.revision, index, kind,
    })));
  }

  function abandon() {
    if (!thread) return;
    void run(() => requestThread(send, `/threads/${thread.thread_id}/abandon`, postJson({
      revision: thread.revision,
    })));
  }

  function renderChoices(choices: Choice[], kind: Choice["kind"]) {
    return choices.map((choice, index) => (
      <button className="escort-button assistant-option" type="button"
        key={`${kind}-${index}`} disabled={pending} onClick={() => choose(index, kind)}>
        <strong>{kind === "cancel" ? `选择取消 · ${choice.hospital}` : choice.companion_name}</strong>
        <span>{kind === "cancel" ? `${choice.companion_name} · ` : ""}{dateTime.format(new Date(choice.scheduled_at))}</span>
      </button>
    ));
  }

  return (
    <section className="escort-form booking-assistant" hidden={hidden}
      aria-labelledby="assistant-heading" aria-busy={pending || restoring}>
      <header>
        <h2 id="assistant-heading">对话预约助手</h2>
        <p className="escort-muted">支持复用本人历史预约、查询空档和确认陪诊安排。</p>
      </header>
      <div className="assistant-response" aria-live="polite">
        {lastInput && <p className="assistant-request">{lastInput}</p>}
        <p>{restoring ? "正在恢复预约对话…" : pending ? "正在处理…" : thread?.message ?? "您这次想怎么安排陪诊？"}</p>
        {thread?.booking && thread.confirmed && <p className="escort-notice">订单编号 <code>{thread.booking.booking_id}</code></p>}
      </div>
      {!thread && !restoring && (
        <details className="escort-timeline">
          <summary>试用示例</summary>
          <div className="assistant-options">
            {examples.map((example) => (
              <button key={example} className="escort-button assistant-option" type="button" onClick={() => {
                setInput(example);
                inputRef.current?.focus();
              }}>{example}</button>
            ))}
          </div>
        </details>
      )}
      {thread?.choices?.length ? <div className="assistant-options">{renderChoices(thread.choices, "book")}</div> : null}
      {thread?.cancel_choices?.length ? <div className="assistant-options">{renderChoices(thread.cancel_choices, "cancel")}</div> : null}
      {thread?.draft && (
        <ConfirmCard key={thread.draft.id} draft={thread.draft} pending={pending}
          onConfirm={(draft, share) => void run(() => requestThread(send, `/drafts/${draft.id}/confirm`, postJson({
            version: draft.version, share_with_family: share,
          })))} />
      )}
      {error && <p className="escort-error" role="alert">{error}</p>}
      <form className="assistant-compose" onSubmit={(event) => void submit(event)}>
        <label>预约需求
          <textarea ref={inputRef} rows={3} maxLength={600} value={input} readOnly={pending || restoring}
            placeholder="例如：明早去复诊，找上次那位陪诊师。"
            onChange={(event) => setInput(event.target.value)} />
        </label>
        <div className="escort-actions">
          <button type="submit" className="escort-button escort-button--primary" disabled={pending || restoring || !input.trim()}>发送</button>
          {(thread?.draft || !!thread?.choices?.length) && (
            <button type="button" className="escort-button" onClick={abandon} disabled={pending}>放弃草稿</button>
          )}
        </div>
      </form>
    </section>
  );
}
