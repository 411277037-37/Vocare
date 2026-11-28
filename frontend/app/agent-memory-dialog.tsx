"use client";
import { useEffect, useRef, useState } from "react";
import { X } from "lucide-react";
import { AccessibleDialog } from "./accessible-dialog";
import { vocareApi, type AgentMemories, type ApiSession } from "./vocare-api";

const categories: Record<string, string> = { core: "個人資訊", episodic: "生活事件", health: "健康提及", life_story: "人生故事" };
const sources: Record<string, string> = { user_statement: "本人對話", user_confirmation: "本人在對話中確認", user_edit: "本人在記憶管理修正", legacy: "既有紀錄（來源待核對）" };
function displayTime(value?: string | null) {
  if (!value) return "未記錄";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "時間待核對" : date.toLocaleString("zh-TW", { timeZone: "Asia/Taipei" });
}
function userEvidence(source?: string) {
  if (!source) return "未記錄";
  try {
    const parsed = JSON.parse(source);
    if (parsed?.format === "memory_turns_v1" && Array.isArray(parsed.turns)) {
      return parsed.turns.filter((turn: { user_text?: unknown }) => typeof turn.user_text === "string")
        .map((turn: { user_text: string }) => turn.user_text).join("\n");
    }
  } catch { /* Older records contain plain text. */ }
  return source;
}

type MemoryDialogProps = { session: ApiSession; seniorId: number; onClose: () => void };

export function AgentMemoryDialog(props: MemoryDialogProps) {
  return <OwnedMemoryDialog key={`${props.session.role}:${props.session.profileId}:${props.seniorId}`} {...props} />;
}

function OwnedMemoryDialog({ session, seniorId, onClose }: MemoryDialogProps) {
  const [state, setState] = useState<AgentMemories | null>(null);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [edit, setEdit] = useState<{ id: number; content: string; updated_at: string } | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [pauseAfterDelete, setPauseAfterDelete] = useState(true);
  const alive = useRef(true);
  const generation = useRef(0);
  const writing = useRef<number | null>(null);
  function isCurrent(version: number) { return alive.current && generation.current === version; }
  async function load(offset = 0) {
    const version = generation.current;
    try {
      const result = await vocareApi.agentMemories(session, seniorId, offset);
      if (isCurrent(version)) setState(result);
    } catch { if (isCurrent(version)) setNotice("暫時無法讀取記憶，請稍後再試。"); }
  }
  useEffect(() => {
    const version = ++generation.current;
    alive.current = true;
    vocareApi.agentMemories(session, seniorId, 0).then(
      result => { if (alive.current && generation.current === version) setState(result); },
      () => { if (alive.current && generation.current === version) setNotice("暫時無法讀取記憶，請稍後再試。"); },
    );
    return () => { alive.current = false; generation.current = version + 1; };
  }, [session, seniorId]);
  async function save(changes: Parameters<typeof vocareApi.manageAgentMemory>[2]) {
    const version = generation.current;
    if (writing.current === version) return;
    writing.current = version; setBusy(true); setNotice("");
    try {
      const result = await vocareApi.manageAgentMemory(session, seniorId, changes);
      if (result.committed !== true) throw new Error("Memory change was not confirmed");
      if (!isCurrent(version)) return;
      const deletionPaused = changes.delete && changes.pause_after_delete && result.pause_applied === true;
      setState(previous => {
        if (!previous) return previous;
        const paused = changes.enabled === false || deletionPaused;
        return { ...previous,
          ...(changes.delete ? { entries: previous.entries.filter(entry => entry.id !== changes.memory_id), total: Math.max(0, previous.total - 1), pending_count: 0 } : {}),
          ...(paused ? { enabled: false, pending_count: 0 } : changes.enabled === true ? { enabled: true } : {}),
        };
      });
      setEdit(null); setDeleting(null); setNotice(deletionPaused
        ? "已刪除並暫停保存。要重新保存時，請開啟「記住之後的對話」。"
        : changes.delete && changes.pause_after_delete ? "已刪除；暫停狀態尚未確認，請重新載入後核對。" : "已儲存。");
      await load(state?.offset ?? 0);
    } catch { if (isCurrent(version)) setNotice("未能確認儲存結果，請重新載入後核對；不會自動重送。"); }
    finally { if (writing.current === version) { writing.current = null; if (alive.current) setBusy(false); } }
  }
  return <div className="overlay" onMouseDown={onClose}><AccessibleDialog aria-label="VoCare 記得的事" className="dialog voice-dialog" onDismiss={onClose} onMouseDown={event => event.stopPropagation()}>
    <button className="dialog-close" onClick={onClose} aria-label="關閉"><X /></button><h2>VoCare 記得的事</h2>
    <p>這裡顯示這個長者帳號的對話記憶。對話會在背景整理，剛說過的內容可能還在等待處理。</p>
    <p className="agent-memory-sharing">身體和心情相關的記憶，你在授權設定開放「健康」的家人看得到整理後的摘要，看不到完整的對話。刪除那筆記憶，家人那邊也會一起刪除。</p>
    <p role="status" aria-live="polite">{notice}</p>
    <button disabled={busy} onClick={() => void load(state?.offset ?? 0)}>重新載入</button>
    {state && <>
      <label><input type="checkbox" checked={state.enabled} disabled={busy} onChange={event => void save({ enabled: event.target.checked })} />記住之後的對話</label>
      {!state.enabled && <p>目前暫停保存新的記憶與健康提及。開啟後只會整理之後的對話；相似內容仍可能再次被記住。</p>}
      <p>共 {state.total} 筆記憶，{state.pending_count} 輪對話等待整理。</p>
      {!state.entries.length && <p>目前還沒有整理好的記憶。</p>}
      <ul>{state.entries.map(entry => <li key={entry.id} style={{ marginBlock: "1rem" }}>
        {edit?.id === entry.id ? <label>修正內容<textarea aria-label="修正記憶內容" value={edit.content} maxLength={2000} onChange={event => setEdit({ ...edit, content: event.target.value })} />
          <button disabled={busy || !edit.content.trim()} onClick={() => void save({ memory_id: entry.id, expected_updated_at: edit.updated_at, content: edit.content })}>確認儲存</button>
          <button disabled={busy} onClick={() => setEdit(null)}>取消</button></label>
          : <><p>{entry.content}</p><small>{entry.status === "active" ? "目前有效" : entry.status === "expired" ? "已到期" : "已被更新"}</small>
            <p><small>{categories[entry.memory_category ?? ""] ?? "記憶"} · {sources[entry.source_kind ?? ""] ?? "既有紀錄（來源待核對）"}
              {entry.confirmation_status === "user_confirmed" ? " · 本人已確認" : entry.confirmation_status === "reported" ? " · 本人提及" : " · 尚待確認"}</small></p>
            <p><small>提及時間：{displayTime(entry.observed_at)}{entry.event_time && <> · 事件時間：{displayTime(entry.event_time)}</>}
              {entry.expires_at && <> · 有效至：{displayTime(entry.expires_at)}</>}</small></p>
            <details><summary>查看記憶來源</summary><p style={{ whiteSpace: "pre-wrap" }}>{userEvidence(entry.source_text)}</p></details>
            <button disabled={busy} onClick={() => setEdit(entry)}>修正</button>
            <button disabled={busy} onClick={() => { setPauseAfterDelete(true); setDeleting(entry.id); }}>刪除</button></>}
        {deleting === entry.id && <div><p>確定刪除這筆記憶？</p>
          <label><input type="checkbox" checked={pauseAfterDelete} disabled={busy} onChange={event => setPauseAfterDelete(event.target.checked)} />刪除後暫停保存</label>
          <p>勾選後，新的記憶與健康提及都會暫停保存，直到你重新開啟「記住之後的對話」。</p>
          {!pauseAfterDelete && <p>取消勾選後會維持目前的保存設定；已刪內容若換個說法，仍可能再次被記住。</p>}
          <button disabled={busy} onClick={() => void save({ memory_id: entry.id, expected_updated_at: entry.updated_at, delete: true, pause_after_delete: pauseAfterDelete })}>確定刪除</button>
          <button disabled={busy} onClick={() => setDeleting(null)}>保留</button></div>}
      </li>)}</ul>
      <button disabled={busy || state.offset === 0} onClick={() => void load(Math.max(0, state.offset - state.limit))}>上一頁</button>
      <button disabled={busy || state.offset + state.entries.length >= state.total} onClick={() => void load(state.offset + state.limit)}>下一頁</button>
    </>}
  </AccessibleDialog></div>;
}
