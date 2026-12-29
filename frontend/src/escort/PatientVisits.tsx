import { CampusGuide } from "./CampusGuide";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { BookingActions, BookingCard, BookingList, Refresh, errorText, useBookings } from "./BookingViews";
import { MedicineCheck } from "./MedicineCheck";
import { RehabPlanTab } from "./RehabPlan";
import { ResolveVisit } from "./VisitAssistant";
import { BookingAssistant, STORAGE } from "./BookingAssistant";
import { AFTERNOON_SLOTS, MORNING_SLOTS, STEPS, postJson, visitRequest, type Booking, type Companion, type EscortFetch, type Step } from "./api";

const steps = Object.keys(STEPS) as Step[];
const shanghaiDate = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" });

export function PatientVisits({ send }: { send: EscortFetch }) {
  const [mode, setMode] = useState<"form" | "assistant" | "rehab" | "medicine" | "guide">("form");
  const showMedicine = mode === "medicine";
  const showRehab = mode === "rehab";
  const [openedAssistant, setOpenedAssistant] = useState(false);
  const [threadKey, setThreadKey] = useState("");
  function resume(id: string) {
    sessionStorage.setItem(STORAGE, id);
    setThreadKey(id);
    setMode("assistant");
    setOpenedAssistant(true);
    window.scrollTo(0, 0);
  }
  const bookings = useBookings(send, "/patient/bookings");
  const [companions, setCompanions] = useState<Companion[] | null>(null);
  const [companionError, setCompanionError] = useState("");
  const [catalogueVersion, setCatalogueVersion] = useState(0);
  const [selected, setSelected] = useState("");
  const [visitDate, setVisitDate] = useState("");
  const [selectedSteps, setSelectedSteps] = useState<Step[]>([]);
  const [submitting, setSubmitting] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const attempt = useRef<{ form: string; id: string } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setCompanionError("");
    void visitRequest<Companion[]>(send, "/companions", { signal: controller.signal })
      .then((next) => {
        if (!controller.signal.aborted) {
          setCompanions(next);
          setSelected((old) => next.some((companion) => companion.companion_id === old) ? old : "");
        }
      })
      .catch((cause: unknown) => {
        if (!controller.signal.aborted) setCompanionError(errorText(cause));
      });
    return () => controller.abort();
  }, [catalogueVersion, send]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const hospital = String(fields.get("hospital")).trim();
    const department = String(fields.get("department")).trim();
    const scheduledAt = new Date(`${visitDate}T${fields.get("time")}:00+08:00`);
    setError("");
    setNotice("");
    if (!hospital || !department || !selected || !Number.isFinite(scheduledAt.getTime())) {
      setError("请填写医院和科室，并选择陪诊师、日期和时段。");
      return;
    }
    if (selectedSteps.length === 0) {
      setError("请至少选择一项陪诊服务。");
      return;
    }
    if (scheduledAt.getTime() <= Date.now()) {
      setError("请选择未来的陪诊时段。");
      return;
    }
    const payload = {
      companion_id: selected,
      hospital,
      department,
      scheduled_at: scheduledAt.toISOString(),
      steps: steps.filter((step) => selectedSteps.includes(step)),
      share_with_family: fields.has("share"),
    };
    const signature = JSON.stringify(payload);
    if (attempt.current?.form !== signature) {
      attempt.current = { form: signature, id: crypto.randomUUID() };
    }
    setSubmitting(true);
    try {
      const booked = await visitRequest<Booking>(
        send, "/patient/bookings", postJson({ ...payload, request_id: attempt.current.id }),
      );
      bookings.apply(booked);
      setNotice("已提交预约，等待陪诊师接单。");
      form.reset();
      setSelected("");
      setVisitDate("");
      setSelectedSteps([]);
      attempt.current = null;
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <>
      <header className="escort-intro patient-intro">
        <div>
          <h1>{showMedicine ? "拍照识药" : showRehab ? "出院康复计划" : "预约就医陪诊"}</h1>
          <p>{showMedicine
            ? "拍下药盒上印有通用名、剂型和规格的一面。确认后可查看禁忌摘要、对照医嘱。"
            : showRehab
              ? "输入虚构出院小结，由多 Agent 并行协调复诊安排、服药提醒与家属分工，经您确认后落单。"
              : "为长者、孕妇和异地就医者安排到院陪同。预约时间为北京时间。"}</p>
        </div>
        {!showMedicine && <a className="patient-bookings-link" href="#my-bookings">查看我的预约</a>}
      </header>
      <nav className="escort-tabs patient-tools" aria-label="预约端功能">
        <button className="escort-button" type="button" aria-pressed={mode === "form"}
          onClick={() => setMode("form")}>陪诊预约</button>
        <button className="escort-button" type="button" aria-pressed={mode === "assistant"}
          onClick={() => { setOpenedAssistant(true); setMode("assistant"); }}>对话预约</button>
        <button className="escort-button" type="button" aria-pressed={showRehab}
          onClick={() => setMode("rehab")}>康复计划</button>
        <button className="escort-button" type="button" aria-pressed={mode === "guide"}
          onClick={() => setMode("guide")}>院区指南</button>
        <button className="escort-button" type="button" aria-pressed={showMedicine}
          onClick={() => setMode("medicine")}>拍照识药</button>
      </nav>
      {showMedicine && <MedicineCheck send={send} />}
      <div className="escort-patient-layout" hidden={showMedicine}>
        {showRehab && <RehabPlanTab send={send} companions={companions} onBooking={bookings.apply} />}
        {mode === "guide" && <CampusGuide send={send} />}
        {openedAssistant && <BookingAssistant key={threadKey} send={send} onBooking={bookings.apply} hidden={mode !== "assistant"} />}
        <form className="escort-form booking-form" hidden={mode !== "form"} onSubmit={(event) => void submit(event)}>
          <h2>填写预约</h2>
          <fieldset disabled={submitting}>
            <legend>就医安排</legend>
            <div className="escort-fields">
              <label>医院<input name="hospital" placeholder="如：市中心医院" maxLength={80} required /></label>
              <label>科室<input name="department" placeholder="如：全科门诊" maxLength={80} required /></label>
              <label>就医日期
                <input name="date" type="date" required min={shanghaiDate.format(new Date())} value={visitDate}
                  onChange={(event) => setVisitDate(event.target.value)} />
              </label>
              <label>陪诊时段（1 小时）
                <select name="time" required defaultValue="">
                  <option value="" disabled>选择整点开始时间</option>
                  <optgroup label="上午（08:00–12:00）">
                    {MORNING_SLOTS.map((time) => <option key={time} value={time}>{time}</option>)}
                  </optgroup>
                  <optgroup label="下午（13:00–18:00）">
                    {AFTERNOON_SLOTS.map((time) => <option key={time} value={time}>{time}</option>)}
                  </optgroup>
                </select>
              </label>
            </div>
          </fieldset>
          <fieldset disabled={submitting}>
            <legend>选择陪诊师</legend>
            <p className="escort-muted">以下为持证场景的模拟档案。</p>
            {companions === null && !companionError && <p role="status">正在加载陪诊师…</p>}
            {companionError && (
              <div className="escort-row">
                <p className="escort-error" role="alert">{companionError}</p>
                <button className="escort-button" type="button" onClick={() => setCatalogueVersion((n) => n + 1)}>重试</button>
              </div>
            )}
            {companions?.length === 0 && <p>暂无可预约的演示陪诊师。</p>}
            <div className="escort-companions">
              {companions?.map((companion) => (
                <label key={companion.companion_id} className="escort-choice companion-choice">
                  <input type="radio" name="companion" value={companion.companion_id} required
                    checked={selected === companion.companion_id} onChange={() => setSelected(companion.companion_id)} />
                  <span><strong>{companion.name}</strong><small>{companion.service_focus}</small></span>
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset disabled={submitting}>
            <legend>需要哪些陪同</legend>
            <div className="escort-service-choices">
              {steps.map((step) => (
                <label className="escort-choice" key={step}>
                  <input type="checkbox" checked={selectedSteps.includes(step)} onChange={(event) => {
                    const checked = event.target.checked;
                    setSelectedSteps((previous) => checked ? [...previous, step] : previous.filter((item) => item !== step));
                  }} />
                  <span>{STEPS[step]}</span>
                </label>
              ))}
            </div>
          </fieldset>
          <label className="escort-choice escort-share">
            <input type="checkbox" name="share" disabled={submitting} />
            <span>允许已绑定家属查看本次陪诊进度</span>
          </label>
          {error && <p className="escort-error" role="alert">{error}</p>}
          {notice && <p className="escort-notice" role="status">{notice}</p>}
          <button className="escort-button escort-button--primary" type="submit" disabled={submitting || !companions?.length}>
            {submitting ? "正在提交…" : "提交预约"}
          </button>
        </form>
        <section aria-labelledby="my-bookings">
          <div className="escort-row escort-section-head">
            <h2 id="my-bookings" tabIndex={-1}>我的预约</h2>
            <Refresh {...bookings} />
          </div>
          <BookingList {...bookings} empty="预约提交后，可在这里查看接单和陪诊进度。">
            {(booking) => (
              <BookingCard key={booking.booking_id} booking={booking}>
                {booking.share_with_family && <p className="escort-muted">已共享给已绑定的家属</p>}
                {booking.pending_interruption && <ResolveVisit booking={booking} send={send} onUpdate={bookings.apply} resume={resume} />}
                <BookingActions booking={booking} mode="patient" send={send} onUpdate={bookings.apply} />
              </BookingCard>
            )}
          </BookingList>
        </section>
      </div>
    </>
  );
}
