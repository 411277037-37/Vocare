"use client";

import { useState } from "react";
import type { PickupBatchValues, PickupStatus, PrescriptionSubmitRequest } from "./vocare-api";

export const pickupStatuses: Record<PickupStatus, string> = {
  not_collected: "未領取", partially_collected: "部分領取", collected: "已領取", cancelled: "取消",
};
export const prescriptionTypes = { general: "一般處方箋", chronic_refill: "慢性病連續處方箋" };

export type BatchInput = Omit<PickupBatchValues, "status"> & { status: PickupStatus | "" };
export const emptyBatch = (): BatchInput => ({
  window_start: "", window_end: "", planned_date: null, actual_date: null, status: "",
});
export const hasActual = (status: BatchInput["status"]) => status === "collected" || status === "partially_collected";

export function confirmedBatch(input: BatchInput): PickupBatchValues {
  const { window_start, window_end, planned_date, actual_date, status } = input;
  if (!status || !window_start || !window_end) throw new Error("請確認可領起日、可領迄日及領取狀態。");
  if (window_end < window_start) throw new Error("可領迄日不可早於起日。");
  if (hasActual(status) && !actual_date) throw new Error("請填寫實際領取日。");
  if ([planned_date, actual_date].some(day => day && (day < window_start || day > window_end))) {
    throw new Error("計畫或實際領取日必須在可領期間內。");
  }
  return { window_start, window_end, planned_date, actual_date: hasActual(status) ? actual_date : null, status };
}

export function PickupBatchFields({ value, onChange, alreadyPartial = false }: {
  value: BatchInput; onChange: (value: BatchInput) => void; alreadyPartial?: boolean;
}) {
  return <div className="prescription-fields">
    <label>可領起日<input type="date" value={value.window_start}
      onChange={event => onChange({ ...value, window_start: event.target.value })} /></label>
    <label>可領迄日<input type="date" value={value.window_end}
      onChange={event => onChange({ ...value, window_end: event.target.value })} /></label>
    <label>計畫領藥日（選填）<input type="date" value={value.planned_date ?? ""}
      onChange={event => onChange({ ...value, planned_date: event.target.value || null })} /></label>
    <label>領取狀態<select value={value.status} onChange={event => {
      const status = event.target.value as BatchInput["status"];
      onChange({ ...value, status, actual_date: hasActual(status) ? value.actual_date : null });
    }}>
      <option value="">請選擇</option>
      {Object.entries(pickupStatuses).filter(([key]) => !alreadyPartial || hasActual(key as PickupStatus))
        .map(([key, label]) => <option key={key} value={key}>{label}</option>)}
    </select></label>
    {hasActual(value.status) && <label>實際領取日<input type="date" value={value.actual_date ?? ""}
      onChange={event => onChange({ ...value, actual_date: event.target.value || null })} /></label>}
    {alreadyPartial && <p>已有領取紀錄，可改期或確認完成。原領取日須保留在可領期間內。</p>}
  </div>;
}

export function InitialPickupBatches({ count, busy, uncertain, onSave }: {
  count: number; busy: boolean; uncertain: boolean; onSave: (batches: PrescriptionSubmitRequest["batches"]) => void;
}) {
  const [batches, setBatches] = useState(() => Array.from({ length: count }, emptyBatch));
  const [index, setIndex] = useState(0);
  const [error, setError] = useState("");
  const ready = batches.reduce((total, batch) => {
    try { confirmedBatch(batch); return total + 1; } catch { return total; }
  }, 0);

  function submit() {
    const payload: PrescriptionSubmitRequest["batches"] = [];
    for (const [batchIndex, batch] of batches.entries()) {
      try { payload.push({ ...confirmedBatch(batch), sequence: batchIndex + 1 }); }
      catch (problem) {
        setIndex(batchIndex);
        setError(`第 ${batchIndex + 1} 批：${(problem as Error).message}`);
        return;
      }
    }
    onSave(payload);
  }

  return <section className="prescription-panel" aria-label="建立領藥批次">
    <h4>逐批確認可領期間</h4>
    <p>已填妥 {ready}／{count} 批。計畫日可留空，日期由你填寫。</p>
    <fieldset disabled={busy || uncertain}>
      <legend>第 {index + 1} 批</legend>
      {count > 1 && <label>選擇批次<select value={index} onChange={event => { setIndex(Number(event.target.value)); setError(""); }}>
        {batches.map((_, i) => <option key={i} value={i}>第 {i + 1} 批</option>)}
      </select></label>}
      <PickupBatchFields value={batches[index]} onChange={value => {
        setBatches(previous => previous.map((item, i) => i === index ? value : item));
        setError("");
      }} />
    </fieldset>
    {error && <p role="alert">{error}</p>}
    <button type="button" disabled={busy} onClick={submit}>{uncertain ? "重試確認儲存處方箋" : "確認儲存處方箋"}</button>
  </section>;
}
