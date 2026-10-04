"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Phone, UserRound } from "lucide-react";
import { vocareApi, type ApiMessage, type ApiSession } from "./vocare-api";

type Room = { id: number; name: string; relationship_label?: string; messages: ApiMessage[] };
const timestamp = (value: string) => new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(new Date(value));

export function FamilyMessaging({ session, seniorId, onInvite }: { session: ApiSession; seniorId: number; onInvite: () => void }) {
  return <Messaging key={`${session.role}:${session.profileId}:${seniorId}`} session={session} seniorId={seniorId} onInvite={onInvite} />;
}
function Messaging({ session, seniorId, onInvite }: { session: ApiSession; seniorId: number; onInvite: () => void }) {
  const [rooms, setRooms] = useState<Room[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const [draft, setDraft] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const sequence = useRef(0);
  const alive = useRef(true);
  const lock = useRef(false);
  const selection = useRef<number | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const list = useRef<HTMLElement>(null);
  const currentSession = useRef(session);
  useEffect(() => { currentSession.current = session; }, [session]);
  const refresh = useCallback(async () => {
    const generation = ++sequence.current;
    try {
      const client = currentSession.current;
      const members = await vocareApi.familyMembers(client, seniorId);
      const result = await Promise.all(members.map(async member => {
        const permission = await vocareApi.familyLink(client, seniorId, member.id);
        if (!permission.can_use_messages) return null;
        const messages = await vocareApi.messages(client, seniorId, member.id);
        return { ...member, messages: messages.filter(m => m.senior_id === seniorId && m.family_member_id === member.id).sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id - b.id) };
      }));
      if (!alive.current || generation !== sequence.current) return;
      const available = result.filter((room): room is Room => room !== null);
      setRooms(available); setFailed(false);
      if (selection.current !== null && !available.some(room => room.id === selection.current)) {
        selection.current = null; setSelected(null); setDraft(""); setNotice("");
      }
    } catch {
      if (!alive.current || generation !== sequence.current) return;
      setRooms([]); selection.current = null; setSelected(null); setDraft(""); setNotice(""); setFailed(true);
    } finally { if (alive.current && generation === sequence.current) setLoading(false); }
  }, [seniorId]);
  useEffect(() => {
    alive.current = true;
    void refresh();
    const timer = window.setInterval(() => { if (!lock.current) void refresh(); }, 5000);
    const focus = () => { if (!lock.current) void refresh(); };
    window.addEventListener("focus", focus);
    return () => { alive.current = false; window.clearInterval(timer); window.removeEventListener("focus", focus); };
  }, [refresh]);
  useEffect(() => { if (selected !== null) heading.current?.focus(); }, [selected]);
  function choose(id: number | null) {
    selection.current = id; setSelected(id); setDraft(""); setNotice("");
    if (id === null) window.requestAnimationFrame(() => list.current?.querySelector<HTMLButtonElement>(".family-chat-person")?.focus());
  }
  async function send() {
    const content = draft.trim();
    const id = selection.current;
    if (!content || content.length > 1000 || id === null || lock.current) return;
    lock.current = true; setBusy(true); setNotice("傳送中"); ++sequence.current;
    try {
      const client = currentSession.current;
      const permission = await vocareApi.familyLink(client, seniorId, id);
      if (!permission.can_use_messages) { await refresh(); return; }
      await vocareApi.createMessage(client, { senior_id: seniorId, family_member_id: id, sender_role: "senior", content });
      if (!alive.current) return;
      if (selection.current === id) { setDraft(""); setNotice("已傳送"); }
      await refresh();
    } catch {
      if (alive.current && selection.current === id) setNotice("無法確認是否送出，請先查看訊息，再重新嘗試。");
    } finally { lock.current = false; if (alive.current) setBusy(false); }
  }
  const room = rooms.find(item => item.id === selected);
  return <section className="family-chat" aria-label="家人聊天室">
    <h1>家人聯絡</h1><p>可到「設定與隱私」管理與家人分享的資料。</p>
    {loading ? <p role="status">正在載入家人留言…</p> : failed ? <div role="alert">暫時無法載入家人留言。<button onClick={() => void refresh()}>重新嘗試</button></div> : !rooms.length ? <div><p>目前沒有已連結且開啟留言分享的家人。</p><button onClick={onInvite}>前往帳號與登入</button></div> : null}
    <div className={`family-chat-grid ${room ? "family-chat-selected" : ""}`}>
      <section ref={list} className="family-chat-list" aria-label="家人列表">
        {rooms.map(item => { const latest = item.messages.at(-1); return <article key={item.id}>
          <button className="family-chat-person" aria-pressed={selected === item.id} onClick={() => choose(item.id)}>
            <UserRound aria-hidden="true" /><span><strong>{item.name}</strong>{item.relationship_label && <span>{item.relationship_label}</span>}<span>{latest ? (latest.content.length > 60 ? `${latest.content.slice(0, 60)}…` : latest.content) : "尚無留言"}</span>{latest && <time dateTime={latest.created_at}>{timestamp(latest.created_at)}</time>}</span>
          </button>
          <button disabled aria-label={`打電話給${item.relationship_label ?? ""}${item.name}，通話功能尚未連線`}><Phone aria-hidden="true" /></button>
        </article>; })}
        {!!rooms.length && <p>通話功能尚未連線</p>}
      </section>
      <section className="family-chat-thread" aria-label="聊天內容">
        {room ? <><button className="family-chat-back" onClick={() => choose(null)}>返回家人列表</button><h2 ref={heading} tabIndex={-1}><UserRound aria-hidden="true" /><span>{room.name}{room.relationship_label ? `（${room.relationship_label}）` : ""}</span></h2>
          <p role="status" aria-live="polite">共 {room.messages.length} 則留言</p><ol aria-label="歷史訊息">{room.messages.map(message => <li key={message.id} className={message.sender_role === "senior" ? "family-chat-own" : "family-chat-incoming"}><strong>{message.sender_role === "senior" ? "我" : room.name}</strong><p>{message.content}</p><time dateTime={message.created_at}>{timestamp(message.created_at)}</time></li>)}</ol>
          {!room.messages.length && <p>尚無留言，可以傳送第一則訊息。</p>}
          <form onSubmit={event => { event.preventDefault(); void send(); }}><label htmlFor="senior-family-message">留言內容</label><textarea id="senior-family-message" maxLength={1000} value={draft} disabled={busy} onChange={event => setDraft(event.target.value)} /><button disabled={busy || !draft.trim()}>傳送</button></form>
          <p role="status" aria-live="polite">{notice}</p>
        </> : <p>請選擇一位家人查看留言。</p>}
      </section>
    </div>
  </section>;
}
