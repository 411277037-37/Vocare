"use client";

import { PersonaAgentControls } from "./persona-agent-controls";
import { MessageDataConsentSettings, useMessageDataConsent } from "./message-data-consent";
import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowDown, ArrowUp, CircleAlert, Clock3, Info, LockKeyhole, MessageCircle } from "lucide-react";
import { FamilyContactHistory } from "./contact-calls";
import { vocareApi, VoCareApiError, type ApiMessage, type ApiSession } from "./vocare-api";
import { messageSourceLabel } from "./message-source-label";
import { playUiSound } from "./ui-sounds";
import { FamilySnapshotCamera } from "./family-snapshot-camera";
import { ProfileAvatar } from "./profile-avatar";

type Props = {
  session: ApiSession;
  seniorId: number;
  familyMemberId: number;
  seniorName: string;
  familyName: string;
  allowed: boolean;
  initialMessages: ApiMessage[];
  draft: string;
  onDraftChange: (value: string) => void;
  onMessagesChange: (messages: ApiMessage[]) => void;
  onCall: (query?: string) => void;
};

type LoadState = "loading" | "success" | "error" | "unauthorized";
const PAGE_SIZE = 40;
const TAIPEI_TIMEZONE = "Asia/Taipei";

const messageTime = new Intl.DateTimeFormat("zh-TW", {
  timeZone: TAIPEI_TIMEZONE,
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
const messageDate = new Intl.DateTimeFormat("zh-TW", {
  timeZone: TAIPEI_TIMEZONE,
  year: "numeric",
  month: "long",
  day: "numeric",
  weekday: "short",
});
const dateKey = new Intl.DateTimeFormat("en-CA", {
  timeZone: TAIPEI_TIMEZONE,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

function validMessageDate(value: string) {
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? null : parsed;
}

export function sortFamilyMessages(messages: ApiMessage[]) {
  return [...messages].sort((left, right) => {
    const leftTime = Date.parse(left.created_at);
    const rightTime = Date.parse(right.created_at);
    const difference = (Number.isNaN(leftTime) ? 0 : leftTime) - (Number.isNaN(rightTime) ? 0 : rightTime);
    return difference || left.id - right.id;
  });
}

function mergeMessages(current: ApiMessage[], incoming: ApiMessage[]) {
  const rows = new Map(current.map(message => [message.id, message]));
  incoming.forEach(message => rows.set(message.id, message));
  return sortFamilyMessages([...rows.values()]);
}

export function FamilyMessageCenter({
  session, seniorId, familyMemberId, seniorName, familyName, allowed,
  initialMessages, draft, onDraftChange, onMessagesChange, onCall,
}: Props) {
  const dataConsent = useMessageDataConsent(session, seniorId, familyMemberId);
  const [messages, setMessages] = useState(() => sortFamilyMessages(initialMessages.filter(message =>
    message.senior_id === seniorId && message.family_member_id === familyMemberId
  )));
  const [loadState, setLoadState] = useState<LoadState>(allowed ? "loading" : "unauthorized");
  const [refreshNotice, setRefreshNotice] = useState("");
  const [sendError, setSendError] = useState("");
  const [sending, setSending] = useState(false);
  const [visibleCount, setVisibleCount] = useState(PAGE_SIZE);
  const [reload, setReload] = useState(0);
  const [showLatest, setShowLatest] = useState(false);
  const messageListRef = useRef<HTMLDivElement>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const atBottom = useRef(true);
  const initialScroll = useRef(true);
  const sendLock = useRef(false);
  const loadGeneration = useRef(0);
  const sendGeneration = useRef(0);
  const forceBottom = useRef(false);

  useEffect(() => {
    if (!allowed) return;
    const generation = ++loadGeneration.current;
    let active = true;
    let running = false;
    async function load() {
      if (running) return;
      running = true;
      try {
        const permission = await vocareApi.familyLink(session, seniorId, familyMemberId);
        if (!active || generation !== loadGeneration.current) return;
        if (!permission.can_use_messages) {
          setMessages([]); onMessagesChange([]); setLoadState("unauthorized"); setRefreshNotice("");
          return;
        }
        const rows = sortFamilyMessages((await vocareApi.messages(session, seniorId, familyMemberId)).filter(message =>
          message.senior_id === seniorId && message.family_member_id === familyMemberId
        ));
        if (!active || generation !== loadGeneration.current) return;
        const unread = rows.filter(message => message.sender_role === "senior" && !message.read_at);
        const readResults = await Promise.allSettled(unread.map(message => vocareApi.markMessageRead(session, message.id)));
        const readUpdates = readResults.flatMap(result => result.status === "fulfilled" ? [result.value] : []);
        const next = mergeMessages(rows, readUpdates);
        if (!active || generation !== loadGeneration.current) return;
        setMessages(next); onMessagesChange(next); setLoadState("success"); setRefreshNotice("");
      } catch (error) {
        if (!active || generation !== loadGeneration.current) return;
        if (error instanceof VoCareApiError && error.status === 403) {
          setMessages([]); onMessagesChange([]); setLoadState("unauthorized"); setRefreshNotice("");
        } else {
          setLoadState(current => current === "success" ? "success" : "error");
          setRefreshNotice("留言暫時無法更新；若畫面已有內容，會保留上次成功取得的紀錄。");
        }
      } finally {
        running = false;
      }
    }
    void load();
    const timer = window.setInterval(() => void load(), 5000);
    const onFocus = () => void load();
    window.addEventListener("focus", onFocus);
    return () => {
      active = false;
      if (loadGeneration.current === generation) loadGeneration.current += 1;
      window.clearInterval(timer); window.removeEventListener("focus", onFocus);
    };
  }, [allowed, familyMemberId, onMessagesChange, reload, seniorId, session]);

  useEffect(() => () => {
    sendGeneration.current += 1;
    sendLock.current = false;
  }, [familyMemberId, seniorId, session.profileId]);

  useEffect(() => {
    const list = messageListRef.current;
    if (!list || !messages.length) return;
    if (initialScroll.current || forceBottom.current || atBottom.current) {
      list.scrollTop = list.scrollHeight;
      initialScroll.current = false;
      forceBottom.current = false;
      setShowLatest(false);
    }
  }, [messages]);

  useEffect(() => {
    const list = messageListRef.current;
    if (!list || !allowed || typeof ResizeObserver === "undefined") return;
    // Composer growth and viewport changes keep a latest-message reader at the bottom.
    // Someone reading older messages keeps their position.
    const observer = new ResizeObserver(() => {
      if (!atBottom.current) return;
      list.scrollTop = list.scrollHeight;
      setShowLatest(false);
    });
    observer.observe(list);
    return () => observer.disconnect();
  }, [allowed, loadState]);

  useEffect(() => {
    const input = composerRef.current;
    if (!input) return;
    input.style.height = "auto";
    const styles = window.getComputedStyle(input);
    const minimum = Number.parseFloat(styles.minHeight) || 44;
    const maximum = Number.parseFloat(styles.maxHeight) || 152;
    const contentHeight = input.scrollHeight || minimum;
    input.style.height = `${Math.min(maximum, Math.max(minimum, contentHeight))}px`;
    input.style.overflowY = contentHeight > maximum ? "auto" : "hidden";
  }, [draft]);

  const visibleMessages = useMemo(() => messages.slice(-visibleCount), [messages, visibleCount]);

  async function sendMessage() {
    const content = draft.trim();
    if (!content || sending || sendLock.current) return;
    const generation = ++sendGeneration.current;
    sendLock.current = true; setSending(true); setSendError("");
    try {
      const created = await vocareApi.createMessage(session, {
        senior_id: seniorId,
        family_member_id: familyMemberId,
        sender_role: "family",
        content,
        ...dataConsent.snapshot(),
      });
      if (generation !== sendGeneration.current) return;
      const next = mergeMessages(messages, [created]);
      forceBottom.current = true;
      dataConsent.reset(); setMessages(next); onMessagesChange(next); onDraftChange(""); setLoadState("success");
      void playUiSound("success");
    } catch {
      if (generation === sendGeneration.current) {
        setSendError("暫時無法確認留言是否送出，內容已保留，請稍後重試。");
        void playUiSound("error");
      }
    } finally {
      if (generation === sendGeneration.current) {
        sendLock.current = false; setSending(false);
      }
    }
  }

  function scrollToLatest() {
    const list = messageListRef.current;
    if (!list) return;
    list.scrollTop = list.scrollHeight;
    atBottom.current = true;
    setShowLatest(false);
    list.focus({ preventScroll: true });
  }

  return <section className="family-message-center" aria-labelledby="family-message-page-title">
    <header className="family-message-heading">
      <h1 id="family-message-page-title">留言與聯絡</h1>
      <p>與{seniorName}一對一留言，也可管理聯絡人與通話紀錄。</p>
    </header>

    <div className="family-message-layout">
      <section className="family-conversation panel" aria-labelledby="family-conversation-title">
        <header className="family-conversation-header">
          <ProfileAvatar session={session} name={seniorName} source={{ kind: "senior", seniorId }} hasAvatar={allowed && loadState !== "unauthorized"} className="family-conversation-avatar" />
          <div><h2 id="family-conversation-title">{seniorName}</h2><p>一對一私人留言</p></div>
          <details className="family-conversation-privacy" onKeyDown={event => { if (event.key === "Escape") { event.currentTarget.open = false; event.currentTarget.querySelector("summary")?.focus(); } }}>
            <summary aria-label="留言隱私說明" title="留言隱私說明"><Info aria-hidden="true" /></summary>
            <p><LockKeyhole aria-hidden="true" />此留言串只包含您與{seniorName}；其他家屬有各自獨立的留言串。</p>
          </details>
        </header>

        <MessageDataConsentSettings controller={dataConsent} />
        {allowed && dataConsent.consent?.effective.history_retrieval && dataConsent.consent.effective.personalization_analysis &&
          dataConsent.consent.effective.reply_preview && <PersonaAgentControls key={`${session.profileId}:${seniorId}:${familyMemberId}`}
            session={session} seniorId={seniorId} familyId={familyMemberId} />}
        {!allowed || loadState === "unauthorized" ? <div className="family-message-state"><LockKeyhole aria-hidden="true" /><div><strong>未獲授權查看或傳送留言</strong><p>請由長者本人調整留言與聯絡授權。</p></div></div> : loadState === "loading" && !messages.length ? <div className="family-message-state" role="status"><Clock3 aria-hidden="true" /><div><strong>正在取得留言</strong><p>請稍候。</p></div></div> : loadState === "error" && !messages.length ? <div className="family-message-state is-error" role="alert"><CircleAlert aria-hidden="true" /><div><strong>暫時無法取得留言</strong><p>目前無法判斷是否已有留言。</p><button type="button" onClick={() => { setLoadState("loading"); setRefreshNotice(""); setReload(value => value + 1); }}>重新載入</button></div></div> : <>
          {refreshNotice && <div className="family-message-refresh-error" role="alert"><CircleAlert aria-hidden="true" /><span>{refreshNotice}</span></div>}
          <div className="family-message-history-shell">
            <div className="family-message-history" ref={messageListRef} tabIndex={0} role="log" aria-live="polite" aria-label={`您與${seniorName}的留言紀錄`} onScroll={event => {
              const target = event.currentTarget;
              const distance = Math.max(0, target.scrollHeight - target.scrollTop - target.clientHeight);
              const isAtBottom = distance < 48;
              atBottom.current = isAtBottom;
              setShowLatest(!isAtBottom && distance > 96);
            }}>
              {messages.length > visibleCount && <button type="button" className="family-message-older" onClick={() => setVisibleCount(count => count + PAGE_SIZE)}>顯示較早留言</button>}
              {!visibleMessages.length ? <div className="family-message-empty"><MessageCircle aria-hidden="true" /><strong>目前還沒有留言</strong><p>送出第一則留言後，會顯示在這個一對一留言串中。</p></div> : visibleMessages.map((message, index) => {
                const previous = visibleMessages[index - 1];
                const createdAt = validMessageDate(message.created_at);
                const previousDate = previous ? validMessageDate(previous.created_at) : null;
                const day = createdAt ? dateKey.format(createdAt) : "unknown";
                const showDate = !previous || (previousDate ? dateKey.format(previousDate) : "unknown") !== day;
                const mine = message.sender_role === "family";
                const sourceLabel = messageSourceLabel(message.source);
                const proxyReply = mine && message.source === "ai_generated";
                return <div className="family-message-entry" key={message.id}>
                  {showDate && <div className="family-message-date"><span>{createdAt ? messageDate.format(createdAt) : "日期未提供"}</span></div>}
                  <article className={`family-message-bubble ${mine ? "is-mine" : "is-senior"}${proxyReply ? " is-ai-proxy" : ""}`}>
                    <strong className="family-message-sr-only">{mine ? familyName : seniorName}</strong>
                    <p>{message.content}</p>
                    <footer className="family-message-stamp">{sourceLabel && <span className="family-message-source">{sourceLabel}</span>}{createdAt ? <time dateTime={message.created_at}>{messageTime.format(createdAt)}</time> : <span>時間未提供</span>}{mine && message.read_at && <small>已讀</small>}</footer>
                  </article>
                </div>;
              })}
            </div>
            {showLatest && <button type="button" className="family-message-latest" onClick={scrollToLatest}><ArrowDown aria-hidden="true" />回到最新訊息</button>}
          </div>
          <form className="family-message-composer" onSubmit={event => { event.preventDefault(); void sendMessage(); }}>
            <label htmlFor="family-message-composer">留言內容</label>
            <div className="family-message-input-row">
              <textarea ref={composerRef} id="family-message-composer" maxLength={1000} rows={1} value={draft} disabled={sending} {...dataConsent.editorEvents} onChange={event => { dataConsent.observe(event); onDraftChange(event.target.value); }} placeholder={`傳送訊息給${seniorName}…`} aria-describedby={draft.length ? "family-message-count" : undefined} />
              <button type="submit" disabled={sending || !draft.trim()} aria-label={sending ? "傳送中…" : "傳送留言"} title="傳送留言"><ArrowUp aria-hidden="true" /><span className="family-message-sr-only">{sending ? "傳送中…" : "傳送留言"}</span></button>
            </div>
            {draft.length > 0 && <small className="family-message-count" id="family-message-count">{draft.length} / 1000</small>}
            {sendError && <p role="alert">{sendError}</p>}
          </form>
        </>}
      </section>

      <aside className="family-message-side" aria-label="聯絡人與通話">
        <FamilyContactHistory session={session} seniorId={seniorId} allowed={allowed} onCall={onCall} />
      </aside>
    </div>
    <FamilySnapshotCamera key={`${session.role}:${session.profileId}:${seniorId}`} session={session} seniorId={seniorId} />
  </section>;
}
