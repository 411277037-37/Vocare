"use client";

import { useEffect, useState } from "react";
import { CircleAlert, Clock3, MessageCircle, ShieldCheck } from "lucide-react";
import { vocareApi, type ApiSession, type ConversationHealth } from "./vocare-api";

const DAYS = 30;
const when = new Intl.DateTimeFormat("zh-TW", {
  timeZone: "Asia/Taipei", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false,
});

/**
 * Body and mood the senior mentioned to VoCare, as the Agent organised them: one summary line each, never the
 * conversation. Shown only with the health permission; gone when the senior deletes the memory it came from.
 */
export function ConversationHealthNotes({ session, seniorId, authorized, permissionState }: {
  session: ApiSession | null;
  seniorId: number;
  authorized: boolean;
  permissionState: "loading" | "ready" | "error";
}) {
  const [state, setState] = useState<"loading" | "success" | "error">("loading");
  const [data, setData] = useState<ConversationHealth | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!session || !authorized || permissionState !== "ready") return;
    let active = true;
    vocareApi.conversationHealth(session, seniorId, DAYS).then(
      result => { if (active) { setData(result); setState("success"); } },
      () => { if (active) setState("error"); },
    );
    return () => { active = false; };
  }, [session, seniorId, authorized, permissionState, attempt]);

  let body;
  if (permissionState !== "ready") {
    body = <div className={`family-health-state ${permissionState === "error" ? "is-error" : ""}`} role="status"><Clock3 aria-hidden="true" /><div><strong>{permissionState === "error" ? "暫時無法確認授權" : "正在確認授權"}</strong><p>確認前不會顯示對話紀錄。</p></div></div>;
  } else if (!authorized) {
    body = <div className="family-health-state"><ShieldCheck aria-hidden="true" /><div><strong>未獲授權查看健康資料</strong><p>長輩在授權設定開放「健康」後，這裡才會顯示內容。</p></div></div>;
  } else if (state === "loading") {
    body = <div className="family-health-state" role="status"><Clock3 aria-hidden="true" /><div><strong>正在取得對話紀錄</strong><p>請稍候。</p></div></div>;
  } else if (state === "error" || !data) {
    body = <div className="family-health-state is-error" role="alert"><CircleAlert aria-hidden="true" /><div><strong>暫時無法取得對話紀錄</strong><p>本機的 VoCare AI 服務可能沒有開啟。</p></div>
      <button type="button" onClick={() => { setState("loading"); setAttempt(value => value + 1); }}>重新整理</button></div>;
  } else if (!data.entries.length) {
    body = <div className="family-health-state"><MessageCircle aria-hidden="true" /><div><strong>最近 {data.days} 天沒有相關紀錄</strong><p>長輩和 VoCare 的對話裡，沒有整理到身體或心情的狀況。</p></div></div>;
  } else {
    body = <>
      <ul className="conversation-health-list">{data.entries.map(entry => <li key={entry.id} data-state={entry.state}>
        <time dateTime={entry.observed_at}>{when.format(new Date(entry.observed_at))}</time>
        <span className="conversation-health-label">{entry.label}</span>
        <p>{entry.content}</p>
        <small>{entry.state_label}</small>
      </li>)}</ul>
      {data.total > data.entries.length && <p className="conversation-health-more">另有 {data.total - data.entries.length} 筆較早的紀錄沒有列出。</p>}
    </>;
  }

  return <section className="panel conversation-health" aria-labelledby="conversation-health-title">
    <header>
      <p className="eyebrow">FROM CONVERSATIONS</p>
      <h2 id="conversation-health-title">對話中提到的身體與心情</h2>
      <p>最近 {DAYS} 天，VoCare 從長輩的聊天整理出的摘要，不是對話全文。可能不完整或有誤，也不是診斷。</p>
    </header>
    {body}
  </section>;
}
