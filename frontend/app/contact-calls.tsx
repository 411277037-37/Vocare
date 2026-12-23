"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AccessibleDialog } from "./accessible-dialog";
import { Info, MoreHorizontal, Pencil, Phone, PhoneOff, Plus, Siren, Star, UserX, X } from "lucide-react";
import { vocareApi, VoCareApiError, type ApiContact, type ApiCallRecord, type ApiSession, type CallSource, type CallStatus, type ContactInput } from "./vocare-api";
import { CALL_SOURCE_LABELS, CALL_STATUS_LABELS, matchContacts } from "./contact-matching";

const demoNotice = "模擬通話，不會真的撥出電話";
const errorText = (error: unknown) => error instanceof VoCareApiError && error.status === 403 ? "未授權查看或操作聯絡資料" : error instanceof Error ? error.message : "API 失敗，請稍後重試";

type ContactField = "name" | "relationship" | "phone" | "display_order";
const CONTACT_FIELD_LABELS: Record<ContactField, string> = { name: "姓名", relationship: "關係", phone: "電話號碼", display_order: "顯示順序" };

/** Same rules as the backend's normalize_phone, so the reason shows before saving. Returns null when the number is accepted. */
export function contactPhoneProblem(value: string): string | null {
  const text = value.trim();
  if (!text) return "請輸入電話號碼。";
  if (text.length > 30 || !/^[+0-9() -]+$/.test(text)) return "電話號碼只能有數字、空格、括號、橫線，或開頭的 +。";
  let number = text.replace(/[() -]/g, "");
  if (number.startsWith("+8860")) number = "+886" + number.slice(5);
  if (number.startsWith("+886")) number = "0" + number.slice(4);
  if (/^(09\d{8}|0[2-8]\d{7,8})$/.test(number)) return null;
  if (/^\+[1-9]\d{7,14}$/.test(number) && new Set(number.slice(1)).size > 1) return null;
  if (number === "119") return "119 請使用「119 系統緊急選項」，不能存成聯絡人。";
  if (number.startsWith("09")) return `手機號碼要 09 開頭共 10 碼，現在是 ${number.length} 碼，例如 0912345678。`;
  return "請輸入完整的電話號碼：手機 10 碼（例如 0912345678），市話要加區碼（例如 02-2345-6789），國外號碼請加國碼（例如 +81 3 1234 5678）。";
}

function contactFieldProblems(draft: ContactInput): Partial<Record<ContactField, string>> {
  const problems: Partial<Record<ContactField, string>> = {};
  for (const field of ["name", "relationship"] as const) {
    if (draft[field].includes("119") || draft[field] === "緊急服務") problems[field] = `${CONTACT_FIELD_LABELS[field]}不能包含 119；119 請使用系統緊急選項。`;
  }
  const phone = contactPhoneProblem(draft.phone);
  if (phone) problems.phone = phone;
  return problems;
}

/** Turns the backend's 422 field details into the same per-field messages. */
function backendFieldProblems(error: unknown): Partial<Record<ContactField, string>> {
  if (!(error instanceof VoCareApiError) || error.status !== 422) return {};
  const problems: Partial<Record<ContactField, string>> = {};
  for (const detail of error.details) {
    const field = detail.location?.at(-1);
    if (!field || !(field in CONTACT_FIELD_LABELS)) continue;
    const message = String(detail.message ?? "").replace(/^Value error,\s*/, "");
    problems[field as ContactField] ??= /[\u3400-\u9fff]/.test(message) ? message : `請確認${CONTACT_FIELD_LABELS[field as ContactField]}。`;
  }
  return problems;
}

export function ContactEditor({ session, seniorId, contact, onSaved, onCancel }: { session: ApiSession; seniorId: number; contact?: ApiContact; onSaved: () => void; onCancel: () => void }) {
  const [draft, setDraft] = useState<ContactInput>(contact ?? { name: "", relationship: "", phone: "", is_favorite: false, display_order: 0, is_emergency_contact: false });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Partial<Record<ContactField, string>>>({});
  const lock = useRef(false);
  const fieldSummary = (problems: Partial<Record<ContactField, string>>) => (Object.keys(problems) as ContactField[]).map(field => CONTACT_FIELD_LABELS[field]).join("、");
  async function save() {
    if (lock.current) return;
    const problems = contactFieldProblems(draft);
    if (Object.keys(problems).length) { setFieldErrors(problems); setError(`請修正${fieldSummary(problems)}，還沒有儲存。`); return; }
    lock.current = true; setBusy(true); setError(""); setFieldErrors({});
    const payload: ContactInput = { name: draft.name, relationship: draft.relationship, phone: draft.phone, is_favorite: draft.is_favorite, display_order: draft.display_order, is_emergency_contact: draft.is_emergency_contact };
    try {
      if (contact) await vocareApi.updateContact(session, contact.id, payload);
      else await vocareApi.createContact(session, seniorId, payload);
      onSaved();
    } catch (error) {
      const fromBackend = backendFieldProblems(error);
      setFieldErrors(fromBackend);
      setError(Object.keys(fromBackend).length ? `請修正${fieldSummary(fromBackend)}，還沒有儲存。` : errorText(error));
    }
    finally { lock.current = false; setBusy(false); }
  }
  function edit(field: ContactField, value: string | number) {
    setDraft(current => ({ ...current, [field]: value }));
    if (fieldErrors[field]) setFieldErrors(current => { const next = { ...current }; delete next[field]; return next; });
  }
  const fieldError = (field: ContactField) => fieldErrors[field] ? <small className="contact-field-error" id={`contact-${field}-error`}>{fieldErrors[field]}</small> : null;
  const invalid = (field: ContactField) => fieldErrors[field] ? { "aria-invalid": true, "aria-describedby": `contact-${field}-error` } as const : {};
  return <form className="contact-editor" onSubmit={event => { event.preventDefault(); void save(); }}>
    <h3>{contact ? "編輯聯絡人" : "新增聯絡人"}</h3>
    <label>姓名<input required maxLength={80} value={draft.name} onChange={e => edit("name", e.target.value)} {...invalid("name")} />{fieldError("name")}</label>
    <label>關係<input required maxLength={30} value={draft.relationship} onChange={e => edit("relationship", e.target.value)} {...invalid("relationship")} />{fieldError("relationship")}</label>
    <label>電話號碼<input required type="tel" inputMode="tel" autoComplete="tel" maxLength={30} placeholder="例如 0912345678" value={draft.phone} onChange={e => edit("phone", e.target.value)} {...invalid("phone")} />{fieldError("phone") ?? <small className="contact-field-hint">手機 10 碼；市話請加區碼</small>}</label>
    <label>顯示順序<input required type="number" min={0} max={10000} step={1} value={draft.display_order} onChange={e => edit("display_order", Number(e.target.value))} {...invalid("display_order")} />{fieldError("display_order")}</label>
    <label><input type="checkbox" checked={draft.is_favorite} onChange={e => setDraft({ ...draft, is_favorite: e.target.checked })} />常用聯絡人</label>
    <label><input type="checkbox" checked={draft.is_emergency_contact} onChange={e => setDraft({ ...draft, is_emergency_contact: e.target.checked })} />緊急聯絡人（一般聯絡人，非 119）</label>
    {error && <p role="alert">{error}</p>}
    <button type="submit" className="primary-wide" disabled={busy}>儲存聯絡人</button><button type="button" className="secondary-wide" disabled={busy} onClick={onCancel}>取消</button>
  </form>;
}

type CallDialogProps = { session: ApiSession | null; seniorId: number; request: { query?: string; source: CallSource; emergency?: boolean; addContact?: boolean }; onClose: () => void; allowed?: boolean };
export function CallDialog(props: CallDialogProps) {
  if (props.allowed === false) return <div className="overlay"><AccessibleDialog onDismiss={props.onClose} className="dialog" aria-label="通話未授權"><p role="alert">未授權查看或操作聯絡資料</p><button className="primary-wide" onClick={props.onClose}>關閉</button></AccessibleDialog></div>;
  return <DemoCallDialog key={`${props.session?.role}:${props.session?.profileId}:${props.seniorId}`} {...props} />;
}

function DemoCallDialog({ session, seniorId, request, onClose }: CallDialogProps) {
  const [contacts, setContacts] = useState<ApiContact[]>([]);
  const [selected, setSelected] = useState<ApiContact | "119" | null>(request.emergency ? "119" : null);
  const [extraConfirmation, setExtraConfirmation] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [call, setCall] = useState<ApiCallRecord | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [editing, setEditing] = useState(!!request.addContact);
  const [reload, setReload] = useState(0);
  // 全部 or only the contacts the family marked 常用 (is_favorite); a filter of the real list, nothing else.
  const [tab, setTab] = useState<"all" | "favorite">("all");
  const key = useRef<string | null>(null);
  const lock = useRef(false);
  const confirmed = useRef(false);

  useEffect(() => {
    let active = true;
    async function load() {
      if (!session) { setError("後端尚未連線"); setLoading(false); return; }
      setLoading(true); setError("");
      try {
        const rows = await vocareApi.contacts(session, seniorId);
        if (!active) return;
        const matches = request.query ? matchContacts(request.query, rows) : rows;
        setContacts(matches);
        if (request.query && matches.length === 1) setSelected(matches[0]);
        if (request.query && matches.length === 0) setError("找不到這位聯絡人");
      } catch (error) { if (active) { setContacts([]); setSelected(null); setError(errorText(error)); } }
      finally { if (active) setLoading(false); }
    }
    void load();
    return () => { active = false; };
  }, [session, seniorId, request, reload]);

  useEffect(() => {
    if (call?.status !== "connected" || !call.connected_at) return;
    const update = () => setElapsed(Math.max(0, Math.floor((Date.now() - Date.parse(call.connected_at!)) / 1000)));
    update(); const timer = window.setInterval(update, 1000);
    return () => window.clearInterval(timer);
  }, [call]);

  async function run(action: () => Promise<void>) {
    if (lock.current || !session) return;
    lock.current = true; setBusy(true); setError("");
    try { await action(); }
    catch (error) { setError(errorText(error)); }
    finally { lock.current = false; setBusy(false); }
  }
  function confirm() {
    if (!session || !selected || confirmed.current) return;
    if (selected === "119" && !extraConfirmation) { setExtraConfirmation(true); return; }
    void run(async () => {
      key.current ??= crypto.randomUUID();
      const record = await vocareApi.createCall(session, seniorId, {
        ...(selected === "119" ? { system_target: "119" as const } : { contact_id: selected.id }),
        source: selected === "119" ? "emergency" : request.source,
        idempotency_key: key.current!, emergency_confirmed: selected === "119",
      });
      confirmed.current = true;
      setCall(record);
      if (record.status === "initiated") setCall(await vocareApi.updateCall(session, record.id, "ringing"));
    });
  }
  function transition(status: Exclude<CallStatus, "initiated">) {
    if (session && call) void run(async () => setCall(await vocareApi.updateCall(session, call.id, status)));
  }
  const finished = call && ["ended", "cancelled", "failed"].includes(call.status);
  const heading = call ? `${call.relationship_snapshot}${call.name_snapshot}`
    : selected ? (extraConfirmation ? "再次確認：119 緊急求助" : `要打給${selected === "119" ? "119" : selected.relationship + selected.name}嗎？`)
    : "你想打給誰？";
  // The person (or 119) shown large on the confirm and calling steps.
  const urgent = call ? call.system_target === "119" || call.name_snapshot === "119" : selected === "119";
  const face = urgent ? "119" : selected && selected !== "119" ? selected.initials : call ? call.name_snapshot.slice(0, 1) : "";
  const favorites = contacts.filter(contact => contact.is_favorite);
  const shown = tab === "favorite" ? favorites : contacts;
  return <div className="overlay call-overlay"><AccessibleDialog onDismiss={(!call || finished) && !busy ? onClose : undefined} className={`dialog call-dialog contact-call-dialog${face ? " is-person" : ""}${call ? ` is-${call.status}` : ""}`} role="dialog" aria-modal="true" aria-labelledby="call-heading">
    {(!call || finished) && <button className="dialog-close" disabled={busy} onClick={onClose} aria-label="關閉通話視窗"><X /></button>}
    <header className="call-head">
      {face ? <span className={`call-face${urgent ? " is-urgent" : ""}`} aria-hidden="true">{face}</span> : <span className="call-head-icon" aria-hidden="true"><Phone /></span>}
      <h2 id="call-heading">{heading}</h2>
    </header>
    {/* One quiet note instead of a badge above the question: this is a demo and never dials. */}
    <p className="call-demo-info"><Info aria-hidden="true" /><span><strong className="call-demo-badge">{demoNotice}</strong><span className="call-demo-note">響鈴、接通、計時與掛斷均為展示流程。</span></span></p>
    {call ? <div className="call-live">
      <p className={`call-status is-${call.status}`} role="status">{CALL_STATUS_LABELS[call.status]}</p>
      <strong className="demo-duration">{finished ? call.duration_seconds : call.status === "connected" ? elapsed : 0} 秒</strong>
      {call.status === "initiated" && <button className="primary-wide" disabled={busy} onClick={() => transition("ringing")}>重試響鈴</button>}
      {call.status === "ringing" && <button className="primary-wide call-answer" disabled={busy} onClick={() => transition("connected")}>模擬接通</button>}
      {!finished && <button className="secondary-wide call-hangup" disabled={busy} onClick={() => transition(call.status === "connected" ? "ended" : "cancelled")}><PhoneOff />{call.status === "connected" ? "掛斷通話" : "取消通話"}</button>}
      {finished && <><p className="call-saved" role="status">結果已儲存；這是模擬通話，對方沒有真的接聽。</p><button className="primary-wide" onClick={onClose}>完成</button></>}
    </div> : selected ? <div className="call-confirm">
      {selected === "119" && <div className="danger-question" role="alert"><strong>這裡不會真的撥打 119。</strong><p>真實緊急情況請使用實際電話撥打 119，或請身邊的人協助。</p></div>}
      <button className={`call-confirm-button${urgent ? " is-urgent" : ""}`} disabled={busy || loading} onClick={confirm}><Phone />{extraConfirmation ? "確認，進入 119 模擬流程（不會撥號）" : "確認撥打"}</button>
      <button className="secondary-wide call-back" disabled={busy} onClick={onClose}>取消</button>
    </div> : <>
      {loading ? <p className="call-empty" role="status">正在載入聯絡人…</p> : <>
        {request.query && contacts.length > 1 && <p className="call-empty">找到多位符合的聯絡人，請選擇。</p>}
        {!contacts.length && !error && <p className="call-empty">尚無聯絡人，請新增或請已授權家屬協助。</p>}
        {!request.query && contacts.length > 0 && <div className="call-tabs" role="group" aria-label="顯示哪些聯絡人">
          <button type="button" aria-pressed={tab === "all"} onClick={() => setTab("all")}>全部</button>
          <button type="button" aria-pressed={tab === "favorite"} onClick={() => setTab("favorite")}>常用</button>
        </div>}
        {contacts.length > 0 && <p className="call-count">{tab === "favorite" ? `${favorites.length} 位常用聯絡人` : `${contacts.length} 位聯絡人`}</p>}
        {tab === "favorite" && contacts.length > 0 && !favorites.length && <p className="call-empty">還沒有設為常用的聯絡人。</p>}
        <div className="contact-list">{shown.map(contact => <button key={contact.id} onClick={() => { setSelected(contact); setError(""); }} aria-label={`打給${contact.relationship}${contact.name}`}>
          <span>{contact.initials}</span>
          <div><strong>{contact.name}{contact.is_favorite && <em className="call-favorite">常用</em>}</strong><small>{contact.relationship}</small></div>
          <i className="call-go" aria-hidden="true"><Phone />撥打</i>
        </button>)}</div>
        <div className="call-more">
          <button className="secondary-wide call-row is-urgent" aria-label="119 系統緊急選項（不會真的撥出）" onClick={() => { setSelected("119"); setExtraConfirmation(false); }}>
            <span className="call-row-icon" aria-hidden="true"><Siren /></span>
            <span className="call-row-text" aria-hidden="true"><strong>119</strong><small>系統緊急選項（不會真的撥出）</small></span>
            <i className="call-go" aria-hidden="true"><Phone />撥打</i>
          </button>
        </div>
        {session && !request.query && <button className="call-add" aria-expanded={editing} onClick={() => setEditing(!editing)}><Plus aria-hidden="true" />新增聯絡人</button>}
      </>}
      {editing && session && <ContactEditor session={session} seniorId={seniorId} onSaved={() => { setEditing(false); setReload(n => n + 1); }} onCancel={() => setEditing(false)} />}
    </>}
    {error && <p className="call-error" role="alert">{error}</p>}
    {error && !selected && !call && <button className="secondary-wide" onClick={() => setReload(n => n + 1)}>重新載入</button>}
  </AccessibleDialog></div>;
}

export function FamilyContactHistory({ session, seniorId, allowed, onCall }: { session: ApiSession | null; seniorId: number; allowed: boolean; onCall?: (query?: string) => void }) {
  if (!allowed || !session) return <section className="panel family-contact-hub"><div className="family-contact-notice"><p>未授權查看聯絡人及通話紀錄。</p></div></section>;
  return <AuthorizedFamilyContacts key={`${session.profileId}:${seniorId}`} session={session} seniorId={seniorId} onCall={onCall} />;
}

function ContactMoreMenu({ contact, busy, onEdit, onFavorite, onDeactivate }: {
  contact: ApiContact; busy: boolean; onEdit: () => void; onFavorite: () => void; onDeactivate: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState({ top: 0, left: 0, width: 240 });
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    if (!open || !trigger.current || !menu.current) return;
    const rect = trigger.current.getBoundingClientRect();
    const width = Math.min(240, window.innerWidth - 24);
    const height = menu.current.getBoundingClientRect().height;
    setPosition({ width, left: Math.max(12, Math.min(window.innerWidth - width - 12, rect.right - width)), top: rect.bottom + height + 18 <= window.innerHeight ? rect.bottom + 6 : Math.max(12, rect.top - height - 6) });
    menu.current.querySelector<HTMLButtonElement>("button")?.focus({ preventScroll: true });
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => { if (event.target instanceof Node && !menu.current?.contains(event.target) && !trigger.current?.contains(event.target)) setOpen(false); };
    const close = () => setOpen(false);
    document.addEventListener("pointerdown", outside);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", close, true);
    return () => { document.removeEventListener("pointerdown", outside); window.removeEventListener("resize", close); window.removeEventListener("scroll", close, true); };
  }, [open]);
  return <>
    <button ref={trigger} type="button" className="family-contact-more" aria-label={`${contact.name}的更多操作`} title="更多操作" aria-haspopup="menu" aria-expanded={open} disabled={busy} onClick={() => setOpen(value => !value)} onKeyDown={event => { if (event.key === "ArrowDown" || event.key === "ArrowUp") { event.preventDefault(); setOpen(true); } }}><MoreHorizontal aria-hidden="true" /></button>
    {open && createPortal(<div ref={menu} className="family-contact-more-menu" role="menu" aria-label={`聯絡人操作：${contact.name}`} style={position} onKeyDown={event => {
      const items = [...(menu.current?.querySelectorAll<HTMLButtonElement>("button:not(:disabled)") ?? [])];
      const index = items.indexOf(document.activeElement as HTMLButtonElement);
      if (event.key === "Escape") { event.preventDefault(); setOpen(false); trigger.current?.focus(); }
      else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
        event.preventDefault();
        const next = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : (index + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
        items[next]?.focus();
      } else if (event.key === "Tab") {
        event.preventDefault();
        const controls = [...document.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), textarea:not(:disabled), select:not(:disabled), [tabindex="0"], summary')].filter(element => !menu.current?.contains(element) && element.getClientRects().length > 0);
        const current = controls.indexOf(trigger.current!);
        setOpen(false); (controls[current + (event.shiftKey ? -1 : 1)] ?? trigger.current)?.focus();
      }
    }}>
      <button type="button" role="menuitem" disabled={busy} onClick={() => { setOpen(false); onEdit(); }}><Pencil aria-hidden="true" />編輯</button>
      <button type="button" role="menuitemcheckbox" aria-checked={!!contact.is_favorite} disabled={busy} onClick={() => { setOpen(false); onFavorite(); }}><Star aria-hidden="true" />{contact.is_favorite ? "取消常用" : "設為常用"}</button>
      <button type="button" role="menuitem" className="is-danger" disabled={busy} onClick={() => { setOpen(false); onDeactivate(); }}><UserX aria-hidden="true" />停用</button>
    </div>, document.body)}
  </>;
}

function AuthorizedFamilyContacts({ session, seniorId, onCall }: { session: ApiSession; seniorId: number; onCall?: (query?: string) => void }) {
  const [contacts, setContacts] = useState<ApiContact[]>([]);
  const [calls, setCalls] = useState<ApiCallRecord[]>([]);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState<ApiContact | "new" | null>(null);
  const [pendingDeactivate, setPendingDeactivate] = useState<ApiContact | null>(null);
  const [tab, setTab] = useState<"contacts" | "calls">("contacts");
  const [older, setOlder] = useState<ApiCallRecord[]>([]);
  const [more, setMore] = useState(false);
  const generation = useRef(0);
  const accessVersion = useRef(0);
  const exhausted = useRef(false);
  const actionLock = useRef(false);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const editorRef = useRef<HTMLDivElement>(null);
  const confirmationRef = useRef<HTMLDivElement>(null);
  const tabsRef = useRef<HTMLDivElement>(null);
  const clear = useCallback(() => {
    accessVersion.current++; exhausted.current = false;
    setContacts([]); setCalls([]); setOlder([]); setEditing(null);
    setPendingDeactivate(null); setMore(false);
  }, []);

  useEffect(() => {
    const current = ++generation.current;
    let active = true, running = false;
    async function refresh() {
      if (running || !session) return;
      running = true;
      try {
        const permissions = await vocareApi.familyLink(session, seniorId, session.profileId);
        if (!active || current !== generation.current) return;
        if (!permissions.can_use_messages) {
          clear(); setError("未授權查看聯絡人及通話紀錄"); return;
        }
        const [people, records] = await Promise.all([vocareApi.contacts(session, seniorId), vocareApi.callRecords(session, seniorId)]);
        if (!active || current !== generation.current) return;
        setContacts(people); setCalls(records); setError("");
        setMore(records.length === 20 && !exhausted.current);
      } catch (error) {
        if (active && current === generation.current) { clear(); setError(errorText(error)); }
      } finally {
        running = false;
        if (active) setLoading(false);
      }
    }
    void refresh();
    const timer = window.setInterval(() => void refresh(), 5000);
    return () => { active = false; window.clearInterval(timer); };
  }, [session, seniorId, clear, reload]);

  useEffect(() => { if (editing) editorRef.current?.querySelector<HTMLInputElement>("input")?.focus(); }, [editing]);
  useEffect(() => { if (pendingDeactivate) confirmationRef.current?.querySelector<HTMLButtonElement>("button")?.focus(); }, [pendingDeactivate]);

  async function action(task: () => Promise<void>) {
    if (actionLock.current) return;
    actionLock.current = true; setBusy(true); setActionError("");
    try { await task(); }
    catch (error) { setActionError(errorText(error)); }
    finally { actionLock.current = false; setBusy(false); }
  }

  const rows = [...calls, ...older].filter((row, index, all) => all.findIndex(item => item.id === row.id) === index);
  const callTime = (record: ApiCallRecord) => new Date(record.ringing_at ?? record.created_at).toLocaleString("zh-TW", {
    timeZone: "Asia/Taipei", year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
  });

  return <section className="panel family-contact-hub" aria-labelledby="family-contact-hub-title">
    <header>
      <h2 id="family-contact-hub-title">聯絡管理</h2>
      <div className="family-contact-heading-actions">
        <button type="button" className="family-contact-add" disabled={loading || !!error} onClick={() => { setTab("contacts"); setEditing("new"); setPendingDeactivate(null); }}><Plus aria-hidden="true" />新增聯絡人</button>
        {onCall && <button type="button" className="family-contact-demo" aria-label="選擇通話對象" title="選擇通話對象" disabled={loading || !!error} onClick={() => onCall()}><Phone aria-hidden="true" /><span className="family-message-sr-only">選擇通話對象</span></button>}
      </div>
    </header>
    <p className="family-contact-demo-notice">目前為模擬通話，不會實際撥出電話。</p>
    <div ref={tabsRef} className="family-contact-tabs" role="tablist" aria-label="聯絡管理內容" onKeyDown={event => {
      if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
      event.preventDefault(); const next = event.key === "Home" ? "contacts" : event.key === "End" ? "calls" : tab === "contacts" ? "calls" : "contacts";
      setTab(next); tabsRef.current?.querySelector<HTMLButtonElement>(`[aria-controls="${next === "contacts" ? "family-contact-panel" : "family-call-panel"}"]`)?.focus();
    }}>
      <button id="family-contact-tab" type="button" role="tab" tabIndex={tab === "contacts" ? 0 : -1} aria-selected={tab === "contacts"} aria-controls="family-contact-panel" onClick={() => setTab("contacts")}>聯絡人</button>
      <button id="family-call-tab" type="button" role="tab" tabIndex={tab === "calls" ? 0 : -1} aria-selected={tab === "calls"} aria-controls="family-call-panel" onClick={() => setTab("calls")}>通話紀錄</button>
    </div>
    {loading && <div className="family-contact-notice" role="status">正在載入聯絡資料…</div>}
    {error && <div className="family-contact-notice is-error" role="alert"><span>{error}</span><button type="button" onClick={() => { setError(""); setLoading(true); setReload(value => value + 1); }}>重新載入</button></div>}
    {actionError && <div className="family-contact-notice is-error" role="alert">{actionError}</div>}
    <div id="family-contact-panel" role="tabpanel" aria-labelledby="family-contact-tab" hidden={tab !== "contacts"}>
      {editing && <div className="family-contact-edit-shell" ref={editorRef}><ContactEditor key={editing === "new" ? "new" : editing.id} session={session} seniorId={seniorId} contact={editing === "new" ? undefined : editing} onSaved={() => { setEditing(null); setReload(n => n + 1); }} onCancel={() => setEditing(null)} /></div>}
      {!loading && !error && !contacts.length && <div className="family-contact-notice">尚無聯絡人</div>}
      {!editing && <div className="family-contact-list" role="region" tabIndex={0} aria-label="聯絡人清單">
        {contacts.map(contact => <article className="family-contact-card" key={contact.id}>
          <header>
            <span aria-hidden="true">{contact.initials}</span>
            <div>
              <div className="family-contact-identity"><h3>{contact.name}</h3><p>{contact.relationship}</p>
                {(contact.is_favorite || contact.is_emergency_contact) && <span className="family-contact-badges">
                  {contact.is_favorite && <span className="family-contact-favorite" aria-label="常用聯絡人" title="常用聯絡人"><Star aria-hidden="true" /><span className="family-message-sr-only">常用</span></span>}
                  {contact.is_emergency_contact && <span className="is-emergency">緊急聯絡人（非 119）</span>}
                </span>}
              </div>
              <p className="family-contact-phone">{contact.phone}</p>
            </div>
          </header>
          <div className="family-contact-row-actions">
            {onCall && <button type="button" className="family-contact-call" aria-label={`與${contact.name}通話`} title={`與${contact.name}模擬通話`} onClick={() => onCall(`打給${contact.name}`)}><Phone aria-hidden="true" /></button>}
            <ContactMoreMenu contact={contact} busy={busy} onEdit={() => { setEditing(contact); setPendingDeactivate(null); }} onDeactivate={() => { setPendingDeactivate(contact); setEditing(null); }} onFavorite={() => void action(async () => {
              const version = accessVersion.current;
              const updated = await vocareApi.updateContact(session, contact.id, { is_favorite: !contact.is_favorite });
              if (version !== accessVersion.current) return;
              setContacts(items => items.map(item => item.id === contact.id ? updated : item)); setReload(n => n + 1);
            })} />
          </div>
          {pendingDeactivate?.id === contact.id && <div className="family-contact-confirm" ref={confirmationRef}>
            <p><strong>確認停用{contact.name}？</strong><br />這不會解除家屬帳號連結，也不會刪除留言或通話紀錄。</p>
            <div className="confirm-buttons"><button type="button" disabled={busy} onClick={() => setPendingDeactivate(null)}>取消</button><button type="button" disabled={busy} onClick={() => void action(async () => {
              await vocareApi.deleteContact(session, contact.id);
              setPendingDeactivate(null); setReload(n => n + 1);
            })}>{busy ? "正在停用…" : "確認停用"}</button></div>
          </div>}
        </article>)}
      </div>}
    </div>
    <div id="family-call-panel" role="tabpanel" aria-labelledby="family-call-tab" hidden={tab !== "calls"}>
      <div className="family-contact-toolbar"><h3>最近通話紀錄</h3><small>每次載入最多 20 筆</small></div>
      {!loading && !error && !rows.length && <div className="family-contact-notice">尚無通話紀錄</div>}
      <div className="family-call-records" role="region" tabIndex={0} aria-label="通話紀錄清單">
        {rows.map(record => <article className="family-call-record" key={record.id}>
          <span className="family-call-avatar" aria-hidden="true">{Array.from(record.name_snapshot)[0] ?? "聯"}</span>
          <div><header><strong>{record.name_snapshot}</strong><span className={`family-call-status${record.status === "failed" ? " is-failed" : ""}`}>{record.is_demo ? "模擬" : ""}{CALL_STATUS_LABELS[record.status]}</span></header>
            <p>{record.relationship_snapshot}・{record.is_demo ? "模擬電話" : "電話"}・{CALL_SOURCE_LABELS[record.source]}發起・{record.duration_seconds} 秒</p>
            <time dateTime={record.ringing_at ?? record.created_at}>{callTime(record)}（台北時間）</time>
          </div>
        </article>)}
      </div>
      {more && rows.length > 0 && <button type="button" className="family-contact-action" disabled={busy} onClick={() => void action(async () => {
        const current = generation.current;
        const access = accessVersion.current;
        const records = await vocareApi.callRecords(session, seniorId, rows.at(-1)!.id);
        if (current !== generation.current || access !== accessVersion.current) return;
        exhausted.current = records.length < 20;
        setOlder(items => [...items, ...records]);
        setMore(records.length === 20 && !exhausted.current);
      })}>載入較早紀錄</button>}
    </div>
  </section>;
}
