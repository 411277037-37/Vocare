"use client";

import { useEffect, useId, useRef } from "react";
import { Check, ClipboardList, Clock3, Info, Pill, Plus, Trash2, Utensils, X } from "lucide-react";

export type MedicationDraft = {
  clientId?: string;
  name: string;
  dosage: string;
  instruction: string;
  scheduleText: string;
  scheduleChoice?: string;
  timesText: string;
  confidence?: number;
  savedId?: number;
  saveError?: string;
  saveUncertain?: boolean;
};

const mealOptions = ["飯前", "飯後", "隨餐", "睡前", "其他"];

// These four exact values are the suffixes written by this editor. Keep any
// other prescription wording intact instead of trying to interpret it.
export function readMedicationInstructions(value: string | null) {
  const instruction = value ?? "";
  const separator = instruction.lastIndexOf("；");
  const timing = instruction.slice(separator + 1).trim();
  return mealOptions.slice(0, 4).includes(timing)
    ? { instruction: separator < 0 ? "" : instruction.slice(0, separator), scheduleText: timing }
    : { instruction, scheduleText: "" };
}

function timeSlots(value: string) {
  return value.split(/[，,]/).flatMap(part => part.trim() ? part.trim().split(/\s+/) : [""]);
}

export function medicationDraftErrors(draft: MedicationDraft) {
  const slots = timeSlots(draft.timesText);
  const times = [...new Set(slots.filter(Boolean))];
  return {
    name: !draft.name.trim() ? "請填寫藥品名稱" : draft.name.length > 100 ? "藥品名稱不可超過 100 字" : "",
    dosage: !draft.dosage.trim() ? "請填寫每次劑量" : draft.dosage.length > 100 ? "劑量不可超過 100 字" : "",
    timesText: slots.some(time => !time) || !times.length || times.length > 8 || times.some(time => !/^([01]\d|2[0-3]):[0-5]\d$/.test(time))
      ? "請填寫 1 至 8 個有效時間，使用 24 小時制，例如 08:00。" : "",
    instruction: [draft.instruction.trim(), draft.scheduleText.trim()].filter(Boolean).join("；").length > 300
      ? "注意事項與藥袋服法合計不可超過 300 字" : "",
  };
}

type Props = {
  draft: MedicationDraft;
  index: number;
  disabled: boolean;
  showErrors: boolean;
  structureLocked: boolean;
  focusOnMount?: boolean;
  onChange: (key: keyof MedicationDraft, value: string) => void;
  onAdd?: () => void;
  onRemove?: () => void;
};

export function MedicationDraftEditor({ draft, index, disabled, showErrors, structureLocked, focusOnMount, onChange, onAdd, onRemove }: Props) {
  const id = useId();
  const errors = medicationDraftErrors(draft);
  const error = (key: keyof typeof errors) => showErrors ? errors[key] : "";
  const slots = timeSlots(draft.timesText);
  const timeInputs = useRef<(HTMLInputElement | null)[]>([]);
  const previousSlotCount = useRef(slots.length);
  useEffect(() => {
    const added = slots.length > previousSlotCount.current;
    previousSlotCount.current = slots.length;
    if (added && !disabled) timeInputs.current[slots.length - 1]?.focus();
  }, [slots.length, disabled]);
  const choice = draft.scheduleChoice ?? (mealOptions.includes(draft.scheduleText) ? draft.scheduleText : draft.scheduleText ? "其他" : "");
  const changeTime = (slot: number, value: string) => onChange("timesText", slots.map((time, i) => i === slot ? value : time).join(", "));
  const errorMessage = (key: keyof typeof errors) => error(key)
    ? <p className="medication-field-error" id={`${id}-${key}-error`} role="alert">{error(key)}</p> : null;

  return <section className="medication-draft medication-editor-card" aria-label={`第 ${index + 1} 筆用藥`}>
    <header className="medication-draft-header">
      <div><strong className="medication-draft-badge"><Pill aria-hidden="true" />第 {index + 1} 筆用藥</strong>
        {draft.confidence != null && <small>AI 辨識信心 {Math.round(draft.confidence * 100)}%</small>}</div>
      <div className="medication-draft-tools">
        {onAdd && <button className="medication-outline-button" disabled={disabled || structureLocked} onClick={onAdd}><Plus aria-hidden="true" />新增其他用藥</button>}
        {onRemove && <button className="medication-remove-draft" disabled={disabled || structureLocked} onClick={onRemove} aria-label={`移除第 ${index + 1} 筆用藥`}><Trash2 aria-hidden="true" />移除這筆</button>}
      </div>
    </header>
    {draft.savedId && <p className="medication-saved-note" role="status"><Check aria-hidden="true" />這筆已建立提醒，不會再次送出。</p>}
    {draft.saveError && <p className="medication-field-error" role="alert">{draft.saveError}</p>}

    <div className="medication-field">
      <label htmlFor={`${id}-name`}><Pill aria-hidden="true" />藥品名稱 <span className="medication-required" aria-hidden="true">*</span></label>
      <input id={`${id}-name`} maxLength={100} disabled={disabled} required autoFocus={focusOnMount} aria-invalid={!!error("name")}
        aria-describedby={error("name") ? `${id}-name-error` : undefined} placeholder="例如：藥袋上的藥品名稱"
        value={draft.name} onChange={event => onChange("name", event.target.value)} />
      {errorMessage("name")}
    </div>
    <div className="medication-field">
      <label htmlFor={`${id}-dosage`}><ClipboardList aria-hidden="true" />每次劑量 <span className="medication-required" aria-hidden="true">*</span></label>
      <input id={`${id}-dosage`} maxLength={100} disabled={disabled} required aria-invalid={!!error("dosage")}
        aria-describedby={error("dosage") ? `${id}-dosage-error` : undefined} placeholder="例如：1 顆、半顆、1 包"
        value={draft.dosage} onChange={event => onChange("dosage", event.target.value)} />
      {errorMessage("dosage")}
    </div>

    <fieldset className="medication-meal-field" disabled={disabled}>
      <legend><Utensils aria-hidden="true" />藥袋服法 <span>（何時服用）</span></legend>
      <div className="medication-meal-options">{mealOptions.map(option => <label key={option} className={choice === option ? "is-selected" : ""}>
        <input type="radio" name={`${id}-meal`} value={option} checked={choice === option}
          onChange={() => { onChange("scheduleChoice", option); onChange("scheduleText", option === "其他" ? "" : option); }} />
        <span>{option}</span>
      </label>)}</div>
      {choice === "其他" && <label className="medication-custom-schedule" htmlFor={`${id}-schedule`}>
        <span>其他服法</span><input id={`${id}-schedule`} maxLength={200} disabled={disabled} placeholder="請依藥袋填寫其他服用方式"
          value={draft.scheduleText} onChange={event => onChange("scheduleText", event.target.value)} />
      </label>}
    </fieldset>

    <fieldset className="medication-times-field" disabled={disabled}>
      <legend><Clock3 aria-hidden="true" />提醒時間 <span className="medication-required" aria-hidden="true">*</span></legend>
      <div className="medication-time-list">{slots.map((time, slot) => <div className="medication-time-chip" key={slot}>
        <label htmlFor={`${id}-time-${slot}`}><span className="medication-visually-hidden">提醒時間 {slot + 1}</span><Clock3 aria-hidden="true" />
          <input id={`${id}-time-${slot}`} ref={element => { timeInputs.current[slot] = element; }} className="medication-time-input" type="text" inputMode="text" maxLength={5} placeholder="HH:MM" required
            aria-label={`第 ${index + 1} 筆用藥的第 ${slot + 1} 個提醒時間`} aria-invalid={!!error("timesText")}
            aria-describedby={error("timesText") ? `${id}-timesText-error` : `${id}-times-hint`}
            value={time} onChange={event => changeTime(slot, event.target.value)} />
        </label>
        <button className="medication-remove-time" disabled={disabled || slots.length === 1} aria-label={`移除第 ${index + 1} 筆用藥的第 ${slot + 1} 個提醒時間`}
          onClick={() => onChange("timesText", slots.filter((_, i) => i !== slot).join(", "))}><X aria-hidden="true" /></button>
      </div>)}
        <button className="medication-outline-button" disabled={disabled || slots.length >= 8} onClick={() => onChange("timesText", `${draft.timesText}, `)}><Plus aria-hidden="true" />新增時間</button>
      </div>
      {errorMessage("timesText")}
      <p className="medication-time-hint" id={`${id}-times-hint`}><Info aria-hidden="true" /><span>使用 24 小時制，例如 08:00、19:00；一天只提醒一次時，保留一個時間即可。</span></p>
    </fieldset>

    <div className="medication-field medication-notes-field">
      <label htmlFor={`${id}-instruction`}><ClipboardList aria-hidden="true" />注意事項 <span className="medication-optional">（選填）</span></label>
      <textarea id={`${id}-instruction`} maxLength={300} rows={3} disabled={disabled} aria-invalid={!!error("instruction")}
        aria-describedby={error("instruction") ? `${id}-instruction-error` : undefined} placeholder="例如：請配開水服用，或填寫藥袋上的注意事項。"
        value={draft.instruction} onChange={event => onChange("instruction", event.target.value)} />
      {errorMessage("instruction")}
      <small className="medication-character-count">{draft.instruction.length} / 300</small>
    </div>
  </section>;
}
