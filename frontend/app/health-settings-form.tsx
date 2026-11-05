"use client";
import { useRef, useState, useEffect, useId } from "react";
import type { ApiSeniorSettings } from "./vocare-api";
import { CUP_SIZES, cupSize, validCup } from "./water-cups";
import { parseMeasurement } from "./health-settings-data";
import { playUiSound } from "./ui-sounds";

export type HealthMeasurements = { height_cm: number; weight_kg: number; water_cup_ml: number };
export function HealthSettingsForm({ settings, onSave }: {
  settings: ApiSeniorSettings | null;
  onSave: (values: HealthMeasurements | { water_cup_ml: number }) => Promise<void>;
}) {
  const id = useId();
  const [cup, setCup] = useState(200);
  const [cupMessage, setCupMessage] = useState("");
  const [height, setHeight] = useState("");
  const [weight, setWeight] = useState("");
  const [attempted, setAttempted] = useState(false);
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const busy = useRef(false), initialized = useRef(false), mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  useEffect(() => {
    // Polling must never replace the user's unfinished edits.
    if (settings && !initialized.current) {
      initialized.current = true;
      setCup(cupSize(settings.water_cup_ml));
      setHeight(settings.height_cm == null ? "" : String(settings.height_cm));
      setWeight(settings.weight_kg == null ? "" : String(settings.weight_kg));
    }
  }, [settings]);
  const values = { height_cm: parseMeasurement(height, "height"), weight_kg: parseMeasurement(weight, "weight") };
  return <form className="health-settings-form" aria-label="健康基本資料" noValidate onSubmit={async event => {
    event.preventDefault();
    if (busy.current || !settings) return;
    setAttempted(true); setMessage("");
    if (values.height_cm === null || values.weight_kg === null || !validCup(cup)) return;
    busy.current = true; setSaving(true);
    try {
      await onSave({ height_cm: values.height_cm, weight_kg: values.weight_kg, water_cup_ml: cup });
      if (mounted.current) { setMessage("健康基本資料已儲存。"); void playUiSound("success"); }
    } catch {
      if (mounted.current) { setMessage("未能確認儲存成功，請稍後再試。你的輸入仍保留。"); void playUiSound("error"); }
    } finally {
      busy.current = false;
      if (mounted.current) setSaving(false);
    }
  }}>
    <h3>健康基本資料</h3>
    <p>目前每日飲水建議量依體重計算：每公斤 25 ml。</p>
    <p>此數值為一般估算；若醫師有交代限制飲水量，請以醫師建議為準。</p>
    {!settings && <p role="status">暫時無法取得個人資料，請稍後再試。</p>}
    {([{ key: "height", label: "身高（cm）", text: height, set: setHeight, value: values.height_cm, range: "50～250" },
      { key: "weight", label: "體重（kg）", text: weight, set: setWeight, value: values.weight_kg, range: "10～400" }] as const).map(field => <div key={field.key}>
      <label htmlFor={`${id}-${field.key}`}>{field.label}</label>
      <input id={`${id}-${field.key}`} type="text" inputMode="decimal" autoComplete="off" value={field.text} disabled={saving || !settings}
        aria-invalid={attempted && field.value === null} aria-describedby={`${id}-${field.key}-hint`}
        onChange={event => { field.set(event.target.value); setMessage(""); }} />
      <p id={`${id}-${field.key}-hint`} role={attempted && field.value === null ? "alert" : undefined}>
        {attempted && field.value === null ? `請輸入 ${field.range} 的有效數字，可含小數。` : `可填 ${field.range}，可含小數。`}
      </p>
    </div>)}
    <label htmlFor={`${id}-cup`}>常用水杯容量</label>
    <select id={`${id}-cup`} value={cup} disabled={saving || !settings} onChange={event => { setCup(Number(event.target.value)); setCupMessage(""); }}>
      {CUP_SIZES.map(size => <option key={size} value={size}>{size} ml</option>)}
    </select>
    <p>選擇平常最常使用的水杯容量，之後可直接按「喝一杯」記錄。</p>
    <button type="button" disabled={saving || !settings} onClick={async () => {
      if (busy.current || !settings || !validCup(cup)) return;
      busy.current = true; setSaving(true); setCupMessage("");
      try { await onSave({ water_cup_ml: cup }); if (mounted.current) { setCupMessage("水杯容量已儲存。"); void playUiSound("success"); } }
      catch { if (mounted.current) { setCupMessage("儲存失敗，請再試一次。你的選擇仍保留。"); void playUiSound("error"); } }
      finally { busy.current = false; if (mounted.current) setSaving(false); }
    }}>儲存水杯容量</button>
    <p role="status">{cupMessage}</p>
    <button type="submit" className="primary-wide" disabled={saving || !settings}>{saving ? "儲存中…" : "儲存健康資料"}</button>
    <p role="status" aria-live="polite">{message}</p>
  </form>;
}
