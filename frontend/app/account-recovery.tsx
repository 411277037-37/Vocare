"use client";
import { useRef, useState } from "react";
import { accountAction, expireSession } from "./auth-session";

type Link = { purpose: "verify_email" | "reset_password"; token: string };
export function readRecoveryLink(): Link | null {
  const query = new URL(window.location.href).searchParams;
  const verification = query.get("verify_email_token");
  const reset = query.get("reset_password_token");
  if (verification && !reset) return { purpose: "verify_email", token: verification };
  if (reset && !verification) return { purpose: "reset_password", token: reset };
  return null;
}
export function clearRecoveryLink() {
  const url = new URL(window.location.href);
  url.searchParams.delete("verify_email_token"); url.searchParams.delete("reset_password_token");
  window.history.replaceState(null, "", url.pathname + url.search + url.hash);
}

export function RecoveryForm({ link, onDone }: { link?: Link; onDone: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const lock = useRef(false);
  const reset = link?.purpose === "reset_password";
  const title = link ? reset ? "重設密碼" : "驗證 Email" : "忘記密碼";
  async function submit() {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError(""); setMessage("");
    try {
      if (!link) {
        const result = await accountAction("password-reset/request", { email });
        setMessage(result.message);
      } else {
        await accountAction(reset ? "password-reset/confirm" : "email-verification/confirm", reset ? { reset_token: link.token, new_password: password } : { token: link.token });
        clearRecoveryLink(); expireSession(); setPassword(""); setDone(true);
        setMessage(reset ? "密碼已重設，所有裝置已登出。請使用新密碼登入。" : "Email 驗證成功，現在可以登入。");
      }
    } catch (error) { setError(error instanceof Error ? error.message : "操作失敗，請稍後重試"); }
    finally { lock.current = false; setBusy(false); }
  }
  return <main className="auth-screen auth-login-screen"><section className="auth-card auth-login-card auth-recovery-card">
    <header className="auth-card-heading"><span className="auth-brand-logo" aria-hidden="true" /><p className="auth-brand-kicker">VoCare 帳號安全</p><h1>{title}</h1><p className="auth-card-subtitle">依照畫面指示完成帳號驗證，繼續使用安心陪伴服務。</p></header>
    {!done && <form className="auth-form" onSubmit={e => { e.preventDefault(); void submit(); }}>
      {!link && <label className="auth-field" htmlFor="recovery-email">Email<input id="recovery-email" type="email" required autoComplete="email" value={email} onChange={e => setEmail(e.target.value)} /></label>}
      {reset && <div className="auth-field"><label htmlFor="recovery-password">新密碼（10 至 128 字元）</label><div className="auth-password-control"><input id="recovery-password" type={visible ? "text" : "password"} required minLength={10} maxLength={128} autoComplete="new-password" value={password} onChange={e => setPassword(e.target.value)} /><button type="button" className="auth-password-toggle" aria-label={visible ? "隱藏密碼" : "顯示密碼"} onClick={() => setVisible(!visible)}>{visible ? "隱藏密碼" : "顯示密碼"}</button></div></div>}
      {link && !reset && <p className="auth-form-note">請確認要驗證這封信所屬的 Email。</p>}
      <button type="submit" className="auth-submit-button primary-wide" disabled={busy}>{busy ? "處理中…" : link ? "確認" : "寄送重設連結"}</button>
    </form>}
    {message && <p className="auth-feedback is-success" role="status">{message}</p>}{error && <p className="auth-feedback is-error" role="alert">{error}</p>}
    <button className="auth-return-button" disabled={busy} onClick={() => { clearRecoveryLink(); onDone(); }}>返回登入</button>
  </section></main>;
}
