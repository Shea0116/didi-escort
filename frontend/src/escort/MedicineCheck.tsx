import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { errorText } from "./BookingViews";
import { postJson, visitRequest, type EscortFetch } from "./api";

const MEDICINE_PATH = "/patient/medicine";
const MAX_PHOTO_BYTES = 8 * 1024 * 1024;
const PHOTO_TYPES = "image/jpeg,image/png,image/heic,image/heif,.jpg,.jpeg,.png,.heic,.heif";

interface Recognition {
  lines: string[];
  candidates: string[];
}

interface Label {
  name: string;
  strength: string;
}

interface Order extends Label {
  directions: string;
}

type FieldCheck = "matches" | "differs" | "unverified";

interface Review {
  explanation: string;
  questions: string[];
  information: { name: string; warnings: string[]; source_url: string } | null;
  comparison: { name: FieldCheck; strength: FieldCheck; order: Order } | null;
}

const CHECK_LABELS: Record<FieldCheck, string> = {
  matches: "一致",
  differs: "有差异",
  unverified: "无法核对",
};

function ReviewDetails({ review, label }: { review: Review; label: Label }) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => { heading.current?.focus(); }, [review]);
  const { information, comparison } = review;

  return (
    <section className="escort-form medicine-results" aria-labelledby="medicine-results">
      <h2 id="medicine-results" ref={heading} tabIndex={-1}>核对结果</h2>
      {information ? (
        <div className="medicine-result-group">
          <h3>{information.name}的禁忌与注意事项</h3>
          <ul>{information.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul>
          <p className="escort-muted">成人用药教学摘要。完整禁忌请核对这盒药的说明书，并向医生或药师确认。</p>
          <a href={information.source_url} target="_blank" rel="noreferrer">查看 MedlinePlus 药品资料（英文）</a>
        </div>
      ) : (
        <p className="medicine-guide">教学目录暂无此药的禁忌资料。请查阅手中这盒药的说明书，或请药师核对。</p>
      )}
      {comparison && (
        <div className="medicine-result-group">
          <h3>医嘱对照</h3>
          <dl className="medicine-comparison">
            <div>
              <dt>药名和剂型 <span data-check={comparison.name}>{CHECK_LABELS[comparison.name]}</span></dt>
              <dd>药盒 · {label.name}</dd>
              <dd>医嘱 · {comparison.order.name}</dd>
            </div>
            <div>
              <dt>每片含量 <span data-check={comparison.strength}>{CHECK_LABELS[comparison.strength]}</span></dt>
              <dd>药盒 · {label.strength}</dd>
              <dd>医嘱 · {comparison.order.strength}</dd>
            </div>
          </dl>
          {comparison.order.directions && (
            <div className="medicine-directions"><strong>医嘱原文</strong><p>{comparison.order.directions}</p></div>
          )}
        </div>
      )}
      <div className="medicine-result-group">
        <p>{review.explanation}</p>
        <details>
          <summary>向医生或药师确认的三个问题</summary>
          <ol>{review.questions.map(question => <li key={question}>{question}</li>)}</ol>
        </details>
      </div>
    </section>
  );
}

export function MedicineCheck({ send }: { send: EscortFetch }) {
  const [photo, setPhoto] = useState<File>();
  const [preview, setPreview] = useState("");
  const [previewFailed, setPreviewFailed] = useState(false);
  const [recognition, setRecognition] = useState<Recognition>();
  const [scanning, setScanning] = useState(false);
  const [scanError, setScanError] = useState("");
  const [name, setName] = useState("");
  const [strength, setStrength] = useState("");
  const [withOrder, setWithOrder] = useState(false);
  const [checking, setChecking] = useState(false);
  const [reviewError, setReviewError] = useState("");
  const [result, setResult] = useState<{ label: Label; review: Review }>();
  const scanRequest = useRef<AbortController>(null);
  const reviewRequest = useRef<AbortController>(null);
  const nameInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!photo) {
      setPreview("");
      return;
    }
    const url = URL.createObjectURL(photo);
    setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [photo]);

  useEffect(() => () => {
    scanRequest.current?.abort();
    reviewRequest.current?.abort();
  }, []);

  function clearReview() {
    reviewRequest.current?.abort();
    setChecking(false);
    setResult(undefined);
    setReviewError("");
  }

  function setNewPhoto(file?: File) {
    scanRequest.current?.abort();
    setScanning(false);
    setScanError("");
    setRecognition(undefined);
    setPreviewFailed(false);
    setName("");
    setStrength("");
    clearReview();
    if (!file || file.size > MAX_PHOTO_BYTES || file.size === 0) {
      setPhoto(undefined);
      if (file) setScanError("请选择一张不超过 8 MB 的药盒照片。");
      return;
    }
    setPhoto(file);
  }

  function choosePhoto(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (file) setNewPhoto(file);
    event.target.value = "";
  }

  async function scan() {
    if (!photo || scanning) return;
    const controller = new AbortController();
    scanRequest.current = controller;
    setScanning(true);
    setRecognition(undefined);
    setScanError("");
    try {
      const next = await visitRequest<Recognition>(send, MEDICINE_PATH + "/recognize", {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: photo,
        signal: controller.signal,
      });
      if (!controller.signal.aborted) setRecognition(next);
    } catch (cause) {
      if (!controller.signal.aborted) setScanError(errorText(cause));
    } finally {
      if (!controller.signal.aborted) setScanning(false);
    }
  }

  async function review(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (checking) return;
    clearReview();
    const fields = new FormData(event.currentTarget);
    const label = { name: name.trim(), strength: strength.trim() };
    const order = withOrder ? {
      name: String(fields.get("order-name")).trim(),
      strength: String(fields.get("order-strength")).trim(),
      directions: String(fields.get("order-directions")).trim(),
    } : null;
    if (!label.name || !label.strength || (order && (!order.name || !order.strength))) {
      setReviewError("请填写药盒及已启用的医嘱字段。");
      return;
    }
    const controller = new AbortController();
    reviewRequest.current = controller;
    setChecking(true);
    try {
      const next = await visitRequest<Review>(send, MEDICINE_PATH + "/review", {
        ...postJson({ package: label, order }),
        signal: controller.signal,
      });
      if (!controller.signal.aborted) setResult({ label, review: next });
    } catch (cause) {
      if (!controller.signal.aborted) setReviewError(errorText(cause));
    } finally {
      if (!controller.signal.aborted) setChecking(false);
    }
  }

  return (
    <>
      <header className="escort-intro">
        <h1>拍照识药</h1>
        <p>拍下药盒上印有通用名、剂型和规格的一面。确认后可查看禁忌摘要、对照医嘱。</p>
      </header>
      <div className="escort-patient-layout medicine-layout">
        <section className="escort-form" aria-labelledby="medicine-photo">
          <h2 id="medicine-photo">药盒照片</h2>
          <p className="escort-muted">请平拍一盒药，避开反光和个人信息。支持 JPG、PNG、HEIC，最大 8 MB。</p>
          <div className="escort-actions">
            <label className="escort-button medicine-file">
              拍照<input type="file" accept={PHOTO_TYPES} capture="environment" onChange={choosePhoto} />
            </label>
            <label className="escort-button medicine-file">
              选择图片<input type="file" accept={PHOTO_TYPES} onChange={choosePhoto} />
            </label>
          </div>
          {photo && (
            <div className="medicine-preview">
              {preview && !previewFailed && (
                <img src={preview} alt="待识别的药盒照片" onError={() => setPreviewFailed(true)} />
              )}
              <p className="escort-muted">{photo.name}</p>
              {previewFailed && <p className="escort-muted">当前浏览器无法预览，仍可尝试识别。</p>}
              <div className="escort-actions">
                <button type="button" className="escort-button escort-button--primary" disabled={scanning}
                  onClick={() => void scan()}>
                  {scanning ? "正在读取文字…" : "识别药盒文字"}
                </button>
                <button type="button" className="escort-button" onClick={() => setNewPhoto()}>移除照片</button>
              </div>
            </div>
          )}
          {scanning && <p role="status" className="escort-muted">正在本机读取图片。</p>}
          {scanError && <p className="escort-error" role="alert">{scanError}</p>}
          {recognition && (
            <div className="medicine-result-group" aria-live="polite">
              <h3>识别到的文字</h3>
              {recognition.lines.length
                ? <ul className="medicine-ocr-lines">{recognition.lines.map((line, index) => <li key={index}>{line}</li>)}</ul>
                : <p className="escort-muted">未读到清晰文字，请重拍或直接填写药盒信息。</p>}
              {recognition.candidates.length > 0 && (
                <div className="escort-actions">
                  {recognition.candidates.map((candidate) => (
                    <button key={candidate} type="button" className="escort-button" onClick={() => {
                      clearReview();
                      setName(candidate);
                      nameInput.current?.focus();
                    }}>填入{candidate}</button>
                  ))}
                </div>
              )}
            </div>
          )}
          <p className="escort-muted">照片在本机处理，系统不保存照片或医嘱。可直接手工填写。</p>
        </section>
        <div className="medicine-review">
          <form className="escort-form" onChange={clearReview} onSubmit={(event) => void review(event)}>
            <h2>确认药盒与医嘱</h2>
            <div className="medicine-fields">
              <label>药品通用名（含剂型）
                <input ref={nameInput} required maxLength={80} autoComplete="off"
                  placeholder="如布洛芬片" value={name} onChange={(event) => setName(event.target.value)} />
              </label>
              <label>每片含量
                <input required maxLength={32} autoComplete="off" placeholder="如 0.2g"
                  value={strength} onChange={(event) => setStrength(event.target.value)} />
              </label>
            </div>
            <p className="escort-muted">按药盒原文填写。教学目录包括对乙酰氨基酚片和布洛芬片。</p>
            <label className="escort-choice">
              <input type="checkbox" checked={withOrder} onChange={(event) => setWithOrder(event.target.checked)} />
              <span>对照已有医嘱</span>
            </label>
            {withOrder && (
              <fieldset className="medicine-order">
                <legend>手工录入一条医嘱</legend>
                <div className="medicine-fields">
                  <label>医嘱药名（含剂型）<input name="order-name" required maxLength={80} autoComplete="off" /></label>
                  <label>医嘱每片含量<input name="order-strength" required maxLength={32} autoComplete="off" placeholder="如 200mg" /></label>
                  <label>医嘱原文（选填）
                    <textarea name="order-directions" rows={3} maxLength={500} placeholder="按原文摘录服法，避免录入个人信息" />
                  </label>
                </div>
              </fieldset>
            )}
            {reviewError && <p className="escort-error" role="alert">{reviewError}</p>}
            <button className="escort-button escort-button--primary" type="submit" disabled={checking}>
              {checking ? "正在核对…" : "查看用药核对结果"}
            </button>
          </form>
          {result && <ReviewDetails review={result.review} label={result.label} />}
        </div>
      </div>
    </>
  );
}
