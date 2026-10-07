"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { Phone, UserRound } from "lucide-react";
import { VoCareApiError, vocareApi, type ApiMessage, type ApiSession } from "./vocare-api";

type Room = { id: number; name: string; relationship_label?: string; messages: ApiMessage[] };
type MessageRefreshOptions = { waitForCurrent?: boolean; allowDuringSend?: boolean; allowDuringParticipantLoad?: boolean };
const timestamp = (value: string) => new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(new Date(value));
const sortedMessages = (messages: ApiMessage[], seniorId: number, familyMemberId: number) => messages
  .filter(message => message.senior_id === seniorId && message.family_member_id === familyMemberId)
  .sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id - b.id);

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
  const [messageRefreshFailed, setMessageRefreshFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const sequence = useRef(0);
  const alive = useRef(true);
  const lock = useRef(false);
  const participantLoadInFlight = useRef(false);
  const refreshInFlight = useRef(false);
  const currentRefresh = useRef<Promise<void> | null>(null);
  const roomsSnapshot = useRef<Room[]>([]);
  const selection = useRef<number | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const list = useRef<HTMLElement>(null);
  const currentSession = useRef(session);
  useEffect(() => { currentSession.current = session; }, [session]);
  const commitRooms = useCallback((next: Room[]) => { roomsSnapshot.current = next; setRooms(next); }, []);
  const clearSelection = useCallback(() => {
    selection.current = null; setSelected(null); setDraft(""); setNotice("");
  }, []);

  const refreshMessages = useCallback(async (targets?: Room[], options: MessageRefreshOptions = {}) => {
    if (refreshInFlight.current) {
      if (!options.waitForCurrent) return;
      await currentRefresh.current;
    }
    if (!alive.current || refreshInFlight.current || (lock.current && !options.allowDuringSend) || (participantLoadInFlight.current && !options.allowDuringParticipantLoad)) return;
    const requestedRooms = targets ?? roomsSnapshot.current;
    if (!requestedRooms.length) { setMessageRefreshFailed(false); return; }
    const generation = sequence.current;
    const client = currentSession.current;
    const run = (async () => {
      const results = await Promise.allSettled(requestedRooms.map(room => vocareApi.messages(client, seniorId, room.id)));
      if (!alive.current || generation !== sequence.current) return;
      const updates = new Map<number, ApiMessage[]>();
      const revoked = new Set<number>();
      let transientFailure = false;
      results.forEach((result, index) => {
        const room = requestedRooms[index];
        if (result.status === "fulfilled") updates.set(room.id, sortedMessages(result.value, seniorId, room.id));
        else if (result.reason instanceof VoCareApiError && (result.reason.status === 403 || result.reason.status === 404)) revoked.add(room.id);
        else transientFailure = true;
      });
      const next = roomsSnapshot.current
        .filter(room => !revoked.has(room.id))
        .map(room => updates.has(room.id) ? { ...room, messages: updates.get(room.id)! } : room);
      commitRooms(next);
      if (selection.current !== null && !next.some(room => room.id === selection.current)) clearSelection();
      setMessageRefreshFailed(transientFailure);
    })();
    refreshInFlight.current = true;
    currentRefresh.current = run;
    try { await run; }
    finally {
      if (currentRefresh.current === run) {
        refreshInFlight.current = false;
        currentRefresh.current = null;
      }
    }
  }, [clearSelection, commitRooms, seniorId]);

  const loadRooms = useCallback(async () => {
    if (participantLoadInFlight.current || refreshInFlight.current || lock.current) return;
    participantLoadInFlight.current = true;
    const generation = ++sequence.current;
    if (!roomsSnapshot.current.length) setLoading(true);
    try {
      const client = currentSession.current;
      const members = await vocareApi.familyMembers(client, seniorId);
      const permissions = await Promise.all(members.map(member => vocareApi.familyLink(client, seniorId, member.id)));
      if (!alive.current || generation !== sequence.current) return;
      const previous = new Map(roomsSnapshot.current.map(room => [room.id, room.messages]));
      const available = members.flatMap((member, index) => permissions[index].can_use_messages
        ? [{ ...member, messages: previous.get(member.id) ?? [] }]
        : []);
      commitRooms(available); setFailed(false); setMessageRefreshFailed(false); setLoading(false);
      if (selection.current !== null && !available.some(room => room.id === selection.current)) clearSelection();
      await refreshMessages(available, { allowDuringParticipantLoad: true });
    } catch {
      if (!alive.current || generation !== sequence.current) return;
      commitRooms([]); clearSelection(); setMessageRefreshFailed(false); setFailed(true);
    } finally {
      participantLoadInFlight.current = false;
      if (alive.current && generation === sequence.current) setLoading(false);
    }
  }, [clearSelection, commitRooms, refreshMessages, seniorId]);

  useEffect(() => {
    alive.current = true;
    void loadRooms();
    const timer = window.setInterval(() => { void refreshMessages(); }, 5000);
    const focus = () => { void loadRooms(); };
    window.addEventListener("focus", focus);
    const sequenceRef = sequence;
    return () => {
      alive.current = false; ++sequenceRef.current;
      window.clearInterval(timer); window.removeEventListener("focus", focus);
    };
  }, [loadRooms, refreshMessages]);
  useEffect(() => { if (selected !== null) heading.current?.focus(); }, [selected]);
  function choose(id: number | null) {
    selection.current = id; setSelected(id); setDraft(""); setNotice("");
    if (id === null) window.requestAnimationFrame(() => list.current?.querySelector<HTMLButtonElement>(".family-chat-person")?.focus());
  }
  async function send() {
    const content = draft.trim();
    const id = selection.current;
    if (!content || content.length > 1000 || id === null || lock.current) return;
    lock.current = true; setBusy(true); setNotice("傳送中");
    const generation = sequence.current;
    try {
      const client = currentSession.current;
      const permission = await vocareApi.familyLink(client, seniorId, id);
      if (!permission.can_use_messages) {
        if (alive.current && generation === sequence.current) {
          const next = roomsSnapshot.current.filter(room => room.id !== id);
          commitRooms(next); clearSelection();
        }
        return;
      }
      await vocareApi.createMessage(client, { senior_id: seniorId, family_member_id: id, sender_role: "senior", content });
      if (!alive.current || generation !== sequence.current) return;
      if (selection.current === id) { setDraft(""); setNotice("已傳送"); }
      const target = roomsSnapshot.current.find(room => room.id === id);
      if (target) await refreshMessages([target], { waitForCurrent: true, allowDuringSend: true });
    } catch {
      if (alive.current && generation === sequence.current && selection.current === id) setNotice("無法確認是否送出，請先查看訊息，再重新嘗試。");
    } finally { lock.current = false; if (alive.current && generation === sequence.current) setBusy(false); }
  }
  const room = rooms.find(item => item.id === selected);
  return <section className="family-chat" aria-label="家人聊天室">
    <h1>家人聯絡</h1><p>可到「設定與隱私」管理與家人分享的資料。</p>
    {loading ? <p role="status">正在載入家人留言…</p> : failed ? <div role="alert">暫時無法載入家人留言。<button onClick={() => void loadRooms()}>重新嘗試</button></div> : !rooms.length ? <div><p>目前沒有已連結且開啟留言分享的家人。</p><button onClick={onInvite}>前往帳號與登入</button></div> : null}
    {messageRefreshFailed && !failed && <p role="status">部分留言暫時無法更新，稍後會自動重試。</p>}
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
