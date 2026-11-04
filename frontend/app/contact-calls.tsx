"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AccessibleDialog } from "./accessible-dialog";
import { History, Phone, PhoneOff, Plus, Users, X } from "lucide-react";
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

export function FamilyContactHistory({ session, seniorId, allowed, onCall }: { session: ApiSession | null; seniorId: number; allowed: boolean; onCall?: (query?: string) => void }) {
  if (!allowed || !session) return <section className="panel family-contact-hub"><div className="family-contact-notice"><p>未授權查看聯絡人及通話紀錄。</p></div></section>;
  return <AuthorizedFamilyContacts key={`${session.profileId}:${seniorId}`} session={session} seniorId={seniorId} onCall={onCall} />;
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
      <div><p className="eyebrow">CONTACT &amp; DEMO CALL</p><h2 id="family-contact-hub-title">聯絡管理</h2><p>{demoNotice}，紀錄不代表對方真的接聽。</p></div>
      {onCall && <button type="button" className="family-contact-demo" onClick={() => onCall()}><Phone aria-hidden="true" />選擇通話對象</button>}
    </header>
    <div className="family-contact-tabs" role="tablist" aria-label="聯絡管理內容">
      <button type="button" role="tab" aria-selected={tab === "contacts"} aria-controls="family-contact-panel" onClick={() => setTab("contacts")}><Users aria-hidden="true" />聯絡人</button>
      <button type="button" role="tab" aria-selected={tab === "calls"} aria-controls="family-call-panel" onClick={() => setTab("calls")}><History aria-hidden="true" />通話紀錄</button>
    </div>
    {loading && <div className="family-contact-notice" role="status">正在載入聯絡資料…</div>}
    {error && <div className="family-contact-notice is-error" role="alert"><span>{error}</span><button type="button" onClick={() => { setError(""); setLoading(true); setReload(value => value + 1); }}>重新載入</button></div>}
    {actionError && <div className="family-contact-notice is-error" role="alert">{actionError}</div>}
    <div id="family-contact-panel" role="tabpanel" hidden={tab !== "contacts"}>
      <div className="family-contact-toolbar"><h3>聯絡人</h3><button type="button" onClick={() => { setEditing("new"); setPendingDeactivate(null); }}><Plus aria-hidden="true" />新增</button></div>
      {editing && <ContactEditor key={editing === "new" ? "new" : editing.id} session={session} seniorId={seniorId} contact={editing === "new" ? undefined : editing} onSaved={() => { setEditing(null); setReload(n => n + 1); }} onCancel={() => setEditing(null)} />}
      {!loading && !error && !contacts.length && <div className="family-contact-notice">尚無聯絡人</div>}
      <div className="family-contact-list" role="region" tabIndex={0} aria-label="聯絡人清單">
        {contacts.map(contact => <article className="family-contact-card" key={contact.id}>
          <header><span>{contact.initials}</span><div><h4>{contact.name}</h4><p className="family-contact-relationship">{contact.relationship}</p><p className="family-contact-phone">{contact.phone}</p></div></header>
          <div className="family-contact-badges">
            {contact.is_favorite && <span>常用</span>}
            {contact.is_emergency_contact && <span className="is-emergency">緊急聯絡人（非 119）</span>}
            <span>使用中</span>
          </div>
          <footer>
            {onCall && <button type="button" aria-label={`與${contact.name}進行 Demo 通話`} onClick={() => onCall(`打給${contact.name}`)}><Phone aria-hidden="true" />Demo 通話</button>}
            <button type="button" onClick={() => { setEditing(contact); setPendingDeactivate(null); }}>編輯</button>
            <button type="button" className="is-danger" disabled={busy} onClick={() => { setPendingDeactivate(contact); setEditing(null); }}>停用</button>
          </footer>
          {pendingDeactivate?.id === contact.id && <div className="family-contact-confirm">
            <p><strong>確認停用{contact.name}？</strong><br />這不會解除家屬帳號連結，也不會刪除留言或通話紀錄。</p>
            <div className="confirm-buttons"><button type="button" disabled={busy} onClick={() => setPendingDeactivate(null)}>取消</button><button type="button" disabled={busy} onClick={() => void action(async () => {
              await vocareApi.deleteContact(session, contact.id);
              setPendingDeactivate(null); setReload(n => n + 1);
            })}>{busy ? "正在停用…" : "確認停用"}</button></div>
          </div>}
        </article>)}
      </div>
    </div>
    <div id="family-call-panel" role="tabpanel" hidden={tab !== "calls"}>
      <div className="family-contact-toolbar"><h3>最近通話紀錄</h3><small>每次載入最多 20 筆</small></div>
      {!loading && !error && !rows.length && <div className="family-contact-notice">尚無通話紀錄</div>}
      <div className="family-call-records" role="region" tabIndex={0} aria-label="Demo 通話紀錄清單">
        {rows.map(record => <article className="family-call-record" key={record.id}>
          <header><strong>{record.relationship_snapshot}{record.name_snapshot}</strong><time dateTime={record.ringing_at ?? record.created_at}>{callTime(record)}（台北時間）</time></header>
          <p>{record.is_demo && <span className="family-call-demo-tag">Demo</span>}{CALL_SOURCE_LABELS[record.source]}・{CALL_STATUS_LABELS[record.status]}・{record.duration_seconds} 秒</p>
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
