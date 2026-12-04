"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { MedicationDocumentReview } from "./medication-document-review";
import { confirmedBatch, pickupStatuses, PickupBatchFields, prescriptionTypes, type BatchInput } from "./prescription-batch-fields";
import { vocareApi, VoCareApiError, type ApiSession, type MedicationDocumentDraft, type PickupBatch,
  type PickupBatchValues, type PickupDisposition, type PickupItem, type PickupReminderRequest, type PickupTransferRequest,
  type PrescriptionDetail, type PrescriptionSummary } from "./vocare-api";

const dispositions: Record<PickupDisposition, string> = {
  as_prescribed: "與處方一致", substituted: "替代品", quantity_changed: "數量不同",
  substituted_quantity_changed: "替代品且數量不同", missing: "缺領", additional: "額外領取",
};
type ReconcileInput = { source: string | null; kind: PickupDisposition | ""; name: string; strength: string; quantity: string; note: string };
type BatchUpdate = PickupBatchValues & { revision: number; idempotency_key: string; keep_pickup_reminder?: boolean };
type Pending = { kind: "change"; batch: PickupBatch; payload: BatchUpdate } |
  { kind: "reminder"; batch: PickupBatch; payload: PickupReminderRequest } |
  { kind: "transfer"; batch: PickupBatch; payload: PickupTransferRequest };

function reconcileInput(source: string | null): ReconcileInput {
  return { source, kind: source ? "" : "additional", name: "", strength: "", quantity: "", note: "" };
}

function actualItems(rows: ReconcileInput[]): PickupItem[] {
  if (!rows.length || rows.length > 30) throw new Error("每批須確認 1 至 30 個實領或缺領項目。");
  const items = rows.map((row, i): PickupItem => {
    if (!row.kind) throw new Error(`請選擇第 ${i + 1} 項的實領情況。`);
    const note = row.note.trim();
    if (row.kind !== "as_prescribed" && !note) throw new Error(`請確認第 ${i + 1} 項的差異或缺領原因。`);
    const received = row.kind === "missing" ? null : {
      name: row.name.trim(), strength: row.strength.trim() || null, quantity: row.quantity.trim(),
    };
    if (received && (!received.name || !received.quantity)) throw new Error(`請填寫第 ${i + 1} 項的實領藥名及總量。`);
    return { source_row_id: row.source, disposition: row.kind, received, difference_note: note || null };
  });
  if (!items.some(item => item.received)) throw new Error("至少須有一項實際領取的藥物。");
  return items;
}

function Reconciliation({ prescription, onSubmit, busy, onCancel }: {
  prescription: PrescriptionDetail; onSubmit: (items: PickupItem[]) => void; busy: boolean; onCancel: () => void;
}) {
  const [items, setItems] = useState(() => prescription.source_rows.length
    ? prescription.source_rows.map(row => reconcileInput(row.id)) : [reconcileInput(null)]);
  const [index, setIndex] = useState(0);
  const [error, setError] = useState("");
  const row = items[index];
  const source = prescription.source_rows.find(item => item.id === row?.source);
  function change(updates: Partial<ReconcileInput>) {
    setItems(previous => previous.map((item, i) => index === i ? { ...item, ...updates } : item));
    setError("");
  }
  return <fieldset disabled={busy} className="prescription-panel">
    <legend>核對實際領取的藥物</legend>
    <p>請依實際拿到的藥物填寫，並標記替代品、缺領與總量差異。</p>
    {items.length > 1 && <label>選擇藥物項目<select value={index} onChange={event => setIndex(Number(event.target.value))}>
      {items.map((item, i) => <option key={i} value={i}>第 {i + 1} 項{item.kind ? ` · ${dispositions[item.kind]}` : ""}</option>)}
    </select></label>}
    {row && <div className="prescription-fields">
      {source?.confirmed && <p>處方人工確認值：{["name", "strength", "dosage", "quantity"].map(key =>
        source.confirmed?.[key] ?? "未載明").join("／")}</p>}
      {source && !source.confirmed && <p>舊處方辨識候選（待核對）{["name", "strength", "quantity"].map(key =>
        source.candidates[key]?.candidate_value ?? "未載明").join("／")}</p>}
      {source?.confirmed && Object.keys(source.candidates).length > 0 && <details>
        <summary>檢視原始 OCR 候選</summary>
        <p>{["name", "strength", "dosage", "quantity"].map(key =>
          source.candidates[key]?.candidate_value ?? "未載明").join("／")}</p>
      </details>}
      <label>實領情況<select value={row.kind} onChange={event => change({ kind: event.target.value as ReconcileInput["kind"] })}>
        {row.source && <option value="">請選擇</option>}
        {Object.entries(dispositions).filter(([key]) => row.source ? key !== "additional" : key === "additional")
          .map(([key, value]) => <option key={key} value={key}>{value}</option>)}
      </select></label>
      {row.kind && row.kind !== "missing" && <>
        <label>實領藥名<input maxLength={100} value={row.name} onChange={event => change({ name: event.target.value })} /></label>
        <label>實領規格（選填）<input maxLength={100} value={row.strength} onChange={event => change({ strength: event.target.value })} /></label>
        <label>實領總量<input maxLength={100} value={row.quantity} onChange={event => change({ quantity: event.target.value })} /></label>
      </>}
      {row.kind && row.kind !== "as_prescribed" && <label>差異或缺領說明<textarea maxLength={300}
        value={row.note} onChange={event => change({ note: event.target.value })} /></label>}
      {!row.source && items.length > 1 && <button type="button" onClick={() => {
        setItems(previous => previous.filter((_, i) => i !== index)); setIndex(0); setError("");
      }}>移除此額外品項</button>}
    </div>}
    {error && <p role="alert">{error}</p>}
    <div className="prescription-actions">
      <button type="button" disabled={items.length >= 30} onClick={() => {
        setIndex(items.length); setItems(previous => [...previous, reconcileInput(null)]);
      }}>新增額外品項</button>
      <button type="button" onClick={() => {
        try { onSubmit(actualItems(items)); } catch (problem) { setError((problem as Error).message); }
      }}>確認實領並核對用藥</button>
      <button type="button" onClick={onCancel}>返回批次</button>
    </div>
  </fieldset>;
}

const reminderLabels = {
  pending: "已設定", snoozed: "稍後提醒", completed: "已確認收到", missed: "已逾時", cancelled: "已撤銷",
};

function hasActiveReminder(batch: PickupBatch) {
  return batch.pickup_reminder?.status === "pending" || batch.pickup_reminder?.status === "snoozed";
}

function PickupReminderSettings({ batch, disabled, onSave }: {
  batch: PickupBatch; disabled: boolean; onSave: (date: string | null, time: string | null) => void;
}) {
  const reminder = batch.pickup_reminder;
  const active = hasActiveReminder(batch);
  const [date, setDate] = useState(active ? reminder?.reminder_date ?? "" : "");
  const [time, setTime] = useState(active ? reminder?.reminder_time ?? "" : "");
  const eligible = !!batch.window_start && !!batch.window_end &&
    (batch.status === "not_collected" || batch.status === "partially_collected");
  if (!eligible && !reminder) return null;
  return <details className="prescription-reminder">
    <summary>領藥提醒{reminder ? ` · ${reminderLabels[reminder.status]}` : ""}</summary>
    {reminder && <p>{reminder.reminder_date} {reminder.reminder_time}（{reminder.timezone}）
      {reminder.snoozed_until && `，延後至 ${new Date(reminder.snoozed_until).toLocaleString("zh-TW", { timeZone: reminder.timezone })}`}</p>}
    {eligible && <fieldset disabled={disabled}>
      <legend>確認提醒日期與時刻</legend>
      <p>請在可領期間內選擇提醒時段。提醒只在 VoCare 網頁內顯示。確認收到提醒後，仍須另外確認實際領取。</p>
      {batch.status === "partially_collected" && <p>此提醒用於仍待領取的品項。</p>}
      <div className="prescription-fields">
        <label>提醒日期<input type="date" min={batch.window_start} max={batch.window_end}
          value={date} onChange={event => setDate(event.target.value)} /></label>
        <label>通知時刻<input type="time" value={time} onChange={event => setTime(event.target.value)} /></label>
      </div>
      <div className="prescription-actions">
        <button type="button" disabled={!date || date < batch.window_start || date > batch.window_end ||
          !/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(time)} onClick={() => onSave(date, time)}>確認領藥提醒</button>
        {active && <button type="button" onClick={() => onSave(null, null)}>撤銷領藥提醒</button>}
      </div>
    </fieldset>}
  </details>;
}

export function PrescriptionPickupManager({ session, seniorId, optimizeImage, onSubmitting, onMedicationSaved }: {
  session: ApiSession; seniorId: number; optimizeImage: (file: File) => Promise<string>;
  onSubmitting: (busy: boolean) => void; onMedicationSaved: () => void;
}) {
  const [list, setList] = useState<PrescriptionSummary[] | null>(null);
  const [detail, setDetail] = useState<PrescriptionDetail | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [batch, setBatch] = useState<number | null>(null);
  const [edit, setEdit] = useState<BatchInput | null>(null);
  const [keepReminder, setKeepReminder] = useState(false);
  const [reconcile, setReconcile] = useState(false);
  const [creating, setCreating] = useState(false);
  const [draft, setDraft] = useState<MedicationDocumentDraft | null>(null);
  const [busy, setBusy] = useState(false);
  const [denied, setDenied] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [uncertain, setUncertain] = useState(false);
  const request = useRef<AbortController | null>(null);
  const pending = useRef<Pending | null>(null);

  useEffect(() => () => { request.current?.abort(); request.current = null; pending.current = null; }, []);

  const forget = useCallback(() => {
    pending.current = null; setUncertain(false); setList(null); setDetail(null); setSelected(null);
    setBatch(null); setEdit(null); setReconcile(false); setDraft(null); setCreating(false); setNotice("");
  }, []);

  const run = useCallback(async (operation: (signal: AbortSignal, current: () => boolean) => Promise<void>, mutation = false) => {
    if (request.current) return;
    const controller = new AbortController();
    request.current = controller;
    const current = () => request.current === controller;
    const timer = setTimeout(() => controller.abort(), 15_000);
    setBusy(true); setError("");
    if (mutation) onSubmitting(true);
    try { await operation(controller.signal, current); }
    catch (problem) {
      if (!current()) return;
      const status = problem instanceof VoCareApiError ? problem.status : 0;
      if ([401, 403, 503].includes(status)) {
        forget(); setDenied(true);
        setError(status === 503 ? "領藥管理目前無法使用。" : "目前無權管理這份處方箋。");
      } else if ([404, 409, 410].includes(status)) {
        pending.current = null; setUncertain(false); setDetail(null); setEdit(null); setReconcile(false); setDraft(null);
        setError(status === 409 ? "這批資料已更新。請重新載入並確認目前狀態。" : "目前無法取得這張處方箋。");
      } else if (status === 422) {
        pending.current = null; setUncertain(false);
        setError(problem instanceof VoCareApiError && problem.details.length
          ? problem.details.map(item => item.message).join("。") : "請檢查日期、領取狀態與實領品項是否一致。");
      } else {
        setUncertain(!!pending.current);
        setError(pending.current ? "尚未確認結果，可用同一份內容重試。" : "暫時無法載入，請重試。");
      }
    } finally {
      clearTimeout(timer);
      if (current()) { request.current = null; setBusy(false); }
      if (mutation) onSubmitting(false);
    }
  }, [forget, onSubmitting]);

  const loadList = useCallback(() => run(async (signal, current) => {
    const result = await vocareApi.prescriptions(session, seniorId, signal);
    if (current()) { setList(result); setDenied(false); }
  }), [run, session, seniorId]);

  // Start loading after the effect returns: run() marks the panel busy, which must not happen during the effect.
  useEffect(() => {
    let active = true;
    queueMicrotask(() => { if (active) void loadList(); });
    return () => { active = false; };
  }, [loadList]);

  function open(id: string) {
    setSelected(id); setDetail(null); setBatch(null); setEdit(null); setReconcile(false); setDraft(null);
    void run(async (signal, current) => {
      const result = await vocareApi.prescription(session, seniorId, id, signal);
      if (!current()) return;
      setDetail(result);
      setList(previous => previous?.map(item => item.id === result.id ? result : item) ?? null);
    });
  }

  function backToList() {
    pending.current = null; setUncertain(false); setSelected(null); setDetail(null); setBatch(null);
    setEdit(null); setReconcile(false); setDraft(null); setCreating(false); setError("");
    void loadList();
  }

  function send(attempt: Pending) {
    if (request.current || !selected) return;
    const id = selected;
    pending.current = attempt;
    void run(async (signal, current) => {
      if (attempt.kind !== "transfer") {
        const { batch } = attempt;
        if (attempt.kind === "reminder") {
          const result = await vocareApi.setPickupReminder(session, seniorId, id, batch.sequence, attempt.payload, signal);
          if (result.batch_id !== batch.id || result.revision !== batch.revision + 1) throw new Error("Invalid reminder receipt");
        } else {
          const result = await vocareApi.updatePickupBatch(session, seniorId, id, batch.sequence, attempt.payload, signal);
          if (result.id !== batch.id || result.revision !== batch.revision + 1) throw new Error("Invalid batch receipt");
        }
        const latest = await vocareApi.prescription(session, seniorId, id, signal);
        if (!current()) return;
        setDetail(latest); setEdit(null);
        setNotice(attempt.kind === "change" ? "已更新領藥批次。"
          : attempt.payload.reminder_date ? "已設定領藥提醒。" : "已撤銷領藥提醒。");
      } else {
        const result = await vocareApi.transferPickupBatch(session, seniorId, id, attempt.batch.sequence, attempt.payload, signal);
        if (!current()) return;
        if (!result.transfer_id || !result.draft.review || !result.draft.medications.length ||
            result.draft.medications.some(item => !result.draft.review?.row_ids[item.row_id])) throw new Error("Invalid transfer draft");
        setDraft(result.draft); setReconcile(false);
      }
      pending.current = null; setUncertain(false);
    }, true);
  }

  const currentBatch = detail?.batches.find(item => item.sequence === batch);
  const editCurrentBatch = () => {
    if (!currentBatch) return;
    setKeepReminder(false);
    setEdit({ window_start: currentBatch.window_start, window_end: currentBatch.window_end,
      planned_date: currentBatch.planned_date, actual_date: currentBatch.actual_date, status: currentBatch.status });
  };
  const changedDates = edit && currentBatch && ["planned_date", "window_start", "window_end"].some(key =>
    edit[key as keyof BatchInput] !== currentBatch[key as keyof BatchInput]);
  const canKeepReminder = edit && currentBatch && hasActiveReminder(currentBatch) && !changedDates &&
    edit.status === "partially_collected" &&
    (edit.status !== currentBatch.status || edit.actual_date !== currentBatch.actual_date);

  if (creating) return <MedicationDocumentReview session={session} seniorId={seniorId} optimizeImage={optimizeImage}
    prescriptionOnly onSubmitting={onSubmitting} onCancel={backToList} onPrescriptionSaved={id => {
      setCreating(false); setNotice("已儲存處方箋與批次。"); open(id);
    }} />;
  if (draft) return <MedicationDocumentReview key={draft.review?.draft_id} session={session} seniorId={seniorId}
    optimizeImage={optimizeImage} initialPickupDraft={draft} onSubmitting={onSubmitting}
    onCancel={() => selected && open(selected)} onSaved={() => {
      onMedicationSaved(); setNotice("已儲存實領用藥。"); if (selected) open(selected);
    }} />;

  return <section className="prescription-panel" aria-label="領藥管理內容">
    {busy && <p role="status">處理中，請稍候。</p>}
    {error && <p role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {denied ? <button type="button" disabled={busy} onClick={() => void loadList()}>重新查詢權限與處方</button>
      : !selected ? <>
        <button type="button" disabled={busy || !list} onClick={() => { setCreating(true); setNotice(""); }}>拍攝處方箋</button>
        {list ? list.length ? <ul className="prescription-list">{list.map(item => <li key={item.id}>
          <button type="button" disabled={busy} onClick={() => { setNotice(""); open(item.id); }}>
            <strong>{prescriptionTypes[item.prescription_type]}</strong>
            <span>開立日 {item.issued_date} · 已完成 {item.collected_count}／{item.approved_pickup_count} 次</span>
          </button>
        </li>)}</ul> : <p>目前沒有可管理的處方箋。</p>
          : !busy && <button type="button" onClick={() => void loadList()}>重試讀取處方</button>}
      </> : <>
        <button type="button" disabled={busy} onClick={backToList}>返回處方清單</button>
        {!detail && !busy && <button type="button" onClick={() => open(selected)}>重新載入處方</button>}
        {detail && <>
          <h3>{prescriptionTypes[detail.prescription_type]}</h3>
          <p>開立日 {detail.issued_date}</p>
          {detail.source_rows.some(row => row.confirmed) && <details>
            <summary>已確認的處方用藥</summary>
            <ul>{detail.source_rows.filter(row => row.confirmed).map(row => <li key={row.id}>
              {row.confirmed?.name} ／ {row.confirmed?.strength ?? "規格未載明"} ／ 每次 {row.confirmed?.dosage}
            </li>)}</ul>
          </details>}
          <p>已完成 {detail.collected_count}／{detail.approved_pickup_count} 次
            · 部分領取 {detail.partially_collected_count} · 取消 {detail.cancelled_count} · 剩餘 {detail.remaining_count}</p>
          <label>選擇領藥批次<select disabled={busy || uncertain} value={batch ?? ""} onChange={event => {
            setBatch(event.target.value ? Number(event.target.value) : null); setEdit(null); setReconcile(false); setError(""); setNotice("");
          }}>
            <option value="">請選擇</option>
            {detail.batches.map(item => <option key={item.id} value={item.sequence}>
              第 {item.sequence} 批 · {pickupStatuses[item.status]}
            </option>)}
          </select></label>
          {currentBatch && <section className="prescription-panel" aria-label={`第 ${currentBatch.sequence} 批`}>
            <h4>第 {currentBatch.sequence} 批 · {pickupStatuses[currentBatch.status]}</h4>
            <dl>
              <div><dt>可領期間</dt><dd>{currentBatch.window_start && currentBatch.window_end
                ? `${currentBatch.window_start} ～ ${currentBatch.window_end}` : "未確認"}</dd></div>
              <div><dt>計畫領藥日</dt><dd>{currentBatch.planned_date ?? "未設定"}</dd></div>
              <div><dt>實際領取日</dt><dd>{currentBatch.actual_date ?? "未確認"}</dd></div>
            </dl>
            {!edit && !reconcile && !uncertain && <>
              {currentBatch.status !== "collected" && currentBatch.status !== "cancelled" &&
                <button type="button" disabled={busy} onClick={editCurrentBatch}>更新日期或領取狀態</button>}
              {currentBatch.medication_submission_id ? <p>已轉入用藥管理。</p> : currentBatch.status === "collected" &&
                <button type="button" disabled={busy} onClick={() => {
                  if (currentBatch.transfer_id) send({ kind: "transfer", batch: currentBatch,
                    payload: { revision: currentBatch.revision, resume: true } });
                  else setReconcile(true);
                }}>{currentBatch.transfer_id ? "繼續核對實領用藥" : "核對實領用藥"}</button>}
              <PickupReminderSettings key={`${currentBatch.id}-${currentBatch.revision}`} batch={currentBatch} disabled={busy}
                onSave={(date, time) => send({ kind: "reminder", batch: currentBatch, payload: {
                  revision: currentBatch.revision, idempotency_key: crypto.randomUUID(), reminder_date: date, reminder_time: time,
                } })} />
            </>}
            {edit && <fieldset disabled={busy || uncertain}>
              <legend>確認批次變更</legend>
              <PickupBatchFields value={edit} onChange={setEdit} alreadyPartial={currentBatch.status === "partially_collected"} />
              {edit.status === "cancelled" && <p>儲存後此批將取消。</p>}
              {hasActiveReminder(currentBatch) && (changedDates || edit.status === "collected" || edit.status === "cancelled") &&
                <p>這次變更會撤銷原有待發提醒。</p>}
              {canKeepReminder && <label><input type="checkbox" checked={keepReminder}
                onChange={event => setKeepReminder(event.target.checked)} />尚有待領藥物，保留原提醒</label>}
              <div className="prescription-actions">
                <button type="button" onClick={() => {
                  try { send({ kind: "change", batch: currentBatch, payload: { ...confirmedBatch(edit),
                    revision: currentBatch.revision, idempotency_key: crypto.randomUUID(),
                    ...(canKeepReminder ? { keep_pickup_reminder: keepReminder } : {}) } }); }
                  catch (problem) { setError((problem as Error).message); }
                }}>確認批次變更</button>
                <button type="button" onClick={() => { setEdit(null); setError(""); }}>放棄修改</button>
              </div>
            </fieldset>}
            {reconcile && <Reconciliation key={currentBatch.id} prescription={detail} busy={busy || uncertain}
              onCancel={() => { setReconcile(false); setError(""); }} onSubmit={items =>
                send({ kind: "transfer", batch: currentBatch, payload: { revision: currentBatch.revision,
                  idempotency_key: crypto.randomUUID(), items } })} />}
            {uncertain && <button type="button" disabled={busy} onClick={() => { if (pending.current) send(pending.current); }}>
              重試同一筆操作
            </button>}
          </section>}
        </>}
      </>}
  </section>;
}
