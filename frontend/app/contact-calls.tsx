"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AccessibleDialog } from "./accessible-dialog";
import { Phone, PhoneOff, X } from "lucide-react";
import { vocareApi, VoCareApiError, type ApiContact, type ApiCallRecord, type ApiSession, type CallSource, type CallStatus, type ContactInput } from "./vocare-api";
import { CALL_SOURCE_LABELS, CALL_STATUS_LABELS, matchContacts } from "./contact-matching";

const demoNotice = "Demo 通話，不會實際撥號";
const errorText = (error: unknown) => error instanceof VoCareApiError && error.status === 403 ? "未授權查看或操作聯絡資料" : error instanceof Error ? error.message : "API 失敗，請稍後重試";

export function ContactEditor({ session, seniorId, contact, onSaved, onCancel }: { session: ApiSession; seniorId: number; contact?: ApiContact; onSaved: () => void; onCancel: () => void }) {
  const [draft, setDraft] = useState<ContactInput>(contact ?? { name: "", relationship: "", phone: "", is_favorite: false, display_order: 0, is_emergency_contact: false });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const lock = useRef(false);
  async function save() {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError("");
    const payload: ContactInput = { name: draft.name, relationship: draft.relationship, phone: draft.phone, is_favorite: draft.is_favorite, display_order: draft.display_order, is_emergency_contact: draft.is_emergency_contact };
    try {
      if (contact) await vocareApi.updateContact(session, contact.id, payload);
      else await vocareApi.createContact(session, seniorId, payload);
      onSaved();
    } catch (error) { setError(errorText(error)); }
    finally { lock.current = false; setBusy(false); }
  }
  return <form className="contact-editor" onSubmit={event => { event.preventDefault(); void save(); }}>
    <h3>{contact ? "編輯聯絡人" : "新增聯絡人"}</h3>
    <label>姓名<input required maxLength={80} value={draft.name} onChange={e => setDraft({ ...draft, name: e.target.value })} /></label>
    <label>關係<input required maxLength={30} value={draft.relationship} onChange={e => setDraft({ ...draft, relationship: e.target.value })} /></label>
    <label>電話號碼<input required type="tel" maxLength={30} value={draft.phone} onChange={e => setDraft({ ...draft, phone: e.target.value })} /></label>
    <label>顯示順序<input required type="number" min={0} max={10000} step={1} value={draft.display_order} onChange={e => setDraft({ ...draft, display_order: Number(e.target.value) })} /></label>
    <label><input type="checkbox" checked={draft.is_favorite} onChange={e => setDraft({ ...draft, is_favorite: e.target.checked })} />常用聯絡人</label>
    <label><input type="checkbox" checked={draft.is_emergency_contact} onChange={e => setDraft({ ...draft, is_emergency_contact: e.target.checked })} />緊急聯絡人（一般聯絡人，非 119）</label>
    {error && <p role="alert">{error}</p>}
    <button className="primary-wide" disabled={busy}>儲存聯絡人</button><button type="button" className="secondary-wide" disabled={busy} onClick={onCancel}>取消</button>
  </form>;
}

type CallDialogProps = { session: ApiSession | null; seniorId: number; request: { query?: string; source: CallSource; emergency?: boolean }; onClose: () => void; allowed?: boolean };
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
  const [editing, setEditing] = useState(false);
  const [reload, setReload] = useState(0);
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
  return <div className="overlay call-overlay"><AccessibleDialog onDismiss={(!call || finished) && !busy ? onClose : undefined} className="dialog call-dialog contact-call-dialog" role="dialog" aria-modal="true" aria-labelledby="call-heading">
    {(!call || finished) && <button className="dialog-close" disabled={busy} onClick={onClose} aria-label="關閉通話視窗"><X /></button>}
    <p className="eyebrow">{demoNotice}</p>
    <p>響鈴、接通、計時與掛斷均為展示流程。</p>
    {call ? <>
      <h2 id="call-heading">{call.relationship_snapshot}{call.name_snapshot}</h2>
      <p role="status">{CALL_STATUS_LABELS[call.status]}</p>
      <strong className="demo-duration">{finished ? call.duration_seconds : call.status === "connected" ? elapsed : 0} 秒</strong>
      {call.status === "initiated" && <button className="primary-wide" disabled={busy} onClick={() => transition("ringing")}>重試 Demo 響鈴</button>}
      {call.status === "ringing" && <button className="primary-wide" disabled={busy} onClick={() => transition("connected")}>模擬接通 Demo</button>}
      {!finished && <button className="secondary-wide" disabled={busy} onClick={() => transition(call.status === "connected" ? "ended" : "cancelled")}><PhoneOff />{call.status === "connected" ? "掛斷 Demo 通話" : "取消 Demo 通話"}</button>}
      {finished && <><p role="status">結果已儲存；Demo 不代表對方真的接聽。</p><button className="primary-wide" onClick={onClose}>完成</button></>}
    </> : selected ? <>
      <h2 id="call-heading">{extraConfirmation ? "再次確認：119 緊急 Demo" : `要打給${selected === "119" ? "119" : selected.relationship + selected.name}嗎？`}</h2>
      {selected === "119" && <div className="danger-question" role="alert"><strong>Demo 不會真正聯絡 119。</strong><p>真實緊急情況請使用實際電話撥打 119，或請身邊的人協助。</p></div>}
      <button className="call-confirm-button" disabled={busy || loading} onClick={confirm}><Phone />{extraConfirmation ? "確認進入 119 Demo（不會撥號）" : "確認撥打"}</button>
      <button className="secondary-wide" disabled={busy} onClick={onClose}>取消</button>
    </> : <>
      <h2 id="call-heading">你想打給誰？</h2>
      {loading ? <p role="status">正在載入聯絡人…</p> : <>
        {request.query && contacts.length > 1 && <p>找到多位符合的聯絡人，請選擇。</p>}
        {!contacts.length && !error && <p>尚無聯絡人，請新增或請已授權家屬協助。</p>}
        <div className="contact-list">{contacts.map(contact => <button key={contact.id} onClick={() => { setSelected(contact); setError(""); }} aria-label={`打給${contact.relationship}${contact.name}`}><span>{contact.initials}</span><div><strong>{contact.name}</strong><small>{contact.relationship}{contact.is_favorite ? "・常用" : ""}</small></div></button>)}</div>
        <button className="secondary-wide" onClick={() => { setSelected("119"); setExtraConfirmation(false); }}>119 系統緊急選項（Demo）</button>
        {session && !request.query && <button className="secondary-wide" onClick={() => setEditing(!editing)}>新增聯絡人</button>}
      </>}
      {editing && session && <ContactEditor session={session} seniorId={seniorId} onSaved={() => { setEditing(false); setReload(n => n + 1); }} onCancel={() => setEditing(false)} />}
    </>}
    {error && <p role="alert">{error}</p>}
    {error && !selected && !call && <button className="secondary-wide" onClick={() => setReload(n => n + 1)}>重新載入</button>}
  </AccessibleDialog></div>;
}

export function FamilyContactHistory({ session, seniorId, allowed }: { session: ApiSession | null; seniorId: number; allowed: boolean }) {
  if (!allowed || !session) return <section className="panel"><p>未授權查看聯絡人及通話紀錄。</p></section>;
  return <AuthorizedFamilyContacts key={`${session.profileId}:${seniorId}`} session={session} seniorId={seniorId} />;
}

function AuthorizedFamilyContacts({ session, seniorId }: { session: ApiSession; seniorId: number }) {
  const [contacts, setContacts] = useState<ApiContact[]>([]);
  const [calls, setCalls] = useState<ApiCallRecord[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState<ApiContact | "new" | null>(null);
  const [older, setOlder] = useState<ApiCallRecord[]>([]);
  const [more, setMore] = useState(false);
  const generation = useRef(0);
  const accessVersion = useRef(0);
  const exhausted = useRef(false);
  const actionLock = useRef(false);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const clear = useCallback(() => { accessVersion.current++; exhausted.current = false; setContacts([]); setCalls([]); setOlder([]); setEditing(null); setMore(false); }, []);
  useEffect(() => {
    const current = ++generation.current;
    let active = true, running = false;
    async function refresh() {
      if (running || !session) return;
      running = true;
      try {
        const permissions = await vocareApi.familyLink(session, seniorId, session.profileId);
        if (!active || current !== generation.current) return;
        if (!permissions.can_use_messages) { clear(); setError("未授權查看聯絡人及通話紀錄"); return; }
        const [people, records] = await Promise.all([vocareApi.contacts(session, seniorId), vocareApi.callRecords(session, seniorId)]);
        if (!active || current !== generation.current) return;
        setContacts(people); setCalls(records); setError(""); setMore(records.length === 20 && !exhausted.current);
      } catch (error) { if (active && current === generation.current) { clear(); setError(errorText(error)); } }
      finally { running = false; if (active) setLoading(false); }
    }
    void refresh(); const timer = window.setInterval(() => void refresh(), 5000);
    return () => { active = false; window.clearInterval(timer); };
  }, [session, seniorId, clear, reload]);
  async function action(task: () => Promise<void>) {
    if (actionLock.current) return;
    actionLock.current = true; setBusy(true);
    try { await task(); }
    catch (error) { clear(); setError(errorText(error)); }
    finally { actionLock.current = false; setBusy(false); }
  }
  const rows = [...calls, ...older].filter((row, index, all) => all.findIndex(item => item.id === row.id) === index);
  return <section className="panel contact-history"><h2>聯絡人與最近通話</h2><p>{demoNotice}；紀錄不代表家屬真的接聽。</p>
    {loading && <p role="status">正在載入聯絡資料…</p>}{error && <p role="alert">{error}</p>}
    <button className="secondary-wide" onClick={() => setEditing("new")}>新增聯絡人</button>
    {editing && <ContactEditor key={editing === "new" ? "new" : editing.id} session={session} seniorId={seniorId} contact={editing === "new" ? undefined : editing} onSaved={() => { setEditing(null); setReload(n => n + 1); }} onCancel={() => setEditing(null)} />}
    {!loading && !error && !contacts.length && <p>尚無聯絡人</p>}
    {contacts.map(contact => <article className="contact-history-row" key={contact.id}><strong>{contact.name}・{contact.relationship}</strong><span>{contact.phone}{contact.is_favorite ? "・常用" : ""}</span><button onClick={() => setEditing(contact)}>編輯 {contact.name}</button><button disabled={busy} onClick={() => void action(async () => { await vocareApi.deleteContact(session, contact.id); setReload(n => n + 1); })}>停用 {contact.name}</button></article>)}
    <h3>最近通話紀錄</h3>
    {!loading && !error && !rows.length && <p>尚無通話紀錄</p>}
    {rows.map(record => <article className="contact-history-row" key={record.id}><strong>{record.relationship_snapshot}{record.name_snapshot}</strong><span>{CALL_SOURCE_LABELS[record.source]}・{CALL_STATUS_LABELS[record.status]}・{record.is_demo ? "Demo" : ""}</span><time>{new Date(record.ringing_at ?? record.created_at).toLocaleString("zh-TW", { timeZone: "Asia/Taipei", hour12: false })}（台北時間）</time><span>通話 {record.duration_seconds} 秒</span></article>)}
    {more && rows.length > 0 && <button className="secondary-wide" disabled={busy} onClick={() => void action(async () => {
      const current = generation.current;
      const access = accessVersion.current;
      const records = await vocareApi.callRecords(session, seniorId, rows.at(-1)!.id);
      if (current !== generation.current || access !== accessVersion.current) return;
      exhausted.current = records.length < 20;
      setOlder(items => [...items, ...records]); setMore(records.length === 20 && !exhausted.current);
    })}>載入較早紀錄</button>}
  </section>;
}
