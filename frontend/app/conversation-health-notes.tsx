"use client";

import { useEffect, useState } from "react";
import { ChevronDown, CircleAlert, Clock3, MessageCircle, RefreshCw, ShieldCheck } from "lucide-react";
import { VoCareApiError, vocareApi, type ApiSession, type ConversationHealth, type ConversationHealthEntry, type ConversationHealthTopic } from "./vocare-api";

const DAYS = 30;
const when = new Intl.DateTimeFormat("zh-TW", {
  timeZone: "Asia/Taipei", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
});

type Props = {
  session: ApiSession | null;
  seniorId: number;
  authorized: boolean;
  permissionState: "loading" | "ready" | "error";
};

function topicsFor(data: ConversationHealth): ConversationHealthTopic[] {
  if (data.topics) return data.topics;
  // Older model services still return only the flat list. Its totals can be
  // incomplete, so do not pretend this fallback contains all historic rows.
  const groups = new Map<string, ConversationHealthEntry[]>();
  for (const entry of [...data.entries].sort((a, b) => Date.parse(b.observed_at) - Date.parse(a.observed_at) || b.id - a.id)) {
    const entries = groups.get(entry.category) ?? [];
    entries.push(entry);
    groups.set(entry.category, entries);
  }
  return [...groups].map(([category, entries]) => ({ category, label: entries[0].label, total: entries.length, latest: entries[0], history: entries.slice(1) }));
}

function Mention({ entry }: { entry: ConversationHealthEntry }) {
  return <>
    <time dateTime={entry.observed_at}>{when.format(new Date(entry.observed_at))}</time>
    <p>{entry.content}</p>
    <small className="conversation-health-status" data-state={entry.state}>{entry.state_label}</small>
  </>;
}

/** Account/permission changes remount the view so protected snapshots cannot leak between sessions. */
export function ConversationHealthNotes(props: Props) {
  return <ConversationHealthContent key={`${props.seniorId}:${props.session?.accessToken ?? ""}:${props.authorized}:${props.permissionState}`} {...props} />;
}

function ConversationHealthContent({ session, seniorId, authorized, permissionState }: Props) {
  const [state, setState] = useState<"loading" | "success" | "error">("loading");
  const [data, setData] = useState<ConversationHealth | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [refreshing, setRefreshing] = useState(false);
  const [updateFailed, setUpdateFailed] = useState(false);
  const [accessDenied, setAccessDenied] = useState(false);
  useEffect(() => {
    if (!session || !authorized || permissionState !== "ready") return;
    let active = true;
    let inFlight = false;
    const load = async () => {
      if (inFlight || !active) return;
      inFlight = true;
      setRefreshing(true);
      try {
        const result = await vocareApi.conversationHealth(session, seniorId, DAYS);
        if (!result || !Array.isArray(result.entries) || !Number.isInteger(result.days) || !Number.isInteger(result.total)
          || (result.topics !== undefined && !Array.isArray(result.topics))) {
          throw new Error("Invalid conversation health response");
        }
        if (active) { setData(result); setState("success"); setUpdateFailed(false); setAccessDenied(false); }
      } catch (error) {
        if (!active) return;
        if (error instanceof VoCareApiError && (error.status === 401 || error.status === 403)) {
          setData(null); setAccessDenied(true); setState("error");
        } else {
          setState("error"); setUpdateFailed(true);
        }
      } finally {
        inFlight = false;
        if (active) setRefreshing(false);
      }
    };
    const refreshVisible = () => { if (document.visibilityState !== "hidden") void load(); };
    void load();
    const timer = window.setInterval(refreshVisible, 30_000);
    window.addEventListener("focus", refreshVisible);
    document.addEventListener("visibilitychange", refreshVisible);
    return () => {
      active = false;
      window.clearInterval(timer);
      window.removeEventListener("focus", refreshVisible);
      document.removeEventListener("visibilitychange", refreshVisible);
    };
  }, [session, seniorId, authorized, permissionState, attempt]);

  const reload = () => { setAttempt(value => value + 1); };
  const topics = data ? topicsFor(data) : [];

  let body;
  if (permissionState !== "ready") {
    body = <div className={`family-health-state ${permissionState === "error" ? "is-error" : ""}`} role="status"><Clock3 aria-hidden="true" /><div><strong>{permissionState === "error" ? "暫時無法確認授權" : "正在確認授權"}</strong><p>確認前不會顯示對話紀錄。</p></div></div>;
  } else if (!authorized) {
    body = <div className="family-health-state"><ShieldCheck aria-hidden="true" /><div><strong>未獲授權查看健康資料</strong><p>長輩在授權設定開放「健康」後，這裡才會顯示內容。</p></div></div>;
  } else if (accessDenied) {
    body = <div className="family-health-state" role="status"><ShieldCheck aria-hidden="true" /><div><strong>目前無法查看健康資料</strong><p>授權或登入狀態已變更，請重新確認。</p></div></div>;
  } else if (state === "loading" || !session) {
    body = <div className="family-health-state" role="status"><Clock3 aria-hidden="true" /><div><strong>正在取得對話紀錄</strong><p>請稍候。</p></div></div>;
  } else if (!data) {
    body = <div className="family-health-state is-error" role="alert"><CircleAlert aria-hidden="true" /><div><strong>暫時無法取得對話紀錄</strong><p>本機的 VoCare AI 服務可能沒有開啟。</p></div>
      <button type="button" onClick={reload} disabled={refreshing}>重新整理</button></div>;
  } else if (!topics.length) {
    body = <div className="family-health-state"><MessageCircle aria-hidden="true" /><div><strong>最近 {data.days} 天沒有相關紀錄</strong><p>長輩和 VoCare 的對話裡，沒有整理到身體或心情的狀況。</p></div></div>;
  } else {
    body = <>
      <p className="conversation-health-guide">各主題顯示最新提及，較早內容可展開查看；不同症狀仍須分別確認。</p>
      <ul className="conversation-health-topics">{topics.map(topic => <li key={topic.category} data-state={topic.latest.state}>
        <div className="conversation-health-current">
          <span className="conversation-health-label">{topic.label}</span>
          <span className="conversation-health-latest">最新提及</span>
          <Mention entry={topic.latest} />
        </div>
        {topic.total > 1 && <details className="conversation-health-history">
          <summary>查看較早紀錄（{topic.total - 1}）<ChevronDown aria-hidden="true" /></summary>
          <ol>{topic.history.map(entry => <li key={entry.id}><Mention entry={entry} /></li>)}</ol>
          {topic.total > topic.history.length + 1 && <p className="conversation-health-more">另有 {topic.total - topic.history.length - 1} 筆較早紀錄未列出。</p>}
        </details>}
      </li>)}</ul>
      {!data.topics && data.total > data.entries.length && <p className="conversation-health-more">另有 {data.total - data.entries.length} 筆較早的紀錄沒有列出。</p>}
    </>;
  }

  return <section className="panel conversation-health" aria-labelledby="conversation-health-title">
    <header>
      <div className="conversation-health-heading"><h2 id="conversation-health-title">對話中提到的身體與心情</h2>
        {session && authorized && permissionState === "ready" && !accessDenied && <button type="button" onClick={reload} disabled={refreshing} aria-label="更新對話摘要"><RefreshCw aria-hidden="true" />{refreshing ? "更新中" : "更新"}</button>}
      </div>
      <p>最近 {DAYS} 天，VoCare 從長輩的聊天整理出的摘要，不是對話全文。可能不完整或有誤，也不是診斷。</p>
    </header>
    {updateFailed && data && <p className="conversation-health-update-error" role="status">暫時無法更新，以下為上次取得的紀錄。請稍後再試。</p>}
    {body}
  </section>;
}
