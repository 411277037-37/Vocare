"use client";

import { useEffect, useRef, useState } from "react";
import { vocareApi, VoCareApiError, type ApiSession, type DraftEvidence, type DraftField, type DraftPurpose,
  type MedicationDocumentDraft, type MedicationReviewKey, type MedicationReviewContent,
  type MedicationReviewPreview, type MedicationReviewReceipt, type MedicationSubmitRequest,
  type PrescriptionSubmitRequest } from "./vocare-api";
import { InitialPickupBatches } from "./prescription-batch-fields";

const MEDICATION = {
  name: "藥名", strength: "規格", dosage: "每次劑量", frequency: "頻率",
  route: "途徑", duration: "天數", quantity: "總量",
};
const COURSE = { course_start: "療程起日（YYYY-MM-DD）", course_end: "療程迄日（YYYY-MM-DD）" };
const PICKUP = {
  issued_date: "開立日期", prescription_type: "處方類型", pickup_count: "可領藥次數",
  picked_up_count: "已領藥次數", pickup_window_start: "可領起日", pickup_window_end: "可領迄日",
  planned_pickup_date: "計畫領藥日期", actual_pickup_date: "實際領藥日期", pickup_status: "領藥狀態",
};
const PICKUP_OPTIONS: Record<string, Record<string, string>> = {
  prescription_type: { general: "一般處方箋", chronic_refill: "慢性病連續處方箋" },
  pickup_status: { not_collected: "未領藥", partially_collected: "部分領藥", collected: "已領藥" },
};
const PURPOSE = { medication_management: "用藥管理", pickup_management: "領藥管理" };
const DOCUMENT = { medication_bag: "藥袋", medication_list: "藥單", prescription: "處方箋",
  receipt_detail: "收據／費用明細", unknown: "未能辨識文件類型" };
const STATUS: Record<string, string> = {
  extracted: "有辨識候選，待核對", missing: "文件未提供或未辨識到", low_confidence: "辨識信心不足",
  conflict: "辨識結果衝突", ambiguous: "有多個可能結果", row_unverified: "無法確認列歸屬",
  unconfirmed: "無法確認辨識結果",
  pickup_reviewed: "已核對實領品項，待確認用藥欄位",
};

type ReviewField = { ocr?: DraftField; manual: string | null; confirmedValue: string | null };
type ReviewFields = Record<string, ReviewField>;
type Row = { id: number; identity: RowIdentity; fields: ReviewFields; times: string; timesConfirmed: boolean; unit: ReviewField };
type RowIdentity = { row_id: string; kind: "ocr" | "manual" | "split"; origin_row_id: string | null };
type Attempt = { key: MedicationReviewKey; content: MedicationReviewContent; dryKey: string; receipt?: MedicationReviewReceipt };
const REQUEST_TIMEOUT_MS = 15_000;
const OCR_TIMEOUT_MS = 100_000;

function confirmedFields(record: ReviewFields) {
  return Object.values(record).every(field => field.confirmedValue !== null);
}

function confirmedValues(record: ReviewFields, numeric: string[]) {
  return Object.fromEntries(Object.entries(record).map(([key, field]) => {
    const text = field.confirmedValue;
    if (!text) return [key, null];
    if (!numeric.includes(key)) return [key, text];
    const normalized = text.normalize("NFKC").replace(key === "duration" ? /\s*(?:天|日)$/ : /\s*次$/, "");
    if (!/^\d+$/.test(normalized) || !Number.isSafeInteger(Number(normalized))) {
      throw new Error("天數及領藥次數請填寫整數。");
    }
    return [key, Number(normalized)];
  }));
}

function fields(labels: Record<string, string>, ocr?: Record<string, DraftField>): ReviewFields {
  return Object.fromEntries(Object.keys(labels).map(key => [key, { ocr: ocr?.[key], manual: null, confirmedValue: null }]));
}

function value(field: ReviewField) {
  return field.manual ?? String(field.ocr?.candidate_value ?? "");
}

function times(text: string) {
  return [...new Set(text.split(/[，,\s]+/).filter(Boolean))].sort();
}

function EvidenceList({ lines }: { lines: DraftEvidence[] }) {
  return <ul>{lines.map(source => <li key={`${source.view}-${source.source_line_index}`}>
    {source.raw_text}（{source.view === "original" ? "原圖" : "第二視圖"}，索引 {source.source_line_index}，
    信心 {Math.round(source.confidence * 100)}%，座標 {JSON.stringify(source.polygon)}）
  </li>)}</ul>;
}

function FieldEditor({ label, field, options, onChange, readOnly }: {
  label: string;
  field: ReviewField;
  options?: Record<string, string>;
  onChange: (field: ReviewField) => void;
  readOnly?: boolean;
}) {
  const candidate = field.ocr?.candidate_value;
  const edit = (manual: string) => onChange({ ...field, manual, confirmedValue: null });
  return <div className="medication-document-field">
    <label>{label}{options
      ? <select value={value(field)} onChange={event => edit(event.target.value)}>
        <option value="">未填寫</option>
        {Object.entries(options).map(([code, text]) => <option key={code} value={code}>{text}</option>)}
      </select>
      : <input value={value(field)} readOnly={readOnly} onChange={event => edit(event.target.value)} />}
    </label>
    <small>{field.ocr ? STATUS[field.ocr.status] ?? "待核對" : "待手動填寫"}</small>
    {candidate != null && <small>{readOnly ? "實領值" : "OCR 候選"}：{options?.[String(candidate)] ?? candidate}</small>}
    <label><input type="checkbox" checked={field.confirmedValue !== null}
      onChange={event => onChange({ ...field, confirmedValue: event.target.checked ? value(field).trim() : null })} />
      {value(field).trim() ? `確認${label}` : `確認${label}留空`}
    </label>
    {!!field.ocr?.candidates.length && <details>
      <summary>檢視{label}的辨識來源</summary>
      {field.ocr.candidates.map((option, index) => <EvidenceList key={index} lines={option.sources} />)}
    </details>}
  </div>;
}

function reviewRow(id: number, ocr?: Record<string, DraftField>, originalId?: string, parent?: RowIdentity): Row {
  return { id, identity: { row_id: originalId ?? crypto.randomUUID(),
    kind: originalId ? "ocr" : parent ? "split" : "manual", origin_row_id: parent?.row_id ?? null },
    fields: fields({ ...MEDICATION, ...COURSE }, ocr), times: "", timesConfirmed: false, unit: { manual: null, confirmedValue: null } };
}

export function MedicationDocumentReview({ session, seniorId, optimizeImage, onCancel, onSaved, onSubmitting,
  onPrescriptionSaved, initialPickupDraft, prescriptionOnly }: {
  session: ApiSession;
  seniorId: number;
  optimizeImage: (file: File) => Promise<string>;
  onCancel: () => void;
  onSaved?: () => void;
  onSubmitting?: (busy: boolean) => void;
  onPrescriptionSaved?: (id: string) => void;
  initialPickupDraft?: MedicationDocumentDraft;
  prescriptionOnly?: boolean;
}) {
  const [photo, setPhoto] = useState("");
  const [draft, setDraft] = useState<MedicationDocumentDraft | null>(initialPickupDraft ?? null);
  const [editing, setEditing] = useState(!!initialPickupDraft);
  const [rows, setRows] = useState<Row[]>(() => initialPickupDraft?.medications.map((row, i) =>
    reviewRow(i + 1, row.fields, initialPickupDraft.review?.row_ids[row.row_id])) ?? []);
  const [actualCount, setActualCount] = useState("");
  const [countConfirmed, setCountConfirmed] = useState(false);
  const documentCheck = !initialPickupDraft && !!draft &&
    ["medication_bag", "medication_list", "prescription"].includes(draft.document_type);
  const [split, setSplit] = useState<{ rowId: number; keys: string[] } | null>(null);
  const [pickup, setPickup] = useState<ReviewFields>(() => fields(PICKUP));
  const [purpose, setPurpose] = useState<DraftPurpose | "">(initialPickupDraft ? "medication_management" : "");
  const [preview, setPreview] = useState<MedicationReviewPreview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [retry, setRetry] = useState(false);
  const [invalid, setInvalid] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [saveUncertain, setSaveUncertain] = useState(false);
  const [savedCount, setSavedCount] = useState(0);
  const [savedPrescription, setSavedPrescription] = useState(false);
  const attempt = useRef<Attempt | null>(null);
  const submitAttempt = useRef<MedicationSubmitRequest | null>(null);
  const prescriptionAttempt = useRef<PrescriptionSubmitRequest | null>(null);
  const revision = useRef(initialPickupDraft?.review?.revision ?? 0);
  const sequence = useRef(0);
  const request = useRef<AbortController | null>(null);
  const latestUpload = useRef<string | undefined>(undefined);
  const nextRow = useRef((initialPickupDraft?.medications.length ?? 0) + 1);

  useEffect(() => () => { ++sequence.current; request.current?.abort(); }, []);

  function makeRow(ocr?: Record<string, DraftField>, originalId?: string, parent?: RowIdentity): Row {
    return reviewRow(nextRow.current++, ocr, originalId, parent);
  }

  function resetReview(result: MedicationDocumentDraft, manual: boolean) {
    attempt.current = null;
    submitAttempt.current = null;
    prescriptionAttempt.current = null;
    setSaveUncertain(false); setSavedCount(0); setSavedPrescription(false);
    revision.current = result.review?.revision ?? 0;
    setRetry(false); setInvalid(false);
    setDraft(result);
    setActualCount(""); setCountConfirmed(false); setSplit(null);
    setRows(manual ? [makeRow()] : result.medications.map(row => makeRow(row.fields, result.review?.row_ids[row.row_id])));
    setPickup(fields(PICKUP, result?.prescription ?? undefined));
    setEditing(true); setPurpose(prescriptionOnly ? "pickup_management" : ""); setPreview(null); setError("");
  }

  async function choosePhoto(file: File) {
    if (request.current) return;
    const id = ++sequence.current;
    setBusy(true); setError("");
    clearSensitiveReview();
    try {
      const image = await optimizeImage(file);
      if (id === sequence.current) {
        attempt.current = null; setRetry(false); setInvalid(false);
        setPhoto(image); setDraft(null); setRows([]); setSplit(null); setPickup(fields(PICKUP));
        setEditing(false); setPurpose(""); setPreview(null);
      }
    } catch {
      if (id === sequence.current) setError("照片無法讀取，請重拍或改用手動核對。");
    } finally {
      if (id === sequence.current) setBusy(false);
    }
  }

  async function analyze(manual = false) {
    if ((!photo && !manual) || busy || request.current) return;
    const id = ++sequence.current;
    const controller = new AbortController();
    request.current = controller;
    const timeout = setTimeout(() => controller.abort(), manual ? REQUEST_TIMEOUT_MS : OCR_TIMEOUT_MS);
    setBusy(true); setError("");
    setDraft(null); setRows([]); setEditing(false); setPreview(null);
    setActualCount(""); setCountConfirmed(false);
    try {
      const result = manual
        ? await vocareApi.manualMedicationDocumentDraft(session, seniorId, controller.signal)
        : await vocareApi.medicationDocumentDraft(session, seniorId, photo, controller.signal, latestUpload.current);
      if (id === sequence.current) {
        if (!result.review || result.medications.some(row => !result.review?.row_ids[row.row_id])) {
          setError("伺服器未提供完整草稿識別，請重新辨識或開啟新的手動草稿。");
          return;
        }
        if (!manual) latestUpload.current = result.review.draft_id;
        if (prescriptionOnly && result.document_type !== "prescription") {
          setError("這次未辨識為處方箋，請重新拍攝完整文件。");
          return;
        }
        if (manual) setPhoto("");
        resetReview(result, manual);
      }
    } catch (problem) {
      if (id !== sequence.current) return;
      if (problem instanceof VoCareApiError && [401, 403].includes(problem.status)) {
        latestUpload.current = undefined;
        clearSensitiveReview();
        setError("目前無權辨識這份文件。");
      } else if (problem instanceof VoCareApiError && [404, 409].includes(problem.status)) {
        setError("上一份草稿已失效或已儲存，請取消核對後開啟新的文件流程。");
      } else {
        setError("無法取得辨識草稿，請重拍、重試或改用手動核對。");
      }
    } finally {
      clearTimeout(timeout);
      if (id === sequence.current) { setBusy(false); request.current = null; }
    }
  }

  function clearSensitiveReview() {
    attempt.current = null; setRetry(false); setInvalid(true);
    submitAttempt.current = null; setSaveUncertain(false);
    prescriptionAttempt.current = null;
    setActualCount(""); setCountConfirmed(false);
    setPhoto(""); setDraft(null); setRows([]); setSplit(null); setPickup(fields(PICKUP));
    setEditing(false); setPurpose(""); setPreview(null);
  }

  function updateRow(id: number, changes: Partial<Row>) {
    setPreview(null);
    setRows(previous => previous.map(row => row.id === id ? { ...row, ...changes } : row));
  }

  function addRow() {
    const created = makeRow();
    setPreview(null);
    setCountConfirmed(false);
    setRows(previous => [...previous, created]);
  }

  function splitRow() {
    if (!split) return;
    const parent = rows.find(row => row.id === split.rowId);
    if (!parent) return;
    const created = makeRow(undefined, undefined, parent.identity);
    setRows(previous => previous.flatMap(row => {
      if (row.id !== split.rowId) return [row];
      const remaining: ReviewFields = Object.fromEntries(Object.entries(row.fields).map(([key, field]) =>
        [key, { ...field, confirmedValue: null }]));
      const moved = { ...created.fields };
      for (const key of split.keys) {
        moved[key] = { ...remaining[key], confirmedValue: null };
        remaining[key] = created.fields[key];
      }
      return [{ ...row, fields: remaining, unit: { ...row.unit, confirmedValue: null }, timesConfirmed: false }, { ...created, fields: moved }];
    }));
    setSplit(null);
    setCountConfirmed(false);
    setPreview(null);
  }

  function buildContent(): MedicationReviewContent {
    if (split) throw new Error("請先完成或取消拆分。");
    if (!purpose) throw new Error("請先確認用途。");
    const forPickup = purpose === "pickup_management";
    if (documentCheck && (!countConfirmed || !/^\d+$/.test(actualCount) ||
        Number(actualCount) !== rows.length || rows.length > 30)) {
      throw new Error("請核對文件實際藥物筆數，並增刪用藥列使筆數一致。");
    }
    if (documentCheck && rows.some(row => !row.fields.name.confirmedValue ||
        !row.fields.dosage.confirmedValue || !row.unit.confirmedValue)) {
      throw new Error("請逐列確認藥名、每次劑量及劑量單位。");
    }
    const checks = documentCheck ? { document_check: { actual_count: rows.length,
      dosage_units: Object.fromEntries(rows.map(row => [row.identity.row_id, row.unit.confirmedValue!])) } } : {};
    if (forPickup && (!confirmedFields(pickup) || !pickup.issued_date.confirmedValue ||
        !pickup.prescription_type.confirmedValue)) {
      throw new Error("請逐欄確認領藥欄位，並填寫開立日期及處方類型。");
    }
    if (!forPickup && (!rows.length || rows.some(row => !confirmedFields(row.fields) || !row.timesConfirmed ||
        !row.fields.name.confirmedValue || !row.fields.dosage.confirmedValue))) {
      throw new Error("請逐欄確認每筆用藥，填寫藥名及每次劑量，並確認提醒時間或留空。");
    }
    if (!forPickup && rows.some(row => times(row.times).length > 8 ||
        times(row.times).some(time => !/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(time)))) {
      throw new Error("提醒時間須為 HH:MM，每筆最多 8 個時間。");
    }
    const medication_rows = forPickup && !documentCheck ? [] : rows.map(row => ({
      ...row.identity, values: { ...confirmedValues(row.fields, ["duration"]),
        reminder_times: forPickup ? [] : times(row.times) },
    }));
    return { ...checks, purpose, medication_rows,
      pickup: forPickup ? confirmedValues(pickup, ["pickup_count", "picked_up_count"]) : null };
  }

  async function createPreview() {
    if (busy || request.current || invalid || !draft?.review) return;
    setError(""); setPreview(null);
    if (Date.parse(draft.review.expires_at) <= Date.now()) {
      attempt.current = null; setRetry(false); setInvalid(true);
      setError("草稿已過期，請重新辨識或開啟新的手動草稿。");
      return;
    }
    let current = attempt.current;
    if (!current) {
      let content: MedicationReviewContent;
      try { content = buildContent(); }
      catch (problem) { setError((problem as Error).message); return; }
      current = { content, dryKey: crypto.randomUUID(),
        key: { senior_id: seniorId, draft_id: draft.review.draft_id, schema_version: draft.schema_version,
          revision: revision.current, idempotency_key: crypto.randomUUID() } };
      attempt.current = current;
    }

    const id = ++sequence.current;
    const controller = new AbortController();
    request.current = controller;
    const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    setBusy(true);
    try {
      if (!current.receipt) {
        const receipt = await vocareApi.confirmMedicationDocumentDraft(session,
          { ...current.key, ...current.content }, controller.signal);
        if (id !== sequence.current) return;
        if (!receipt.confirmation_id || receipt.revision !== current.key.revision + 1) throw new Error("Invalid receipt");
        current.receipt = receipt;
        revision.current = receipt.revision;
      }
      const plan = await vocareApi.previewMedicationDocumentDraft(session,
        { ...current.key, ...current.receipt, idempotency_key: current.dryKey }, controller.signal);
      if (id !== sequence.current) return;
      if (plan.dry_run !== true || plan.draft_id !== current.key.draft_id || plan.senior_id !== seniorId ||
          plan.revision !== current.receipt.revision || plan.purpose !== current.content.purpose) throw new Error("Invalid preview");
      submitAttempt.current = (plan.can_submit && plan.purpose === "medication_management") ||
        (plan.can_submit_prescription && plan.purpose === "pickup_management")
        ? { ...current.key, ...current.receipt, plan_id: plan.plan_id, idempotency_key: crypto.randomUUID() } : null;
      prescriptionAttempt.current = null;
      attempt.current = null; setRetry(false); setPreview(plan);
    } catch (problem) {
      if (id !== sequence.current) return;
      const status = problem instanceof VoCareApiError ? problem.status : null;
      if (status === 401 || status === 403) {
        clearSensitiveReview();
        setError("目前無權核對這份文件。");
      } else if (status === 404 || status === 409 || status === 410) {
        attempt.current = null; setRetry(false); setInvalid(true);
        setError(status === 409 ? "草稿版本已變更，請重新辨識並核對，或開啟新的手動草稿。"
          : "草稿已過期或已不存在，請重新辨識，或開啟新的手動草稿。");
      } else if (status === 422) {
        attempt.current = null; setRetry(false);
        setError(problem instanceof VoCareApiError && problem.details.length
          ? problem.details.map(detail => detail.message).join("。")
          : "欄位未通過伺服器驗證，請檢查日期、次數及用藥資料後再確認。");
      } else {
        setRetry(true);
        setError("確認或預覽暫時無法完成，請按「重試提交預覽」以相同內容重試。");
      }
    } finally {
      clearTimeout(timeout);
      if (id === sequence.current) { setBusy(false); request.current = null; }
    }
  }

  async function savePreview(batches?: PrescriptionSubmitRequest["batches"]) {
    const payload = submitAttempt.current;
    if (busy || request.current || !payload || !preview || payload.plan_id !== preview.plan_id) return;
    const isPrescription = preview.purpose === "pickup_management";
    if (isPrescription ? !preview.can_submit_prescription || !batches : !preview.can_submit) return;
    const prescriptionPayload = batches && (prescriptionAttempt.current ??= { ...payload, batches });
    const id = ++sequence.current;
    const controller = new AbortController();
    request.current = controller;
    const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
    setBusy(true); setSubmitting(true); onSubmitting?.(true); setError("");
    let saved = false;
    let prescriptionId: string | undefined;
    try {
      if (prescriptionPayload) {
        const receipt = await vocareApi.createPrescription(session, prescriptionPayload, controller.signal);
        if (id !== sequence.current) return;
        if (!receipt.prescription_id) throw new Error("Invalid prescription receipt");
        prescriptionId = receipt.prescription_id;
        setSavedPrescription(true);
      } else {
        const receipt = await vocareApi.submitMedicationDocumentDraft(session, payload, controller.signal);
        if (id !== sequence.current) return;
        if (!receipt.submission_id || receipt.draft_id !== payload.draft_id || receipt.plan_id !== payload.plan_id ||
            receipt.revision !== payload.revision || receipt.senior_id !== seniorId ||
            receipt.medication_ids.length !== preview.medication_rows.length) throw new Error("Invalid submission receipt");
        setSavedCount(receipt.medication_ids.length);
      }
      clearSensitiveReview();
      saved = true;
    } catch (problem) {
      if (id !== sequence.current) return;
      const status = problem instanceof VoCareApiError ? problem.status : null;
      if (status === 401 || status === 403) {
        clearSensitiveReview();
        setError("目前無權提交這份用藥資料。");
      } else if (status === 404 || status === 409 || status === 410) {
        submitAttempt.current = null; setPreview(null); setInvalid(true); setSaveUncertain(false);
        setError(isPrescription ? "處方草稿或預覽已失效。請返回處方清單確認儲存結果，再重新核對。"
          : initialPickupDraft ? "實領用藥草稿或預覽已失效。請返回批次查看進度，再重新開啟核對。"
          : "草稿已失效或預覽版本已改變。請先查看用藥清單，再重新核對。");
      } else if (status === 422) {
        setSaveUncertain(false);
        if (isPrescription) {
          prescriptionAttempt.current = null;
          submitAttempt.current = { ...payload, idempotency_key: crypto.randomUUID() };
          setError(problem instanceof VoCareApiError && problem.details.length
            ? problem.details.map(detail => detail.message).join("。")
            : "批次未通過驗證。請檢查日期、範圍及領取狀態是否符合上方處方預覽。");
        } else {
          submitAttempt.current = null; setPreview(null);
          setError("用藥資料未通過儲存驗證。請檢查欄位後重新產生預覽。");
        }
      } else {
        setSaveUncertain(true);
        setError("暫時無法確認儲存結果，請用同一份預覽重試，避免再次新增。");
      }
    } finally {
      clearTimeout(timeout);
      onSubmitting?.(false);
      if (id === sequence.current) {
        setBusy(false); setSubmitting(false); request.current = null;
        if (prescriptionId) onPrescriptionSaved?.(prescriptionId);
        else if (saved) onSaved?.();
      }
    }
  }

  return <section className="medication-document-review" aria-label="文件草稿核對">
    <p>完成核對後先查看預覽。按下確認儲存前，可取消核對。</p>
    {!!savedCount && <p role="status">已儲存 {savedCount} 筆用藥。</p>}
    {savedPrescription && <p role="status">已儲存處方箋與批次。</p>}
    {!initialPickupDraft && <><label className="medication-photo-picker">拍攝或選擇{prescriptionOnly ? "處方箋" : "用藥文件"}
      <input type="file" capture="environment" accept="image/jpeg,image/png,image/webp" disabled={busy || saveUncertain}
        onChange={event => {
          const file = event.currentTarget.files?.[0];
          event.currentTarget.value = "";
          if (file) void choosePhoto(file);
        }} />
    </label>
    {photo && <img src={photo} alt="待辨識用藥文件" style={{ maxWidth: "100%", maxHeight: 220 }} />}
    <button type="button" disabled={!photo || busy || saveUncertain} onClick={() => void analyze()}>辨識文件草稿</button>
    {!prescriptionOnly && <button type="button" disabled={busy || saveUncertain} onClick={() => void analyze(true)}>手動輸入草稿</button>}</>}
    <button type="button" disabled={submitting} onClick={onCancel}>{savedCount || savedPrescription || saveUncertain ? "返回" : "取消核對"}</button>
    {busy && <p role="status">正在處理草稿。</p>}
    {error && <p role="alert">{error}</p>}
    {editing && preview?.purpose !== "pickup_management" && <fieldset disabled={busy || retry || invalid || saveUncertain}>
      <legend>人工核對</legend>
      {draft && <>
        <p>{initialPickupDraft ? "逐欄確認實領藥物。療程與服藥提醒請另外確認。" :
          `文件辨識：${DOCUMENT[draft.document_type]}。${draft.suggested_purpose ? `建議${PURPOSE[draft.suggested_purpose]}。` : "可手動輸入。"}`}</p>
        {!!draft.unassigned_source_line_indices.length && <details><summary>未配對文字，可檢查是否錯列</summary>
          <EvidenceList lines={draft.ocr_lines.filter(line => draft.unassigned_source_line_indices.includes(line.source_line_index))} />
        </details>}
        {!!(draft.ocr_lines.length || draft.corroborating_ocr_lines?.length) && <details>
          <summary>檢視整份文件的 OCR 原文</summary>
          <EvidenceList lines={[...draft.ocr_lines, ...(draft.corroborating_ocr_lines ?? [])]} />
        </details>}
      </>}
      {!initialPickupDraft && !prescriptionOnly && <label>確認用途<select value={purpose} onChange={event => {
        setPurpose(event.target.value as DraftPurpose | ""); setPreview(null);
      }}>
        <option value="">請選擇</option>
        <option value="medication_management">用藥管理</option>
        <option value="pickup_management">領藥管理</option>
      </select></label>}
      {documentCheck && <fieldset>
        <legend>藥物筆數核對</legend>
        <p>OCR 辨識到 {draft.medications.length} 筆，目前核對清單 {rows.length} 筆。</p>
        <label>原始文件實際藥物筆數<input inputMode="numeric" value={actualCount}
          onChange={event => { setActualCount(event.target.value); setCountConfirmed(false); setPreview(null); }} /></label>
        <label><input type="checkbox" checked={countConfirmed}
          disabled={!/^\d+$/.test(actualCount) || Number(actualCount) !== rows.length || rows.length > 30}
          onChange={event => { setCountConfirmed(event.target.checked); setPreview(null); }} />確認實際藥物筆數</label>
        {actualCount !== "" && Number(actualCount) !== rows.length && <p role="status">筆數不一致，請增刪用藥列。</p>}
      </fieldset>}
      {(draft?.document_type === "prescription" || purpose === "pickup_management") && <fieldset>
        <legend>領藥欄位</legend>
        {Object.entries(PICKUP).map(([key, label]) => <FieldEditor key={key} label={label} field={pickup[key]} options={PICKUP_OPTIONS[key]}
          onChange={field => { setPickup(previous => ({ ...previous, [key]: field })); setPreview(null); }} />)}
      </fieldset>}
      {(purpose !== "pickup_management" || documentCheck) && rows.map((row, index) => <fieldset key={row.id}>
        <legend>用藥第 {index + 1} 列</legend>
        {Object.entries(purpose === "pickup_management" ? MEDICATION : { ...MEDICATION, ...COURSE }).map(([key, label]) => <FieldEditor key={key} label={label} field={row.fields[key]}
          readOnly={!!initialPickupDraft && ["name", "strength", "quantity"].includes(key)}
          onChange={field => updateRow(row.id, { fields: { ...row.fields, [key]: field },
            ...(key === "dosage" && field.confirmedValue === null
              ? { unit: { ...row.unit, confirmedValue: null } } : {}) })} />)}
        {documentCheck && <FieldEditor label="劑量單位" field={row.unit}
          onChange={unit => updateRow(row.id, { unit })} />}
        {purpose !== "pickup_management" && <>
        <label>服藥提醒時間（HH:MM）<input value={row.times} onChange={event =>
          updateRow(row.id, { times: event.target.value, timesConfirmed: false })} /></label>
        <label><input type="checkbox" checked={row.timesConfirmed} onChange={event =>
          updateRow(row.id, { timesConfirmed: event.target.checked })} />確認提醒時間或留空</label></>}
        {!initialPickupDraft && <><button type="button" onClick={() => { setSplit({ rowId: row.id, keys: [] }); setPreview(null); }}>拆分此列</button>
        {split?.rowId === row.id && <fieldset>
          <legend>選擇要移到新列的欄位</legend>
          {Object.entries(MEDICATION).map(([key, label]) => <label key={key}>
            <input type="checkbox" checked={split.keys.includes(key)} onChange={event => {
              const selected = event.target.checked;
              setSplit({ ...split, keys: selected ? [...split.keys, key] : split.keys.filter(item => item !== key) });
            }} />移動{label}
          </label>)}
          <button type="button" onClick={splitRow}>確認拆分</button>
          <button type="button" onClick={() => setSplit(null)}>取消拆分</button>
        </fieldset>}
        <button type="button" onClick={() => {
          setCountConfirmed(false);
          setRows(previous => previous.filter(item => item.id !== row.id).map(item => {
            if (item.identity.origin_row_id !== row.identity.row_id || row.identity.kind === "ocr") return item;
            return { ...item, identity: { ...item.identity,
              kind: row.identity.origin_row_id ? "split" : "manual", origin_row_id: row.identity.origin_row_id },
              fields: Object.fromEntries(Object.entries(item.fields).map(([key, field]) => [key, { ...field, confirmedValue: null }])),
              timesConfirmed: false, unit: { ...item.unit, confirmedValue: null } };
          }));
          if (split?.rowId === row.id) setSplit(null);
          setPreview(null);
        }}>
          刪除第 {index + 1} 列</button></>}
      </fieldset>)}
      {!initialPickupDraft && (purpose !== "pickup_management" || documentCheck) && <button type="button" onClick={addRow}>新增用藥列</button>}
      <button type="button" onClick={() => void createPreview()}>產生提交預覽</button>
    </fieldset>}
    {retry && <button type="button" disabled={busy} onClick={() => void createPreview()}>重試提交預覽</button>}
    {preview && <section aria-label="提交預覽">
      <h3>{PURPOSE[preview.purpose]}提交預覽</h3>
      <p>{saveUncertain ? "尚未確認儲存結果。" : "尚未儲存，未建立提醒。"}</p>
      {(preview.pickup ? [{ id: "pickup", values: preview.pickup, times: undefined }]
        : preview.medication_rows.map(row => ({ id: row.row_id, values: row.values, times: row.values.reminder_times })))
        .map(entry => <dl key={entry.id}>
          {Object.entries(preview.purpose === "pickup_management" ? PICKUP : { ...MEDICATION, ...COURSE }).map(([key, label]) => {
            const actual = entry.values[key];
            return <div key={key}><dt>{label}</dt><dd>{actual == null || actual === ""
              ? "未載明" : PICKUP_OPTIONS[key]?.[String(actual)] ?? String(actual)}</dd></div>;
          })}
          {entry.times && <div><dt>服藥提醒時間</dt><dd>{entry.times.join("、") || "未設定"}</dd></div>}
        </dl>)}
      {preview.submission_blocked_reason && !preview.can_submit_prescription && <p>{preview.submission_blocked_reason}</p>}
      {preview.purpose === "pickup_management" && preview.pickup?.pickup_count == null &&
        <p>核准領藥次數尚未確認。請保留預覽，確認文件後再建立批次。</p>}
      {preview.purpose === "pickup_management" && !saveUncertain &&
        <button type="button" disabled={busy} onClick={() => { setPreview(null); setError(""); }}>返回核對處方欄位</button>}
      {preview.can_submit_prescription && preview.purpose === "pickup_management" &&
        typeof preview.pickup?.pickup_count === "number" && preview.pickup.pickup_count > 0 && preview.pickup.pickup_count <= 1000 &&
        <InitialPickupBatches key={preview.plan_id} count={preview.pickup.pickup_count} busy={busy} uncertain={saveUncertain}
          onSave={batches => void savePreview(batches)} />}
      {preview.can_submit && preview.purpose === "medication_management" &&
        <button type="button" disabled={busy} onClick={() => void savePreview()}>
          {submitting ? "正在儲存…" : saveUncertain ? "重試確認儲存" : "確認儲存"}
        </button>}
    </section>}
  </section>;
}
