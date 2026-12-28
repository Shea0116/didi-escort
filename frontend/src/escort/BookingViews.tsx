import { RecordAssistant } from "./VisitAssistant";
export { errorText } from "./api";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import {
  errorText, STATUSES, STEPS, VisitError, visitRequest, visitTime, postJson,
  type Action, type Booking, type EscortFetch, type Step,
} from "./api";

const EVENT_LABELS = {
  booked: "提交预约",
  accept: "陪诊师接单",
  decline: "陪诊师拒单",
  start: "确认会合并开始陪诊",
  resolve: "就诊人已处理，服务中断结束",
  finish: "完成陪诊",
  cancel: "取消预约",
};

function eventLabel(event: Booking["events"][number]): string {
  if (event.action === "exception") return (event.step ? STEPS[event.step] : "服务") + "未执行 · " + event.reason;
  return event.action === "step" ? (event.step ? STEPS[event.step] : "记录服务环节") : EVENT_LABELS[event.action];
}

export function useBookings(send: EscortFetch, path: string) {
  const [items, setItems] = useState<Booking[] | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const currentRequest = useRef<AbortController | null>(null);
  const reload = useCallback(async () => {
    currentRequest.current?.abort();
    const controller = new AbortController();
    currentRequest.current = controller;
    setLoading(true);
    setError("");
    try {
      const next = await visitRequest<Booking[]>(send, path, { signal: controller.signal });
      if (!controller.signal.aborted) setItems(next);
    } catch (cause) {
      if (!controller.signal.aborted) {
        if (path === "/family/bookings" || (cause instanceof VisitError && cause.status < 500)) setItems(null);
        setError(errorText(cause));
      }
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }, [path, send]);

  useEffect(() => {
    void reload();
    return () => currentRequest.current?.abort();
  }, [reload]);

  function apply(booking: Booking) {
    currentRequest.current?.abort();
    setLoading(false);
    setItems((previous) => [
      ...(!previous?.some((item) => item.booking_id === booking.booking_id) ? [booking] : []),
      ...(previous ?? []).map((item) => item.booking_id === booking.booking_id ? booking : item),
    ]);
  }

  return { items, error, loading, reload, apply };
}

export function Refresh({
  reload,
  loading,
}: {
  reload: () => Promise<void>;
  loading: boolean;
}) {
  return (
    <button className="escort-button escort-refresh" type="button" onClick={() => void reload()} disabled={loading}>
      <span className="escort-refresh-mark" aria-hidden="true" />
      {loading ? "更新中…" : "刷新进度"}
    </button>
  );
}

export function BookingList({
  items, error, empty, children,
}: {
  items: Booking[] | null;
  error: string;
  empty: string;
  children: (booking: Booking) => ReactNode;
}) {
  return (
    <>
      {error && <p role="alert" className="escort-error">{error}</p>}
      {items === null && !error && <p role="status" className="escort-empty escort-loading">正在加载预约…</p>}
      {items?.length === 0 && <p className="escort-empty">{empty}</p>}
      {items && <div className="escort-bookings">{items.map(children)}</div>}
    </>
  );
}

export function BookingCard({
  booking,
  showPatient = false,
  children,
}: {
  booking: Booking;
  showPatient?: boolean;
  children?: ReactNode;
}) {
  const done = new Set(booking.events.filter((event) => event.action === "step").map((event) => event.step));
  return (
    <article className="escort-booking">
      <div className="escort-row escort-booking-head">
        <h3>{booking.hospital}</h3>
        <span className={`escort-status escort-status--${booking.pending_interruption ? "interrupted" : booking.status}`}>
          {booking.pending_interruption ? "服务中断" : STATUSES[booking.status]}
        </span>
      </div>
      <dl className="escort-booking-meta">
        <div><dt>就诊科室</dt><dd>{booking.department}</dd></div>
        <div><dt>预约时间</dt><dd><time dateTime={booking.scheduled_at}>{visitTime(booking.scheduled_at)}</time></dd></div>
        {showPatient && <div><dt>就诊人</dt><dd>{booking.patient_name}</dd></div>}
        <div><dt>陪诊师</dt><dd>{booking.companion_name}</dd></div>
      </dl>
      <ul className="escort-steps" aria-label="预约环节">
        {booking.steps.map((step) => (
          <li key={step} data-done={done.has(step)}>
            {STEPS[step]}{done.has(step) && <span>已记录</span>}
          </li>
        ))}
      </ul>
      {booking.pending_interruption && <p className="escort-error">
        {eventLabel(booking.events[booking.events.length - 1])}，待就诊人处理。
      </p>}
      <details className="escort-timeline">
        <summary>服务记录</summary>
        <ol>
          {booking.events.map((event, index) => (
            <li key={`${event.action}-${event.at}-${index}`}>
              <span>{eventLabel(event)}</span>
              <time dateTime={event.at}>{visitTime(event.at)}</time>
            </li>
          ))}
        </ol>
      </details>
      {children}
    </article>
  );
}

export function BookingActions({
  booking, send, mode, onUpdate,
}: {
  booking: Booking;
  send: EscortFetch;
  mode: "patient" | "staff";
  onUpdate: (next: Booking) => void;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [manual, setManual] = useState(false);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const done = new Set(booking.events.filter(e => e.action === "step").map((event) => event.step));
  const todo = booking.steps.filter((step) => !done.has(step));

  async function update(action: Action | "cancel", step?: Step) {
    setPending(true);
    setError("");
    const id = encodeURIComponent(booking.booking_id);
    try {
      const next = action === "cancel"
        ? await visitRequest<Booking>(send, `/patient/bookings/${id}/cancel`, postJson())
        : await visitRequest<Booking>(send, `/staff/bookings/${id}/actions`, postJson({ action, step, met: action === "start" }));
      onUpdate(next);
      setConfirmCancel(false);
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setPending(false);
    }
  }

  const canCancel = booking.status === "requested" || booking.status === "accepted";
  return (
    <>
      {error && <p className="escort-error" role="alert">{error}</p>}
      {mode === "patient" && canCancel && (
        <div className="escort-actions">
          {confirmCancel ? (
            <>
              <button className="escort-button escort-button--danger" type="button" disabled={pending} onClick={() => void update("cancel")}>
                {pending ? "正在取消…" : "确认取消预约"}
              </button>
              <button className="escort-button" type="button" disabled={pending} onClick={() => setConfirmCancel(false)}>保留预约</button>
            </>
          ) : (
            <button className="escort-button" type="button" onClick={() => setConfirmCancel(true)}>取消预约</button>
          )}
        </div>
      )}
      {mode === "staff" && booking.status === "in_service" && !booking.pending_interruption && todo.length > 0 && (
        <>
          <div className="escort-filters" role="group" aria-label="记录方式">
            <button type="button" className="escort-button" aria-pressed={!manual} disabled={pending} onClick={() => setManual(false)}>整理口述</button>
            <button type="button" className="escort-button" aria-pressed={manual} disabled={pending} onClick={() => setManual(true)}>手动打卡</button>
          </div>
          {!manual && <RecordAssistant key={booking.events.length} booking={booking} send={send} onUpdate={onUpdate} />}
        </>
      )}
      {mode === "staff" && !booking.pending_interruption && (
        <div className="escort-actions">
          {booking.status === "requested" && (
            <>
              <button className="escort-button escort-button--primary" type="button" disabled={pending} onClick={() => void update("accept")}>接单</button>
              <button className="escort-button" type="button" disabled={pending} onClick={() => void update("decline")}>拒单</button>
            </>
          )}
          {booking.status === "accepted" && (
            <button className="escort-button escort-button--primary" type="button" disabled={pending} onClick={() => void update("start")}>确认已会合并开始陪诊</button>
          )}
          {booking.status === "in_service" && (manual || todo.length === 0) && (
            <>
              {todo.map((step) => (
                <button key={step} className="escort-button" type="button" disabled={pending} onClick={() => void update("step", step)}>
                  记录{STEPS[step]}
                </button>
              ))}
              {todo.length === 0 && (
                <button className="escort-button escort-button--primary" type="button" disabled={pending} onClick={() => void update("finish")}>完成陪诊</button>
              )}
            </>
          )}
        </div>
      )}
      {pending && mode === "staff" && <p className="escort-muted" role="status">正在更新预约…</p>}
    </>
  );
}
