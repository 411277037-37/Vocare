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


function FamilyAvatar({ name, large = false }: { name: string; large?: boolean }) {
  const initial = Array.from(name.trim())[0] ?? "家";
  return <span className={`family-avatar ${large ? "family-avatar-large" : ""}`} aria-hidden="true">{initial}</span>;
}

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
  const connectedCount = rooms.length;
  return <section className="family-chat" aria-label="家人聊天室">
    <header className="family-chat-intro">
      <div className="family-chat-intro-copy">
        <p className="family-chat-kicker">STAY CLOSE · FAMILY</p>
        <h1>家人聯絡</h1>
        <p>家人的消息與關心，隨時都在這裡。選擇家人，就能接著聊天。</p>
      </div>
      <div className="family-chat-intro-actions">
        <span className="family-chat-connected">{loading ? "正在載入家人" : `已連結 ${connectedCount} 位家人`}</span>
        <button type="button" className="family-chat-invite" onClick={onInvite}>邀請家人</button>
      </div>
    </header>

    {loading ? <p role="status" className="family-chat-state">正在載入家人留言…</p>
      : failed ? <div role="alert" className="family-chat-state">暫時無法載入家人留言。<button type="button" onClick={() => void loadRooms()}>重新嘗試</button></div>
      : !rooms.length ? <div className="family-chat-state"><p>目前沒有已連結且開啟留言分享的家人。</p><button type="button" onClick={onInvite}>前往帳號與登入</button></div>
      : null}
    {messageRefreshFailed && !failed && <p role="status" className="family-chat-state">部分留言暫時無法更新，稍後會自動重試。</p>}

    {rooms.length > 0 && <section className="family-chat-quick" aria-label="快速選擇家人">
      <div className="family-chat-section-label"><h3>我的家人</h3><span>點選頭像開始對話</span></div>
      <div className="family-chat-quick-list">
        {rooms.map(item => <button key={item.id} type="button" className={selected === item.id ? "family-chat-quick-person selected" : "family-chat-quick-person"} onClick={() => choose(item.id)} aria-label={`查看與${item.name}的對話`} aria-pressed={selected === item.id}>
          <FamilyAvatar name={item.name} large />
          <strong>{item.name}</strong>
          <small>{item.relationship_label || "家人"}</small>
        </button>)}
      </div>
    </section>}

    <div className={`family-chat-grid ${room ? "family-chat-selected" : ""}`}>
      <section ref={list} className="family-chat-list" aria-label="家人列表">
        <div className="family-chat-panel-heading"><div><h3>最近對話</h3><p>選擇聯絡人查看完整留言</p></div><span>{connectedCount} 位</span></div>
        <div className="family-chat-contacts">
          {rooms.map(item => {
            const latest = item.messages.at(-1);
            return <article key={item.id} className={selected === item.id ? "family-chat-contact-active" : ""}>
              <button className="family-chat-person" aria-pressed={selected === item.id} onClick={() => choose(item.id)}>
                <FamilyAvatar name={item.name} />
                <span className="family-chat-contact-copy">
                  <span className="family-chat-contact-top"><strong>{item.name}</strong>{latest && <time dateTime={latest.created_at}>{timestamp(latest.created_at)}</time>}</span>
                  <span className="family-chat-relationship">{item.relationship_label || "家人"}</span>
                  <span className="family-chat-preview">{latest ? (latest.content.length > 60 ? `${latest.content.slice(0, 60)}…` : latest.content) : "尚無留言，說聲你好吧"}</span>
                </span>
              </button>
              <button type="button" className="family-chat-phone" disabled aria-label={`打電話給${item.relationship_label ?? ""}${item.name}，通話功能尚未連線`}><Phone aria-hidden="true" /></button>
            </article>;
          })}
        </div>
        {!!rooms.length && <p className="family-chat-call-note">通話功能尚未連線，目前可透過文字保持聯繫。</p>}
      </section>

      <section className="family-chat-thread" aria-label="聊天內容">
        {room ? <>
          <div className="family-chat-thread-header">
            <button type="button" className="family-chat-back" onClick={() => choose(null)}>返回家人列表</button>
            <div className="family-chat-thread-identity">
              <FamilyAvatar name={room.name} />
              <div><h2 ref={heading} tabIndex={-1}>{room.name}{room.relationship_label ? `（${room.relationship_label}）` : ""}</h2><p role="status" aria-live="polite">共 {room.messages.length} 則留言</p></div>
            </div>
          </div>
          <ol aria-label="歷史訊息" className="family-chat-messages">{room.messages.map(message => <li key={message.id} className={message.sender_role === "senior" ? "family-chat-own" : "family-chat-incoming"}><strong>{message.sender_role === "senior" ? "我" : room.name}</strong><p>{message.content}</p><time dateTime={message.created_at}>{timestamp(message.created_at)}</time></li>)}</ol>
          {!room.messages.length && <p className="family-chat-no-messages">尚無留言，可以傳送第一則訊息。</p>}
          <form className="family-chat-composer" onSubmit={event => { event.preventDefault(); void send(); }}>
            <label htmlFor="senior-family-message">留言內容</label>
            <div className="family-chat-compose-row">
              <textarea id="senior-family-message" maxLength={1000} rows={2} placeholder="寫下想對家人說的話…" value={draft} disabled={busy} onChange={event => setDraft(event.target.value)} />
              <button type="submit" disabled={busy || !draft.trim()}>傳送</button>
            </div>
            <p className="family-chat-composer-count">{draft.length} / 1000</p>
          </form>
          <p role="status" aria-live="polite" className="family-chat-send-notice">{notice}</p>
        </> : <div className="family-chat-placeholder">
          <span className="family-chat-placeholder-art" aria-hidden="true"><UserRound /></span>
          <strong>打開一段溫暖的對話</strong>
          <p>從左側最近對話，或上方的家人頭像選擇聯絡人。</p>
        </div>}
      </section>
    </div>
  </section>;
}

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
