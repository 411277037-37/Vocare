"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, CalendarDays, Check, Clock3, MessageCircleMore, Pill, X } from "lucide-react";
import { AccessibleDialog } from "./accessible-dialog";
import { vocareApi, type ApiMessage, type ApiReminderNotification, type ApiSession } from "./vocare-api";
import { playUiSound } from "./ui-sounds";
import { ProfileAvatar } from "./profile-avatar";

/*
 * 通知中心 for the 真人陪伴 home, opened from the bell.
 * Only real things are listed: family messages (unread = not yet read on the server) and today's
 * reminders whose time has come (with what happened to them). 全部標為已讀 marks the messages read
 * on the server; reminders have no "read" state, so they never carry the unread dot.
 * Layout after the reference: a white card; 全部 / 未讀 as a small segmented switch; full-width rows split by lines —
 * a round avatar with a small badge, who (bold) and when, what happened (the thing in bold), a grey preview,
 * and a green dot on unread ones.
 */

type Notice = {
  key: string;
  kind: "message" | "reminder" | "medication";
  /** The small badge on the avatar. */
  badge: "message" | "done" | "missed" | "waiting";
  who: string;
  /** Grey words after the name, before the time (e.g. 女兒). */
  tag?: string;
  action: string;
  object?: string;
  after?: string;
  preview?: string;
  at: string;
  unread: boolean;
  messageId?: number;
  from?: { id: number; name: string; hasAvatar: boolean };
};

type CompanionNoticesProps = {
  session: ApiSession;
  seniorId: number;
  reminderNotifications: ApiReminderNotification[];
  onClose: () => void;
  onUnreadChange: (count: number) => void;
  onOpenMessages: () => void;
  onOpenReminders: () => void;
};

const TZ = "Asia/Taipei";
const FIRST_VIEW = 6;
const dayKey = (value: string | Date) => new Intl.DateTimeFormat("en-CA", { timeZone: TZ, year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(value));

function clockText(value: string) {
  const parts = new Intl.DateTimeFormat("zh-TW", { timeZone: TZ, hour: "numeric", minute: "2-digit", hour12: true }).formatToParts(new Date(value));
  const period = parts.find(part => part.type === "dayPeriod")?.value ?? "";
  const hour = parts.find(part => part.type === "hour")?.value ?? "";
  const minute = parts.find(part => part.type === "minute")?.value ?? "";
  return `${period} ${hour}:${minute}`.trim();
}

/** The corner time: 剛剛, N 分鐘前, N 小時前 (today), 昨天, N 天前 (this week), else M/D. */
function agoText(value: string) {
  const minutes = Math.floor((Date.now() - new Date(value).getTime()) / 60_000);
  if (minutes < 1) return "剛剛";
  if (minutes < 60) return `${minutes} 分鐘前`;
  const key = dayKey(value);
  if (key === dayKey(new Date())) return `${Math.floor(minutes / 60)} 小時前`;
  if (key === dayKey(new Date(Date.now() - 86_400_000))) return "昨天";
  const days = Math.round((new Date(dayKey(new Date())).getTime() - new Date(key).getTime()) / 86_400_000);
  if (days < 7) return `${days} 天前`;
  const [, month, date] = key.split("-").map(Number);
  return `${month}/${date}`;
}

const reminderStatus: Record<ApiReminderNotification["action"], string> = {
  notified: "還沒完成",
  snoozed: "稍後再提醒",
  taken: "已服用",
  skipped: "已略過",
  completed: "已完成",
  missed: "錯過了",
};

function reminderNotice(item: ApiReminderNotification): Notice {
  const medication = item.source_type === "medication";
  const pickup = item.source_type === "pickup";
  const name = medication ? (item.medication_name ?? item.title) : item.title;
  const detail = medication ? item.dosage : item.description;
  const extra = [item.location, medication ? item.instruction : null].filter(Boolean).join("・");
  return {
    key: `reminder-${item.id}`,
    kind: medication ? "medication" : "reminder",
    badge: item.action === "missed" ? "missed" : ["taken", "completed"].includes(item.action) ? "done" : "waiting",
    who: medication ? "用藥提醒" : pickup ? "領藥提醒" : "生活提醒",
    action: pickup && item.action === "completed" ? "已確認收到" :
      pickup && item.action === "skipped" ? "已撤銷" : reminderStatus[item.action],
    object: detail ? `${name} ${detail}` : name,
    preview: `原定 ${clockText(item.scheduled_at)}${extra ? `・${extra}` : ""}`,
    at: item.notified_at ?? item.scheduled_at,
    unread: false,
  };
}

export function CompanionNotices({ session, seniorId, reminderNotifications, onClose, onUnreadChange, onOpenMessages, onOpenReminders }: CompanionNoticesProps) {
  const [messages, setMessages] = useState<{ message: ApiMessage; from: { id: number; name: string; relation: string; hasAvatar: boolean } }[]>([]);
  const [loadState, setLoadState] = useState<"loading" | "ready" | "error">("loading");
  const [tab, setTab] = useState<"all" | "unread">("all");
  const [showAll, setShowAll] = useState(false);
  const [marking, setMarking] = useState(false);
  const [status, setStatus] = useState("");
  const alive = useRef(true);
  const reportUnread = useRef(onUnreadChange);
  useEffect(() => { reportUnread.current = onUnreadChange; }, [onUnreadChange]);

  // The time the panel judges "due" by: taken when it opens and again whenever the messages arrive.
  const [now, setNow] = useState(() => Date.now());
  const fetchAll = useCallback(async () => {
    try {
      const members = await vocareApi.familyMembers(session, seniorId);
      const [links, avatarRows] = await Promise.all([
        Promise.all(members.map(member => vocareApi.familyLink(session, seniorId, member.id).catch(() => null))),
        vocareApi.familyAvatars(session, seniorId).catch(() => []),
      ]);
      const photos = new Map(avatarRows.map(row => [row.family_member_id, row.has_avatar]));
      const rooms = members.filter((_, index) => links[index]?.can_use_messages);
      const lists = await Promise.all(rooms.map(member => vocareApi.messages(session, seniorId, member.id)));
      if (!alive.current) return;
      const rows = lists.flatMap((list, index) => list
        .filter(message => message.sender_role === "family" && message.family_member_id === rooms[index].id)
        .map(message => ({ message, from: { id: rooms[index].id, name: rooms[index].name, relation: rooms[index].relationship_label || "家人", hasAvatar: photos.get(rooms[index].id) === true } })));
      setMessages(rows);
      setNow(Date.now());
      setLoadState("ready");
      reportUnread.current(rows.filter(row => !row.message.read_at).length);
    } catch {
      if (alive.current) setLoadState("error");
    }
  }, [session, seniorId]);

  const load = useCallback(() => { setLoadState("loading"); void fetchAll(); }, [fetchAll]);
  useEffect(() => {
    alive.current = true;
    // The first state is already "loading" and every change happens after the requests answer (fetch on open).
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the rule cannot see that the updates come after await.
    void fetchAll();
    return () => { alive.current = false; };
  }, [fetchAll]);

  const notices = useMemo(() => {
    const fromMessages: Notice[] = messages.map(({ message, from }) => ({
      key: `message-${message.id}`, kind: "message", badge: "message", who: from.name,
      tag: from.relation, action: "傳了一則", object: "留言", after: "給你", preview: message.content,
      at: message.created_at, unread: !message.read_at, messageId: message.id,
      from: { id: from.id, name: from.name, hasAvatar: from.hasAvatar },
    }));
    const fromReminders = reminderNotifications
      .filter(item => new Date(item.scheduled_at).getTime() <= now)
      .map(reminderNotice);
    return [...fromMessages, ...fromReminders].sort((a, b) => b.at.localeCompare(a.at));
  }, [messages, reminderNotifications, now]);

  const unreadCount = notices.filter(item => item.unread).length;
  const inTab = tab === "unread" ? notices.filter(item => item.unread) : notices;
  const visible = showAll || tab === "unread" ? inTab : inTab.slice(0, FIRST_VIEW);
  const hasMore = tab === "all" && inTab.length > FIRST_VIEW;

  async function markAllRead() {
    const unread = messages.filter(row => !row.message.read_at);
    if (!unread.length || marking) return;
    void playUiSound("click");
    setMarking(true);
    const results = await Promise.allSettled(unread.map(row => vocareApi.markMessageRead(session, row.message.id)));
    if (!alive.current) return;
    const done = new Map<number, string>();
    results.forEach((result, index) => {
      if (result.status === "fulfilled") done.set(unread[index].message.id, result.value.read_at ?? new Date().toISOString());
    });
    const next = messages.map(row => done.has(row.message.id) ? { ...row, message: { ...row.message, read_at: done.get(row.message.id)! } } : row);
    setMessages(next);
    setMarking(false);
    const left = next.filter(row => !row.message.read_at).length;
    reportUnread.current(left);
    setStatus(left ? `有 ${left} 則沒有標成功，請再試一次` : "已全部標為已讀");
  }

  function open(item: Notice) {
    void playUiSound("click");
    if (item.kind === "message") onOpenMessages();
    else onOpenReminders();
  }

  const Icon = (kind: Notice["kind"]) => kind === "message" ? MessageCircleMore : kind === "medication" ? Pill : CalendarDays;
  const Badge = (badge: Notice["badge"]) => badge === "message" ? MessageCircleMore : badge === "done" ? Check : badge === "missed" ? AlertCircle : Clock3;

  return <div className="notice-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) onClose(); }}>
    <AccessibleDialog className="notice-center" role="dialog" aria-modal="true" aria-labelledby="notice-center-title" onDismiss={onClose}>
      <header className="notice-head">
        <h2 id="notice-center-title">通知中心</h2>
        <div className="notice-tabs" role="group" aria-label="通知範圍">
          <button type="button" data-tab="all" aria-pressed={tab === "all"} aria-label={`全部通知，共 ${notices.length} 則`} onClick={() => setTab("all")}>全部</button>
          <button type="button" data-tab="unread" aria-pressed={tab === "unread"} aria-label={`未讀通知，${unreadCount} 則`} onClick={() => setTab("unread")}>未讀{unreadCount > 0 && <span className="notice-count" aria-hidden="true">{unreadCount}</span>}</button>
        </div>
        <button type="button" className="notice-close" aria-label="關閉通知中心" onClick={onClose}><X aria-hidden="true" /></button>
      </header>
      <div className="notice-body">
        {loadState === "loading" && !notices.length && <p className="notice-empty" role="status">正在讀取通知…</p>}
        {loadState === "error" && <div className="notice-empty" role="alert"><p>家人留言暫時讀不到。</p><button type="button" onClick={() => void load()}>再試一次</button></div>}
        {loadState !== "loading" && !visible.length && <p className="notice-empty">{tab === "unread" ? "沒有未讀的通知" : "目前沒有通知"}</p>}
        {visible.length > 0 && <ul className="notice-list">
          {visible.map(item => {
            const ItemIcon = Icon(item.kind);
            const BadgeIcon = Badge(item.badge);
            return <li key={item.key} className={item.unread ? "is-unread" : undefined}>
              <button type="button" className="notice-item" onClick={() => open(item)}>
                <span className="notice-item-face">
                  {item.from
                    ? <ProfileAvatar session={session} name={item.from.name} source={{ kind: "family", seniorId, familyMemberId: item.from.id }} hasAvatar={item.from.hasAvatar} className="notice-item-avatar" />
                    : <span className={`notice-item-icon is-${item.kind}`} aria-hidden="true"><ItemIcon /></span>}
                  <span className={`notice-item-badge is-${item.badge}`} aria-hidden="true"><BadgeIcon /></span>
                </span>
                <span className="notice-item-copy">
                  <span className="notice-item-top"><strong>{item.who}</strong><small>{item.tag ? `${item.tag}・` : ""}{agoText(item.at)}</small></span>
                  <span className="notice-item-action">{item.action}{item.object && <b>{item.object}</b>}{item.after}</span>
                  {item.preview && <span className="notice-item-preview">{item.preview}</span>}
                </span>
                {item.unread ? <i className="notice-item-dot"><span className="sr-only">未讀</span></i> : <i aria-hidden="true" />}
              </button>
            </li>;
          })}
        </ul>}
      </div>
      {(hasMore || unreadCount > 0 || marking) && <footer className="notice-foot">
        {(unreadCount > 0 || marking) && <button type="button" className="notice-mark" onClick={() => void markAllRead()} disabled={!unreadCount || marking}>{marking ? "標記中…" : "全部標為已讀"}</button>}
        {hasMore && <button type="button" className="notice-more" onClick={() => setShowAll(value => !value)}>{showAll ? "只看最近的通知" : "查看所有通知"}</button>}
      </footer>}
      <p className="sr-only" role="status">{status}</p>
    </AccessibleDialog>
  </div>;
}
