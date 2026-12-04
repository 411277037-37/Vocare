"use client";

import { PersonaAgentControls } from "./persona-agent-controls";
import { MessageDataConsentSettings, useMessageDataConsent } from "./message-data-consent";
import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronLeft, MessageCircle, MessageCircleMore, Phone, Plus, Send, Video } from "lucide-react";
import { VoCareApiError, vocareApi, type ApiMessage, type ApiSession } from "./vocare-api";
import { ProfileAvatar } from "./profile-avatar";
import { messageSourceLabel } from "./message-source-label";
import { playUiSound } from "./ui-sounds";
import { DemoVideoCall } from "./demo-video-call";
import { FamilySnapshots } from "./family-snapshots";

type Room = { id: number; name: string; relationship_label?: string; messages: ApiMessage[]; hasAvatar: boolean };
type MessageRefreshOptions = { waitForCurrent?: boolean; allowDuringSend?: boolean; allowDuringParticipantLoad?: boolean };
type ContactMode = "message" | "voice" | "video";

const timestamp = (value: string) => new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(new Date(value));
const threadTimestamp = new Intl.DateTimeFormat("zh-TW", {
  timeZone: "Asia/Taipei", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const sortedMessages = (messages: ApiMessage[], seniorId: number, familyMemberId: number) => messages
  .filter(message => message.senior_id === seniorId && message.family_member_id === familyMemberId)
  .sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id - b.id);

type FamilyMessagingProps = {
  session: ApiSession;
  seniorId: number;
  onInvite: () => void;
  onManageContacts: () => void;
  onCall: () => void;
  /** 相機感測 in settings; the Demo 視訊 opens the camera only when it is on. */
  cameraEnabled?: boolean;
};

export function FamilyMessaging(props: FamilyMessagingProps) {
  const { session, seniorId } = props;
  return <Messaging key={`${session.role}:${session.profileId}:${seniorId}`} {...props} />;
}

function Messaging({ session, seniorId, onInvite, onManageContacts, onCall, cameraEnabled = true }: FamilyMessagingProps) {
  const [rooms, setRooms] = useState<Room[]>([]);
  const [selected, setSelected] = useState<number | null>(null);
  const dataConsent = useMessageDataConsent(session, seniorId, selected);
  const [draft, setDraft] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [messageRefreshFailed, setMessageRefreshFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [contactMode, setContactMode] = useState<ContactMode>("message");
  const [actionTarget, setActionTarget] = useState<number | null>(null);
  const [videoCallId, setVideoCallId] = useState<number | null>(null);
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
    selection.current = null; setSelected(null); setActionTarget(null); setDraft(""); setNotice("");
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
      const [permissions, avatarRows] = await Promise.all([
        Promise.all(members.map(member => vocareApi.familyLink(client, seniorId, member.id))),
        vocareApi.familyAvatars(client, seniorId).catch(() => []),
      ]);
      if (!alive.current || generation !== sequence.current) return;
      const previous = new Map(roomsSnapshot.current.map(room => [room.id, room.messages]));
      const avatars = new Map(avatarRows.map(row => [row.family_member_id, row.has_avatar]));
      const available = members.flatMap((member, index) => permissions[index].can_use_messages
        ? [{ ...member, messages: previous.get(member.id) ?? [], hasAvatar: avatars.get(member.id) === true }]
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
    selection.current = id; setSelected(id); setActionTarget(null); setDraft(""); setNotice("");
    if (id === null) window.requestAnimationFrame(() => list.current?.querySelector<HTMLButtonElement>(".family-chat-person")?.focus());
  }
  function setMode(mode: ContactMode) {
    setContactMode(mode);
    setActionTarget(null);
    if (mode !== "message") choose(null);
  }
  function selectFamily(id: number) {
    if (contactMode === "message") choose(id);
    else setActionTarget(id);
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
      await vocareApi.createMessage(client, { senior_id: seniorId, family_member_id: id, sender_role: "senior", content, ...dataConsent.snapshot() });
      if (!alive.current || generation !== sequence.current) return;
      if (selection.current === id) { dataConsent.reset(); setDraft(""); setNotice("已傳送"); }
      void playUiSound("success");
      const target = roomsSnapshot.current.find(room => room.id === id);
      if (target) await refreshMessages([target], { waitForCurrent: true, allowDuringSend: true });
    } catch {
      if (alive.current && generation === sequence.current && selection.current === id) {
        setNotice("無法確認是否送出，請先查看訊息，再重新嘗試。");
        void playUiSound("error");
      }
    } finally { lock.current = false; if (alive.current && generation === sequence.current) setBusy(false); }
  }

  const room = rooms.find(item => item.id === selected);
  const actionRoom = rooms.find(item => item.id === actionTarget);
  const videoCallRoom = rooms.find(item => item.id === videoCallId);
  const connectedCount = rooms.length;
  const today = new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", month: "long", day: "numeric", weekday: "short" }).format(new Date());

  return <section className={`family-chat senior-standard-page ${room ? "family-chat-selected" : ""}`} aria-label="家人聊天室">
    <header className="family-chat-intro senior-page-heading">
      <div className="family-chat-intro-copy senior-page-heading-copy">
        <p className="family-chat-date">{today}</p>
        <h1 id="family-contact-title" className="senior-page-title senior-page-title-standard">家人聯絡</h1>
        <p>與家人保持聯繫，分享生活點滴。</p>
      </div>
      <div className="family-chat-intro-actions">
        <span className="family-chat-connected">{loading ? "正在載入家人" : `已連結 ${connectedCount} 位家人`}</span>
        <button type="button" className="family-chat-invite" onClick={onInvite}>邀請家人</button>
      </div>
    </header>

    <div className="family-contact-layout">
      <div className="family-contact-column family-contact-left">
      <section className="family-family-card" aria-labelledby="family-list-title">
        {loading ? <p role="status" className="family-chat-state">正在載入家人留言…</p>
          : failed ? <div role="alert" className="family-chat-state">暫時無法載入家人留言。<button type="button" onClick={() => void loadRooms()}>重新嘗試</button></div>
          : !rooms.length ? <div className="family-chat-state"><p>目前沒有已連結且開啟留言分享的家人。</p><button type="button" onClick={onInvite}>邀請家人</button></div>
          : null}
        {messageRefreshFailed && !failed && <p role="status" className="family-chat-state">部分留言暫時無法更新，稍後會自動重試。</p>}

        <div className="family-chat-section-label"><h2 id="family-list-title">我的家人</h2><span>選擇家人後使用下方聯絡方式</span></div>
        <section className="family-chat-quick-list" aria-label="快速選擇家人">
          {rooms.map(item => <button key={item.id} type="button" className={(selected === item.id || actionTarget === item.id) ? "family-chat-quick-person selected" : "family-chat-quick-person"} onClick={() => selectFamily(item.id)} aria-label={contactMode === "message" ? `查看與${item.name}的對話` : `選擇${item.name}`} aria-pressed={selected === item.id || actionTarget === item.id}>
            <ProfileAvatar session={session} name={item.name} source={{ kind: "family", seniorId, familyMemberId: item.id }} hasAvatar={item.hasAvatar} className="family-avatar family-avatar-large" />
            <strong>{item.name}</strong>
            <small>{item.relationship_label || "家人"}</small>
          </button>)}
          <button type="button" className="family-chat-add-contact" onClick={() => onManageContacts()} aria-label="新增一般電話聯絡人">
            <span aria-hidden="true"><Plus /></span><strong>新增聯絡人</strong><small>一般電話聯絡人</small>
          </button>
        </section>

        <div className="family-contact-tabs" role="group" aria-label="聯絡方式">
          <button type="button" className={contactMode === "message" ? "active" : ""} aria-pressed={contactMode === "message"} onClick={() => setMode("message")}><MessageCircle />傳送訊息</button>
          <button type="button" className={contactMode === "voice" ? "active" : ""} aria-pressed={contactMode === "voice"} onClick={() => setMode("voice")}><Phone />語音通話</button>
          <button type="button" className={contactMode === "video" ? "active" : ""} aria-pressed={contactMode === "video"} onClick={() => setMode("video")}><Video />視訊通話</button>
        </div>
        <div className="family-contact-guidance" role="status">
          {contactMode === "message" && <><MessageCircle aria-hidden="true" /><span><strong>想對家人說什麼呢？</strong><small>點選家人後，使用右下方真正的聊天室傳送。</small></span></>}
          {contactMode === "voice" && <><Phone aria-hidden="true" /><span><strong>{actionRoom ? `已選擇${actionRoom.relationship_label || "家人"}${actionRoom.name}` : "請先選擇家人"}</strong><small>通話是模擬流程，不會真的撥號。</small></span><button type="button" onClick={() => onCall()}>選擇聯絡人</button></>}
          {contactMode === "video" && <><Video aria-hidden="true" /><span><strong>{actionRoom ? `已選擇${actionRoom.relationship_label || "家人"}${actionRoom.name}` : "請先選擇家人"}</strong><small>模擬視訊：會打開這台電腦的鏡頭讓你看到自己，不會真的連到家人。</small></span>{actionRoom && <button type="button" onClick={() => setVideoCallId(actionRoom.id)}>開始視訊</button>}</>}
        </div>
      </section>

      <section ref={list} className="family-chat-list" aria-label="家人列表">
        <div className="family-chat-panel-heading"><div><p>RECENT CONVERSATIONS</p><h2>最近的對話</h2></div><span>{connectedCount} 位</span></div>
        <div className="family-chat-contacts">
          {rooms.map(item => {
            const latest = item.messages.at(-1);
            return <article key={item.id} className={selected === item.id ? "family-chat-contact-active" : ""}>
              <button className="family-chat-person" aria-pressed={selected === item.id} onClick={() => { setContactMode("message"); choose(item.id); }}>
                <ProfileAvatar session={session} name={item.name} source={{ kind: "family", seniorId, familyMemberId: item.id }} hasAvatar={item.hasAvatar} className="family-avatar" />
                <span className="family-chat-contact-copy">
                  <span className="family-chat-contact-top"><strong>{item.name}</strong>{latest && <time dateTime={latest.created_at}>{timestamp(latest.created_at)}</time>}</span>
                  <span className="family-chat-relationship">{item.relationship_label || "家人"}</span>
                  <span className="family-chat-preview">{latest ? (latest.content.length > 60 ? `${latest.content.slice(0, 60)}…` : latest.content) : "尚無留言，說聲你好吧"}</span>
                </span>
              </button>
              <button type="button" className="family-chat-phone" disabled aria-label={`打電話給${item.relationship_label ?? ""}${item.name}，通話功能尚未連線`}><Phone aria-hidden="true" /></button>
            </article>;
          })}
          {!loading && !rooms.length && !failed && <p className="family-chat-empty-list">目前沒有最近對話。</p>}
        </div>
      </section>

      </div>
      <div className="family-contact-column family-contact-right">
      <section className="family-quick-actions" aria-labelledby="family-quick-title">
        <header><p>QUICK CONTACT</p><h2 id="family-quick-title">快速聯絡</h2></header>
        <div>
          <button type="button" className="is-primary" onClick={() => setMode("message")}><span><MessageCircleMore /></span><strong>傳送訊息</strong><small>選擇已授權家人，家人會收到</small></button>
          <button type="button" className="is-solid" onClick={() => onCall()}><span><Phone /></span><strong>撥打電話</strong><small>選擇聯絡人（模擬通話，不會真的撥出）</small></button>
          <button type="button" className="is-solid" onClick={() => setMode("video")}><span><Video /></span><strong>視訊通話</strong><small>模擬視訊，不會真的連線</small></button>
        </div>
        {/* 11-28: tiles as in the user's mockup, no note underneath (the user asked to drop it); the call and video windows
            themselves still say the calls are simulated, and each tile's hidden hint says it for screen readers. */}
      </section>

      <section className={`family-chat-thread family-chat-stage${room ? " is-open" : " is-snapshots"}`} aria-label={room ? "聊天內容" : "家人快照"}>
        {room ? <>
          <div className="family-chat-thread-header">
            <button type="button" className="family-chat-back" aria-label="返回家人快照" title="返回家人快照" onClick={() => choose(null)}><ChevronLeft aria-hidden="true" />返回</button>
            <div className="family-chat-thread-identity">
              <ProfileAvatar session={session} name={room.name} source={{ kind: "family", seniorId, familyMemberId: room.id }} hasAvatar={room.hasAvatar} className="family-avatar" />
              <div><h2 ref={heading} tabIndex={-1}>{room.name}{room.relationship_label ? `（${room.relationship_label}）` : ""}</h2><p role="status" aria-live="polite">共 {room.messages.length} 則留言</p></div>
            </div>
          </div>
          <ol aria-label="歷史訊息" className="family-chat-messages" tabIndex={0}>{room.messages.map(message => {
            const own = message.sender_role === "senior";
            const sourceLabel = messageSourceLabel(message.source);
            return <li key={message.id} className={own ? "family-chat-own" : "family-chat-incoming"}>
              <strong>{own ? "我" : room.name}</strong>
              <p>{message.content}</p>
              {sourceLabel ? <div className="family-chat-message-meta">
                <span className="family-chat-message-source">{sourceLabel}</span>
                <time dateTime={message.created_at}>{threadTimestamp.format(new Date(message.created_at))}</time>
              </div> : <time dateTime={message.created_at}>{threadTimestamp.format(new Date(message.created_at))}</time>}
            </li>;
          })}</ol>
          {!room.messages.length && <p className="family-chat-no-messages">尚無留言，可以傳送第一則訊息。</p>}
          <MessageDataConsentSettings controller={dataConsent} />
          {dataConsent.consent?.effective.history_retrieval && dataConsent.consent.effective.personalization_analysis &&
            dataConsent.consent.effective.reply_preview && <PersonaAgentControls key={`${session.profileId}:${seniorId}:${room.id}`}
              session={session} seniorId={seniorId} familyId={room.id} />}
          <form className="family-chat-composer" onSubmit={event => { event.preventDefault(); void send(); }}>
            <label htmlFor="senior-family-message">留言內容</label>
            <div className="family-chat-compose-row">
              <textarea id="senior-family-message" maxLength={1000} rows={2} placeholder="寫下想對家人說的話…" value={draft} disabled={busy} {...dataConsent.editorEvents} onChange={event => { dataConsent.observe(event); setDraft(event.target.value); }} />
              <button type="submit" disabled={busy || !draft.trim()}><Send aria-hidden="true" />傳送</button>
            </div>
          </form>
          {/* 11-29: 「傳送中／已傳送」 only for screen readers (the user asked not to see them); a failure stays on screen. */}
          <p role="status" aria-live="polite" className={`family-chat-send-notice${notice === "已傳送" || notice === "傳送中" ? " is-quiet" : ""}`}>{notice}</p>
        </> : <FamilySnapshots session={session} seniorId={seniorId} />}
      </section>
      </div>
    </div>
    {videoCallRoom && <DemoVideoCall session={session} seniorId={seniorId} target={videoCallRoom} cameraEnabled={cameraEnabled} onClose={() => setVideoCallId(null)} />}
  </section>;
}
