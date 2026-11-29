"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, CircleAlert, Copy, QrCode, RefreshCw, ShieldCheck, Smartphone, Unlink, X } from "lucide-react";
import { createPortal } from "react-dom";
import { AccessibleDialog } from "./accessible-dialog";
import { qrMatrix, qrSvgPath } from "./qr-code";
import {
  VoCareApiError,
  vocareApi,
  type AppleHealthConfirmation,
  type AppleHealthHistory,
  type AppleHealthMetric,
  type AppleHealthPairing,
  type AppleHealthStatus,
  type AppleHealthSummary,
  type ApiSession,
} from "./vocare-api";

/**
 * Apple 健康 through an iPhone Shortcut. The web page never reads the iPhone: 「同步」 only fetches what VoCare's
 * backend has already received, and says so when nothing new arrived. Pairing uses a single-use QR from the backend.
 */

export const PAIR_FRAGMENT = "apple-health-pair";
const SHORTCUT_NAME = "VoCare Health Sync";
const METRIC_GROUPS: { label: string; metrics: AppleHealthMetric[]; copy: string }[] = [
  { label: "步數", metrics: ["steps"], copy: "今天走了多少步" },
  { label: "心率", metrics: ["heart_rate"], copy: "最近一次量到的心率" },
  { label: "睡眠", metrics: ["sleep_analysis"], copy: "昨晚睡了多久" },
  { label: "血壓", metrics: ["systolic_blood_pressure", "diastolic_blood_pressure"], copy: "收縮壓與舒張壓（同一次量測）" },
];

const taipeiDay = (offsetDays = 0) => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit" })
  .format(new Date(Date.now() + offsetDays * 86_400_000));

/** Sleep hours per night from Apple 健康 (date = the morning the night ended); nights without data are absent. */
export function appleNightlySleep(history: AppleHealthHistory | null | undefined): Record<string, number> {
  return Object.fromEntries((history?.days ?? []).filter((day) => day.sleep_hours != null).map((day) => [day.date, day.sleep_hours as number]));
}

/** Yesterday's step total from the summary's 7-day trend (real data only), for the hours after midnight. */
export function yesterdaySteps(summary: AppleHealthSummary | null | undefined): number | null {
  const yesterday = taipeiDay(-1);
  return summary?.metrics.steps.trend.find((day) => day.date === yesterday)?.value ?? null;
}

const clockFormat = new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit", hour12: false });
/** "23:10–06:40": the night's sleep from start to end. */
export const sleepSpan = (start: string | null, end: string | null) => start && end ? `${clockFormat.format(new Date(start))}–${clockFormat.format(new Date(end))}` : "";

const timeFormat = new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
export const formatHealthTime = (value: string | null | undefined) => value ? timeFormat.format(new Date(value)) : "—";

export function AppleHealthMark({ size = 40 }: { size?: number }) {
  return <span className="apple-health-mark" style={{ width: size, height: size }} aria-hidden="true">
    <svg viewBox="0 0 24 24"><path d="M12 20.4s-7.6-4.6-7.6-10.1A4.3 4.3 0 0 1 12 7.6a4.3 4.3 0 0 1 7.6 2.7c0 5.5-7.6 10.1-7.6 10.1Z" /></svg>
  </span>;
}

export function QrCodeImage({ value, label }: { value: string; label: string }) {
  const code = useMemo(() => { try { return qrSvgPath(qrMatrix(value)); } catch { return null; } }, [value]);
  if (!code) return <p role="alert" className="apple-health-error">配對網址太長，無法產生 QR Code，請縮短 PUBLIC_APP_URL。</p>;
  const { path, viewBox } = code;
  return <svg className="apple-health-qr" viewBox={viewBox} role="img" aria-label={label} shapeRendering="crispEdges">
    <rect width="100%" height="100%" fill="#fff" /><path d={path} fill="#1d1f21" />
  </svg>;
}

// ------------------------------------------------------------------------------------------------- data hook
export type AppleHealthLoadState = "idle" | "loading" | "ready" | "forbidden" | "error";
export type AppleHealthData = {
  state: AppleHealthLoadState;
  status: AppleHealthStatus | null;
  summary: AppleHealthSummary | null;
  /** The last 7 nights and days; null when not loaded (the summary still works without it). */
  history: AppleHealthHistory | null;
  /** Fetch VoCare's latest copy; resolves with what was loaded, or throws (the previous data stays). */
  refresh: () => Promise<{ status: AppleHealthStatus; summary: AppleHealthSummary }>;
};

/** `live`: also look again every minute and on returning to the window (the family view, where iPhone syncs arrive). */
export function useAppleHealth(session: ApiSession | null, seniorId: number, enabled: boolean, live = false): AppleHealthData {
  const [state, setState] = useState<AppleHealthLoadState>(enabled ? "loading" : "idle");
  const [status, setStatus] = useState<AppleHealthStatus | null>(null);
  const [summary, setSummary] = useState<AppleHealthSummary | null>(null);
  const [history, setHistory] = useState<AppleHealthHistory | null>(null);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const refresh = useCallback(async () => {
    if (!session) throw new Error("尚未登入");
    try {
      const [nextStatus, nextSummary, nextHistory] = await Promise.all([
        vocareApi.appleHealthStatus(session, seniorId), vocareApi.appleHealthSummary(session, seniorId),
        // The 7-night history feeds the trend charts; if it fails the rest still shows.
        vocareApi.appleHealthHistory(session, seniorId, 7).catch(() => null),
      ]);
      // An older backend or a proxy page is a failure, never an empty-looking summary.
      if (typeof nextStatus?.state !== "string" || !nextSummary?.metrics?.steps || !nextSummary.metrics.sleep
        || !nextSummary.metrics.heart_rate || !nextSummary.metrics.blood_pressure) throw new Error("Apple 健康回應格式不正確");
      if (alive.current) {
        setStatus(nextStatus); setSummary(nextSummary); setState("ready");
        setHistory(Array.isArray(nextHistory?.days) ? nextHistory : null);
      }
      return { status: nextStatus, summary: nextSummary };
    } catch (error) {
      if (alive.current && error instanceof VoCareApiError && error.status === 403) setState("forbidden");
      else if (alive.current) setState((current) => current === "ready" ? "ready" : "error");
      throw error;
    }
  }, [session, seniorId]);
  useEffect(() => {
    if (!enabled || !session) return;
    void refresh().catch(() => undefined);
    if (!live) return;
    // A Shortcut run on the iPhone shows up by itself: look again every minute while visible, and on return.
    const look = () => { if (document.visibilityState === "visible") void refresh().catch(() => undefined); };
    const timer = window.setInterval(look, 60_000);
    window.addEventListener("focus", look);
    document.addEventListener("visibilitychange", look);
    return () => { window.clearInterval(timer); window.removeEventListener("focus", look); document.removeEventListener("visibilitychange", look); };
  }, [enabled, session, refresh, live]);
  return { state, status, summary, history, refresh };
}

// --------------------------------------------------------------------------------------------- pairing dialog
export function AppleHealthPairDialog({ session, seniorId, onClose, onConnected }: {
  session: ApiSession; seniorId: number; onClose: () => void; onConnected: () => void;
}) {
  const [pairing, setPairing] = useState<AppleHealthPairing | null>(null);
  const [phase, setPhase] = useState<"creating" | "waiting" | "expired" | "confirmed" | "error">("creating");
  const [error, setError] = useState("");
  const [deviceName, setDeviceName] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const generation = useRef(0);

  const request = useCallback((onResult: (created: AppleHealthPairing | null, failure?: unknown) => void) => {
    const ticket = ++generation.current;
    vocareApi.createAppleHealthPairing(session, seniorId)
      .then((created) => { if (ticket === generation.current) onResult(created); })
      .catch((failure: unknown) => { if (ticket === generation.current) onResult(null, failure); });
    return ticket;
  }, [session, seniorId]);
  const applyResult = useCallback((created: AppleHealthPairing | null, failure?: unknown) => {
    if (created) { setPairing(created); setPhase("waiting"); setNow(Date.now()); return; }
    setPhase("error");
    // Say what actually failed: the grant, a backend that predates this feature, or the backend's own reason.
    const status = failure instanceof VoCareApiError ? failure.status : 0;
    setError(status === 403
      ? "長者尚未開啟「Apple 健康資料」分享，無法產生配對 QR Code。請長者在「設定與隱私 → 家人與分享」開啟。"
      : status === 404 || status === 405
        ? "VoCare 後端還沒有 Apple 健康配對服務（HTTP " + status + "）。請套用資料庫更新並重新啟動後端。"
        : failure instanceof VoCareApiError && failure.message && !/^後端回應 \d+$/.test(failure.message)
          ? `${failure.message}（HTTP ${status}）`
          : status ? `暫時無法產生配對 QR Code（HTTP ${status}），請稍後再試。` : "連不到 VoCare 後端，請確認後端已啟動。");
  }, []);
  // 重新產生: a new single-use QR (the backend expires the previous unused one).
  const create = () => { setPhase("creating"); setError(""); request(applyResult); };

  useEffect(() => {
    const ticket = request(applyResult);
    const counter = generation;
    // A closed dialog ignores a late answer.
    return () => { if (counter.current === ticket) counter.current++; };
  }, [request, applyResult]);

  // Countdown and confirmation polling while the QR is on screen.
  useEffect(() => {
    if (phase !== "waiting" || !pairing) return;
    const tick = window.setInterval(() => setNow(Date.now()), 1000);
    const poll = window.setInterval(() => {
      void vocareApi.appleHealthPairingStatus(session, pairing.pairing_id).then((result) => {
        if (result.status === "confirmed") { setDeviceName(result.connection?.device_name ?? "iPhone"); setPhase("confirmed"); onConnected(); }
        else if (result.status === "expired") setPhase("expired");
      }).catch(() => undefined);
    }, 3000);
    return () => { window.clearInterval(tick); window.clearInterval(poll); };
  }, [phase, pairing, session, onConnected]);

  const remaining = pairing ? Math.max(0, Math.round((new Date(pairing.expires_at).getTime() - now) / 1000)) : 0;
  const expired = phase === "expired" || (phase === "waiting" && remaining === 0);
  const localOnly = pairing ? /\/\/(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\])(:|\/)/.test(pairing.activation_url) : false;
  const server = pairing ? new URL(pairing.activation_url).origin : "";

  return createPortal(<div className="apple-health-backdrop">
    <AccessibleDialog className="apple-health-dialog" aria-labelledby="apple-health-pair-title" onDismiss={onClose}>
      <header className="apple-health-dialog-head">
        <AppleHealthMark size={44} />
        <div><h2 id="apple-health-pair-title">連結 Apple 健康</h2><p>連結 iPhone 與 Apple Watch 的健康資料</p></div>
        <button type="button" className="apple-health-icon-button" aria-label="關閉" onClick={onClose}><X aria-hidden="true" /></button>
      </header>
      {phase === "confirmed" ? <div className="apple-health-done" role="status">
        <span><Check aria-hidden="true" /></span>
        <h3>已連結 {deviceName}</h3>
        <p>捷徑接著會讀取健康資料；第一次請在 iPhone 允許讀取。上傳後這裡會自動更新，也可以按「同步健康資料」。</p>
        <button type="button" className="apple-health-primary" onClick={onClose}>完成</button>
      </div> : <div className="apple-health-pair-body">
        <div className="apple-health-qr-box">
          {phase === "creating" ? <p role="status">正在產生配對 QR Code…</p>
            : phase === "error" ? <p role="alert" className="apple-health-error">{error}</p>
            : pairing && !expired ? <>
              {/* Opens the installed Shortcut with this pairing's link: nothing to type on the phone. */}
              <QrCodeImage value={pairing.shortcut_run_url} label="Apple 健康配對 QR Code，請用 iPhone 相機掃描" />
              <p className="apple-health-code-label">或在捷徑輸入配對碼</p>
              <p className="apple-health-code" aria-label={`配對碼 ${pairing.pairing_code.split("").join(" ")}`}>{pairing.pairing_code}</p>
            </>
            : <p role="status">QR Code 已過期，請重新產生。</p>}
          {phase === "waiting" && !expired && <p className="apple-health-countdown" role="timer" aria-live="off">剩餘 {Math.floor(remaining / 60)}:{String(remaining % 60).padStart(2, "0")}</p>}
          {(expired || phase === "error") && <button type="button" className="apple-health-secondary" onClick={create}><RefreshCw aria-hidden="true" />重新產生 QR Code</button>}
        </div>
        <ol className="apple-health-steps">
          <li><strong>安裝「{SHORTCUT_NAME}」捷徑（只要一次）</strong>
            {pairing?.shortcut_install_url
              ? <span className="apple-health-install"><QrCodeImage value={pairing.shortcut_install_url} label="安裝 VoCare Health Sync 捷徑的 QR Code" /><span>用 iPhone 相機掃描這個 QR Code，按「加入捷徑」。</span></span>
              : <span>請向 VoCare 管理者索取捷徑安裝連結；安裝過就不用再裝。</span>}</li>
          <li><strong>用 iPhone 相機掃描左邊的 QR Code</strong><span>會打開捷徑並自動帶入配對碼；掃描不了時，執行捷徑並輸入配對碼。</span></li>
          <li><strong>允許讀取健康資料</strong><span>第一次執行時 iPhone 會詢問，請允許「步數」等項目。之後每次執行捷徑就會同步。</span></li>
        </ol>
        {phase === "waiting" && !expired && <p className="apple-health-waiting" role="status"><span className="apple-health-pulse" aria-hidden="true" />等待 iPhone 完成配對…</p>}
        {pairing && phase === "waiting" && !expired && !localOnly && <details className="apple-health-help">
          <summary>iPhone 打不開？</summary>
          <ol>
            <li>iPhone 要連到和這台電腦<strong>相同的 Wi-Fi</strong>（不能用行動網路，也不能是訪客網路或開了「AP 隔離」的網路）。</li>
            <li>在 iPhone 的 Safari 輸入 <code>{server}/health</code>，看到 <code>{'{"status":"ok"'}</code> 開頭的文字就代表連得到。</li>
            <li>相機沒有反應時，先確認已安裝「{SHORTCUT_NAME}」捷徑，再到「捷徑」App 執行它並輸入配對碼。</li>
          </ol>
          <p>區域網路 HTTP 只供開發測試；正式使用請改用 HTTPS 網址。</p>
        </details>}
        {localOnly && <p className="apple-health-note"><CircleAlert aria-hidden="true" />這個 QR Code 指向本機位址，iPhone 打不開。請把後端的 APP_PUBLIC_URL 設成這台電腦在區網（開發測試）或 HTTPS（正式）的網址後重新產生。</p>}
      </div>}
    </AccessibleDialog>
  </div>, document.body);
}

// ------------------------------------------------------------------------------------------------ sync button
// `retry` only where pressing again can help (VoCare could not be reached); an iPhone-side failure needs the Shortcut.
type SyncNotice = { tone: "success" | "info" | "error"; text: string; retry?: boolean } | null;

/** 「同步健康資料」beside 新增用藥: pairs when not connected, otherwise fetches the backend's latest copy. */
export function AppleHealthSyncButton({ session, seniorId, health }: { session: ApiSession; seniorId: number; health: AppleHealthData }) {
  const [syncing, setSyncing] = useState(false);
  const [notice, setNotice] = useState<SyncNotice>(null);
  const [dialog, setDialog] = useState<"pair" | "forbidden" | null>(null);
  const { refresh } = health;
  // A success note goes away by itself; one that asks for something (run the Shortcut, retry) stays until closed.
  useEffect(() => {
    if (notice?.tone !== "success") return;
    const timer = window.setTimeout(() => setNotice(null), 6000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  async function sync() {
    if (syncing) return;
    setNotice(null);
    if (health.state === "forbidden") { setDialog("forbidden"); return; }
    if (health.status?.state !== "connected") { setDialog("pair"); return; }
    const before = health.status.connection?.last_synced_at ?? null;
    setSyncing(true);
    try {
      const { status } = await refresh();
      if (status.state !== "connected") { setNotice({ tone: "info", text: "裝置已解除連結，請重新連結 Apple 健康。" }); return; }
      const after = status.connection?.last_synced_at ?? null;
      if (status.last_sync?.status === "failed" && new Date(status.last_sync.created_at).getTime() > (before ? new Date(before).getTime() : 0)) {
        setNotice({ tone: "error", text: `iPhone 最近一次上傳沒有成功（${formatHealthTime(status.last_sync.created_at)}）${status.last_sync.error ? `，原因：${status.last_sync.error}` : ""}。網站上的資料沒有變動，請在 iPhone 再執行一次「${SHORTCUT_NAME}」捷徑。` });
      } else if (status.last_sync && status.last_sync.imported === 0 && status.last_sync.duplicates === 0 && after && after !== before) {
        // Connected and authorised, but the Shortcut sent no samples: nothing new to show, and it needs fixing on the phone.
        setNotice({ tone: "info", text: `iPhone 有連上（${formatHealthTime(after)}），但沒有送來任何健康樣本${status.last_sync.error ? `：${status.last_sync.error.replace(/^沒有收到樣本：/, "收到 ")}` : ""}。請確認 iPhone 已允許捷徑讀取步數，且「尋找健康樣本」有找到資料。` });
      } else if (!after || after === before) {
        setNotice({ tone: "info", text: `已取得最新紀錄。iPhone 還沒有上傳新資料，請在 iPhone 執行「${SHORTCUT_NAME}」捷徑。${after ? `最後同步 ${formatHealthTime(after)}` : ""}` });
      } else {
        setNotice({ tone: "success", text: `已更新 Apple 健康資料・最後同步 ${formatHealthTime(after)}` });
      }
    } catch (failure) {
      if (failure instanceof VoCareApiError && failure.status === 403) { setDialog("forbidden"); return; }
      setNotice({ tone: "error", text: "同步失敗，已保留原有資料。", retry: true });
    } finally {
      setSyncing(false);
    }
  }

  const onConnected = useCallback(() => { void refresh().catch(() => undefined); }, [refresh]);
  return <>
    <button type="button" className={`family-health-sync${syncing ? " is-syncing" : ""}`} onClick={() => void sync()} disabled={syncing} aria-describedby={notice ? "apple-health-sync-notice" : undefined}>
      <RefreshCw aria-hidden="true" />{syncing ? "同步中…" : "同步健康資料"}
    </button>
    {notice && <p id="apple-health-sync-notice" className={`apple-health-sync-notice is-${notice.tone}`} role={notice.tone === "error" ? "alert" : "status"}>
      {notice.tone === "success" ? <Check aria-hidden="true" /> : <CircleAlert aria-hidden="true" />}
      <span>{notice.text}</span>
      {notice.retry && <button type="button" onClick={() => void sync()}>重新同步</button>}
      <button type="button" className="apple-health-notice-close" aria-label="關閉提示" onClick={() => setNotice(null)}><X aria-hidden="true" /></button>
    </p>}
    {dialog === "pair" && <AppleHealthPairDialog session={session} seniorId={seniorId} onClose={() => setDialog(null)} onConnected={onConnected} />}
    {dialog === "forbidden" && createPortal(<div className="apple-health-backdrop">
      <AccessibleDialog className="apple-health-dialog is-small" aria-labelledby="apple-health-forbidden-title" onDismiss={() => setDialog(null)}>
        <header className="apple-health-dialog-head">
          <AppleHealthMark size={44} />
          <div><h2 id="apple-health-forbidden-title">尚未分享 Apple 健康資料</h2><p>健康資料由長者本人決定是否分享</p></div>
          <button type="button" className="apple-health-icon-button" aria-label="關閉" onClick={() => setDialog(null)}><X aria-hidden="true" /></button>
        </header>
        <p className="apple-health-text">Apple 健康資料需要長者另外開啟分享。請長者到「設定與隱私 → 家人與分享」，為你開啟「Apple 健康資料」。</p>
        <button type="button" className="apple-health-primary" onClick={() => setDialog(null)}>知道了</button>
      </AccessibleDialog>
    </div>, document.body)}
  </>;
}

// ------------------------------------------------------------------------------------- iPhone pairing page
export function readPairToken(hash: string) {
  const match = new RegExp(`(?:^#|&)${PAIR_FRAGMENT}=([A-Za-z0-9_-]{20,200})`).exec(hash);
  return match ? match[1] : null;
}

export function AppleHealthPairPage({ session, token, onDone }: { session: ApiSession; token: string; onDone: () => void }) {
  const [selected, setSelected] = useState<string[]>(METRIC_GROUPS.map((group) => group.label));
  const [companion, setCompanion] = useState(false);
  const [deviceName, setDeviceName] = useState("iPhone");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<AppleHealthConfirmation | null>(null);
  const [copied, setCopied] = useState("");

  async function confirm() {
    if (saving) return;
    const metrics = METRIC_GROUPS.filter((group) => selected.includes(group.label)).flatMap((group) => group.metrics);
    if (!metrics.length) { setError("請至少選一項要分享的健康資料。"); return; }
    setSaving(true); setError("");
    try {
      setResult(await vocareApi.confirmAppleHealthPairing(session, { pairing_token: token, device_name: deviceName.trim() || "iPhone", metrics, companion_summary: companion }));
    } catch (failure) {
      const status = failure instanceof VoCareApiError ? failure.status : 0;
      setError(status === 410 ? "這個 QR Code 已過期，請回到電腦重新產生。"
        : status === 409 ? "這個 QR Code 已經使用過，請回到電腦重新產生。"
          : status === 404 ? "這個 QR Code 無效，請回到電腦重新產生。"
            : status === 403 ? "這個 QR Code 是給另一位長者的，請確認登入的是長者本人帳號。"
              : "配對沒有完成，請再試一次。");
    } finally { setSaving(false); }
  }

  async function copy(text: string, label: string) {
    try { await navigator.clipboard.writeText(text); setCopied(label); } catch { setCopied(""); }
  }

  if (session.role !== "senior") return <main className="apple-health-pair-page"><section className="apple-health-card">
    <AppleHealthMark size={56} /><h1>請用長者本人的帳號</h1>
    <p>Apple 健康資料只能由長者本人在自己的 iPhone 上授權。請登出後，用長者帳號重新掃描 QR Code。</p>
    <button type="button" className="apple-health-secondary" onClick={onDone}>回到 VoCare</button>
  </section></main>;

  return <main className="apple-health-pair-page">
    <section className="apple-health-card" aria-labelledby="apple-health-pair-page-title">
      <AppleHealthMark size={56} />
      <h1 id="apple-health-pair-page-title">{result ? "已連結這支 iPhone" : "連結 Apple 健康"}</h1>
      {!result ? <>
        <p>讓 VoCare 顯示你在 Apple 健康的步數、心率、睡眠與血壓。VoCare 只會收到你勾選的項目；家人要在你另外開啟「Apple 健康資料」分享後才看得到。</p>
        <fieldset className="apple-health-choices">
          <legend>要分享的資料</legend>
          {METRIC_GROUPS.map((group) => <label key={group.label}>
            <input type="checkbox" checked={selected.includes(group.label)} onChange={(event) => setSelected((current) => event.target.checked ? [...current, group.label] : current.filter((item) => item !== group.label))} />
            <span><strong>{group.label}</strong><small>{group.copy}</small></span>
          </label>)}
        </fieldset>
        <label className="apple-health-choice-single">
          <input type="checkbox" checked={companion} onChange={(event) => setCompanion(event.target.checked)} />
          <span><strong>讓 VoCare 聊天時參考摘要</strong><small>只用今日步數、昨晚睡眠與最近量測的摘要來關心你；不傳原始資料、不做診斷、不會更改用藥。</small></span>
        </label>
        <label className="apple-health-field"><span>這支 iPhone 的名稱</span><input value={deviceName} maxLength={80} onChange={(event) => setDeviceName(event.target.value)} /></label>
        {error && <p className="apple-health-error" role="alert">{error}</p>}
        <button type="button" className="apple-health-primary" disabled={saving} onClick={() => void confirm()}><ShieldCheck aria-hidden="true" />{saving ? "確認中…" : "同意並連結"}</button>
        <button type="button" className="apple-health-text-button" onClick={onDone}>取消</button>
      </> : <>
        <p>接著設定「{SHORTCUT_NAME}」捷徑。第一次執行時，iPhone 會詢問是否允許捷徑讀取健康資料，請只開啟你剛才勾選的項目。</p>
        <div className="apple-health-secret">
          <span>同步憑證（只顯示這一次，請直接貼到捷徑裡，不要傳給別人）</span>
          <code>{result.sync_token}</code>
          <button type="button" className="apple-health-secondary" onClick={() => void copy(result.sync_token, "token")}><Copy aria-hidden="true" />{copied === "token" ? "已複製憑證" : "複製同步憑證"}</button>
        </div>
        <div className="apple-health-secret">
          <span>同步網址</span>
          <code>{result.sync_url}</code>
          <button type="button" className="apple-health-secondary" onClick={() => void copy(result.sync_url, "url")}><Copy aria-hidden="true" />{copied === "url" ? "已複製網址" : "複製同步網址"}</button>
        </div>
        <ShortcutSteps />
        <button type="button" className="apple-health-primary" onClick={onDone}>完成，回到 VoCare</button>
      </>}
    </section>
  </main>;
}

export function ShortcutSteps() {
  return <details className="apple-health-shortcut" open>
    <summary>之後怎麼同步</summary>
    <ol>
      <li>安裝「{SHORTCUT_NAME}」捷徑（只要一次，向 VoCare 管理者索取安裝連結）。</li>
      <li>以後請用電腦配對視窗上的 QR Code 或配對碼連結，不需要手動設定網址或憑證。</li>
      <li>第一次執行捷徑時允許讀取健康資料；之後每次執行就會同步。</li>
    </ol>
  </details>;
}

// -------------------------------------------------------------------------------- senior management (settings)
export function AppleHealthSettings({ session, seniorId }: { session: ApiSession; seniorId: number }) {
  const health = useAppleHealth(session, seniorId, true);
  const [dialog, setDialog] = useState<"pair" | "unlink" | "delete" | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const { status, refresh } = health;
  const connected = status?.state === "connected";

  async function disconnect(deleteData: boolean) {
    setBusy(true); setMessage("");
    try {
      const result = await vocareApi.disconnectAppleHealth(session, seniorId, deleteData);
      setMessage(deleteData ? `已解除連結並刪除 ${result.deleted_measurements} 筆 Apple 健康資料。` : "已解除連結，同步憑證已失效。");
      setDialog(null);
      await refresh().catch(() => undefined);
    } catch { setMessage("操作沒有完成，請再試一次。"); } finally { setBusy(false); }
  }
  const onConnected = useCallback(() => { void refresh().catch(() => undefined); }, [refresh]);

  return <section className="settings-content-card apple-health-settings" aria-labelledby="apple-health-settings-title">
    <div className="apple-health-settings-head">
      <AppleHealthMark size={44} />
      <div><h3 id="apple-health-settings-title">Apple 健康</h3><p>連結 iPhone 與 Apple Watch 的健康資料</p></div>
    </div>
    {health.state === "loading" ? <p role="status">正在取得連結狀態…</p>
      : health.state === "error" && !status ? <p role="status">暫時無法取得 Apple 健康連結狀態。</p>
      : connected && status?.connection ? <dl className="apple-health-facts">
        <div><dt>已連結</dt><dd><Smartphone aria-hidden="true" />{status.connection.device_name}</dd></div>
        <div><dt>最後同步</dt><dd>{status.connection.last_synced_at ? formatHealthTime(status.connection.last_synced_at) : "尚未收到資料"}</dd></div>
        <div><dt>分享項目</dt><dd>{METRIC_GROUPS.filter((group) => group.metrics.every((metric) => status.connection?.scopes.metrics.includes(metric))).map((group) => group.label).join("、") || "—"}</dd></div>
        <div><dt>聊天參考摘要</dt><dd>{status.connection.scopes.companion_summary ? "已同意" : "未同意"}</dd></div>
        {status.last_sync && <div><dt>最近一次同步</dt><dd>{status.last_sync.status === "success" ? "成功" : status.last_sync.status === "partial" ? `部分完成（${status.last_sync.rejected} 筆未匯入）` : "失敗"}・{formatHealthTime(status.last_sync.created_at)}</dd></div>}
        {status.connection.unavailable_metrics.length > 0 && <div><dt>iPhone 未提供</dt><dd>{METRIC_GROUPS.filter((group) => group.metrics.some((metric) => status.connection?.unavailable_metrics.includes(metric))).map((group) => group.label).join("、")}（未授權或此 iPhone 不支援）</dd></div>}
      </dl>
      : <p className="apple-health-text">{status?.state === "revoked" ? "這支 iPhone 已解除連結；先前同步的資料仍保留，可以在下方刪除。" : "尚未連結。連結後，VoCare 會顯示你在 Apple 健康的步數、心率、睡眠與血壓。"}</p>}
    <div className="apple-health-actions">
      <button type="button" className="apple-health-primary" onClick={() => setDialog("pair")}><QrCode aria-hidden="true" />{connected ? "換一支 iPhone 連結" : "連結 Apple 健康"}</button>
      {connected && <button type="button" className="apple-health-secondary" disabled={busy} onClick={() => setDialog("unlink")}><Unlink aria-hidden="true" />解除連結</button>}
      {status && status.state !== "not_connected" && <button type="button" className="apple-health-danger" disabled={busy} onClick={() => setDialog("delete")}>刪除 Apple 健康資料</button>}
    </div>
    <p className="apple-health-settings-note">家人要在「家人與分享」另外開啟「Apple 健康資料」才看得到。解除連結後，也可以到 iPhone「設定 → 健康 → 資料取用權限與裝置 → 捷徑」關閉讀取權限（名稱依 iOS 版本可能略有不同）。</p>
    <p className="settings-save-message" role="status" aria-live="polite">{message}</p>
    {dialog === "pair" && <AppleHealthPairDialog session={session} seniorId={seniorId} onClose={() => setDialog(null)} onConnected={onConnected} />}
    {(dialog === "unlink" || dialog === "delete") && createPortal(<div className="apple-health-backdrop">
      <AccessibleDialog className="apple-health-dialog is-small" aria-labelledby="apple-health-confirm-title" onDismiss={() => !busy && setDialog(null)}>
        <header className="apple-health-dialog-head">
          <AppleHealthMark size={44} />
          <div><h2 id="apple-health-confirm-title">{dialog === "unlink" ? "解除 Apple 健康連結？" : "刪除 Apple 健康資料？"}</h2>
            <p>{dialog === "unlink" ? "同步憑證會立刻失效，iPhone 捷徑之後無法再上傳。已同步的資料會保留。" : "會解除連結並永久刪除 VoCare 收到的所有 Apple 健康資料與同步紀錄，無法復原。"}</p></div>
        </header>
        <div className="apple-health-actions">
          <button type="button" className={dialog === "delete" ? "apple-health-danger is-solid" : "apple-health-primary"} disabled={busy} onClick={() => void disconnect(dialog === "delete")}>{busy ? "處理中…" : dialog === "unlink" ? "解除連結" : "永久刪除"}</button>
          <button type="button" className="apple-health-secondary" disabled={busy} onClick={() => setDialog(null)}>取消</button>
        </div>
      </AccessibleDialog>
    </div>, document.body)}
  </section>;
}
