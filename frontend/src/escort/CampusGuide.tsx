import { useState } from "react";
import { errorText, postJson, visitRequest, type EscortFetch } from "./api";

interface GuideAnswer {
  message: string;
  choices?: string[];
  citation: { doc_title: string; campus: string; version: string; effective_date: string } | null;
}

export function CampusGuide({ send }: { send: EscortFetch }) {
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<GuideAnswer>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function lookup(campus?: string) {
    setBusy(true);
    setError("");
    try {
      const message = campus ? question.replace(/[东西]院区?/g, "") : question;
      setAnswer(await visitRequest<GuideAnswer>(send, "/patient/guide", postJson({ message, campus })));
    } catch (cause) { setError(errorText(cause)); }
    finally { setBusy(false); }
  }

  const source = answer?.citation;
  return <form className="escort-form" onSubmit={e => { e.preventDefault(); void lookup(); }}>
    <div>
      <h2>示例市中心医院办事指南</h2>
      <p className="escort-muted">东、西两院区均为虚构教学场景。可查询报告领取、缴费、医保、取药、报到和轮椅借用。</p>
    </div>
    <label>想去哪里办事？
      <input value={question} onChange={e => { setQuestion(e.target.value); setAnswer(undefined); setError(""); }}
        placeholder="例如，检验报告在哪取？" disabled={busy} maxLength={400} />
    </label>
    <button className="escort-button escort-button--primary" disabled={busy || !question.trim()}>{busy ? "查询中…" : "查询指南"}</button>
    {error && <p role="alert" className="escort-error">{error}</p>}
    {answer && <section className="assistant-response" role="status">
      <strong>{answer.message}</strong>
      {source && <p className="escort-muted">{source.campus} · 《{source.doc_title}》 v{source.version} · {source.effective_date} 生效</p>}
      {answer.choices && <div className="escort-actions">{answer.choices.map(c =>
        <button key={c} type="button" className="escort-button" disabled={busy} onClick={() => void lookup(c)}>{c}</button>
      )}</div>}
    </section>}
  </form>;
}
