"use client";
import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { enterDemo, expireSession, getAuth, getServerAuth, loginAccount, logoutAccount, recoverSession, registerAccount, subscribeAuth, type LoginSession } from "./auth-session";
import { RecoveryForm, readRecoveryLink } from "./account-recovery";
import { accountAction } from "./auth-session";
import { vocareApi } from "./vocare-api";
import { ProfileAvatar, ProfileAvatarEditor } from "./profile-avatar";
import { useTaipeiGreeting } from "./taipei-greeting";
import { UiSoundPreference } from "./ui-sound-preference";
import { clearUiSoundIdentity, configureUiSounds } from "./ui-sounds";

export function AuthGate({ children }: { children: (session: LoginSession, seniorId: number, familyId: number, seniorName: string, familyName: string) => ReactNode }) {
  const session = useSyncExternalStore(subscribeAuth, getAuth, getServerAuth);
  const [recovery, setRecovery] = useState<ReturnType<typeof readRecoveryLink>>(null);
  const [loading, setLoading] = useState(true);
  const [demo, setDemo] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    const link = readRecoveryLink();
    if (link) { expireSession(); void Promise.resolve().then(() => { if (active) { setRecovery(link); setLoading(false); } }); return () => { active = false; }; }
    const base = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "") ?? "/api/v1";
    void fetch(`${base}/auth/config`, { cache: "no-store" }).then(r => r.ok ? r.json() : { demo_mode: false }).then(data => { if (active) setDemo((data as { demo_mode: boolean }).demo_mode === true); }).catch(() => undefined);
    void recoverSession().catch(() => undefined).finally(() => { if (active) setLoading(false); });
    const restore = (event: PageTransitionEvent) => { if (event.persisted) { expireSession(); void recoverSession().catch(() => undefined); } };
    window.addEventListener("pageshow", restore);
    return () => { active = false; window.removeEventListener("pageshow", restore); };
  }, []);
  if (recovery) return <RecoveryForm link={recovery} onDone={() => setRecovery(null)} />;
  if (loading) return <main className="auth-screen auth-login-screen"><p className="auth-loading-status" role="status">正在確認登入狀態…</p></main>;
  if (!session) return <LoginForm demo={demo} externalError={error} />;
  return <AccountWorkspace key={session.accountId} session={session} demo={demo} onError={setError}>{children}</AccountWorkspace>;
}

export function LoginForm({ demo, externalError = "" }: { demo: boolean; externalError?: string }) {
  const [forgot, setForgot] = useState(false);
  const [sent, setSent] = useState(false);
  const [notice, setNotice] = useState("");
  const [register, setRegister] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<"senior" | "family">("senior");
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(externalError);
  const lock = useRef(false);
  async function submit(action: () => Promise<unknown>) {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError("");
    try { await action(); setPassword(""); }
    catch (error) { setError(error instanceof Error ? error.message : "登入失敗"); }
    finally { lock.current = false; setBusy(false); }
  }
  if (forgot) return <RecoveryForm onDone={() => setForgot(false)} />;
  return <main className="auth-screen auth-login-screen"><section className={"auth-card auth-login-card" + (register ? " is-register" : "")}>
    <header className="auth-card-heading">
      <span className="auth-brand-logo" aria-hidden="true" />
      <p className="auth-brand-kicker">VoCare 智慧陪伴</p>
      <h1>{register ? "建立帳號" : "歡迎來到 VoCare"}</h1>
      <p className="auth-card-subtitle">{register ? "建立專屬帳號，開始安心的陪伴與照護。" : "智慧陪伴，讓每一份關心都更靠近。"}</p>
    </header>
    <form className="auth-form" onSubmit={e => { e.preventDefault(); void submit(() => register ? registerAccount({ name, email, password, role }).then(result => { setSent(true); setNotice(result.message); }) : loginAccount(email, password)); }}>
      {register && <><label className="auth-field" htmlFor="auth-name">姓名<input id="auth-name" required maxLength={80} value={name} onChange={e => setName(e.target.value)} /></label><label className="auth-field" htmlFor="auth-role">註冊身分<select id="auth-role" value={role} onChange={e => setRole(e.target.value as "senior" | "family")}><option value="senior">長者</option><option value="family">家屬</option></select></label></>}
      <label className="auth-field" htmlFor="auth-email">Email<input id="auth-email" required type="email" autoComplete="username" value={email} onChange={e => setEmail(e.target.value)} /></label>
      <div className="auth-field"><label htmlFor="auth-password">密碼</label><div className="auth-password-control"><input id="auth-password" required type={visible ? "text" : "password"} minLength={register ? 10 : 1} maxLength={128} autoComplete={register ? "new-password" : "current-password"} value={password} onChange={e => setPassword(e.target.value)} /><button type="button" className="auth-password-toggle" aria-label={visible ? "隱藏密碼" : "顯示密碼"} onClick={() => setVisible(!visible)}>{visible ? "隱藏密碼" : "顯示密碼"}</button></div></div>
      {register && <p className="auth-form-note">密碼需 10–128 字元。Email 尚未驗證；家屬需接受長者邀請並獲授權。</p>}
      {error && <p className="auth-feedback is-error" role="alert">{error}</p>}
      <button className="auth-submit-button primary-wide" disabled={busy}>{busy ? "處理中…" : register ? "註冊" : "登入"}</button>
    </form>
    {notice && <p className="auth-feedback is-success" role="status">{notice}</p>}
    <div className="auth-secondary-actions">
      {sent && <button className="auth-text-button" disabled={busy} onClick={() => void submit(async () => { const result = await accountAction("email-verification/request", { email }); setNotice(result.message); })}>重新寄送驗證信</button>}
      <button className="auth-text-button" disabled={busy} onClick={() => setForgot(true)}>忘記密碼</button>
      <button className="auth-text-button" disabled={busy} onClick={() => void submit(async () => { const result = await accountAction("email-verification/request", { email }); setNotice(result.message); })}>寄送 Email 驗證信</button>
      <button className="auth-text-button is-emphasized" disabled={busy} onClick={() => { setRegister(!register); setError(""); }}>{register ? "已有帳號，登入" : "建立長者／家屬帳號"}</button>
    </div>
    {demo && <section className="demo-login" aria-labelledby="demo-login-title"><div><p className="auth-brand-kicker">DEMO</p><h2 id="demo-login-title">展示模式</h2></div><p>快速體驗介面，不會使用正式照護資料。</p><div className="demo-login-actions"><button className="auth-demo-button" disabled={busy} onClick={() => void submit(() => enterDemo("senior"))}>進入展示模式：長者</button><button className="auth-demo-button" disabled={busy} onClick={() => void submit(() => enterDemo("family"))}>進入展示模式：家屬</button></div></section>}
  </section></main>;
}

function AccountWorkspace({ session, demo, children, onError }: { session: LoginSession; demo: boolean; children: (session: LoginSession, seniorId: number, familyId: number, seniorName: string, familyName: string) => ReactNode; onError: (message: string) => void }) {
  const greeting = useTaipeiGreeting();
  useEffect(() => {
    configureUiSounds(session);
    return () => clearUiSoundIdentity(session);
  }, [session]);
  const [seniors, setSeniors] = useState<{ id: number; name: string }[]>([]);
  const [family, setFamily] = useState<{ id: number; name: string }[]>([]);
  const [selected, setSelected] = useState(session.role === "senior" ? session.profileId : 0);
  const [familyId, setFamilyId] = useState(session.role === "family" ? session.profileId : 0);
  const [familyLoadError, setFamilyLoadError] = useState(false);
  const [familyLoaded, setFamilyLoaded] = useState(session.role === "family");
  const [invite, setInvite] = useState("");
  const [newCode, setNewCode] = useState<{invitation_code: string; expires_at: string} | null>(null);
  const actionGeneration = useRef(0);
  useEffect(() => { const generationRef = actionGeneration; ++generationRef.current; return () => { ++generationRef.current; }; }, [session.accountId, selected]);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false);
  const lock = useRef(false);
  const selectedSeniorName = seniors.find(row => row.id === selected)?.name ?? (session.role === "senior" && selected === session.profileId ? session.name : "長者");
  const selectedFamilyName = family.find(row => row.id === familyId)?.name ?? (session.role === "family" && familyId === session.profileId ? session.name : "家人");
  useEffect(() => {
    let active = true;
    vocareApi.accessibleSeniors(session).then(rows => { if (active) { setSeniors(rows); setSelected(value => rows.some(r => r.id === value) ? value : rows[0]?.id ?? 0); } }).catch(() => { if (active) { setSeniors([]); setSelected(0); setError("無法載入可存取的長者，請重試"); } });
    return () => { active = false; };
  }, [session, reload]);
  useEffect(() => {
    let active = true;
    if (session.role === "senior" && selected) void vocareApi.familyMembers(session, selected).then(rows => { if (active) { setFamilyLoadError(false); setFamily(rows); setFamilyId(value => rows.some(r => r.id === value) ? value : rows[0]?.id ?? 0); } }).catch(() => { if (active) { setFamilyLoadError(true); setFamily([]); setFamilyId(0); } }).finally(() => { if (active) setFamilyLoaded(true); });
    return () => { active = false; };
  }, [session, selected, reload]);
  async function action(work: () => Promise<void>) {
    if (lock.current) return;
    lock.current = true; setBusy(true); setError("");
    const epoch = actionGeneration.current;
    try { await work(); } catch { if (epoch === actionGeneration.current) { const message = "暫時無法完成操作，請稍後再試。"; setError(message); onError(message); } }
    finally { lock.current = false; if (epoch === actionGeneration.current) setBusy(false); }
  }
  const accountActions = <>
    <button disabled={busy} onClick={() => void action(() => logoutAccount())}>登出</button>
    <button disabled={busy} onClick={() => void action(() => logoutAccount(true))}>登出所有裝置</button>
    {demo && session.isDemo && <button disabled={busy} onClick={() => void action(async () => { await logoutAccount(); await enterDemo(session.role === "senior" ? "family" : "senior"); })}>切換展示身分</button>}
  </>;
  const invitationSettings = <details className="account-invitation-settings"><summary>家屬邀請與綁定</summary>{session.role === "senior" ? <><button disabled={busy} onClick={() => void action(async () => { const epoch = actionGeneration.current; const result = await vocareApi.createInvitation(session, selected); if (epoch === actionGeneration.current) setNewCode(result); })}>建立一小時有效的一次性邀請碼</button>{newCode && <p role="status">邀請碼：{newCode.invitation_code}・有效期限：{new Date(newCode.expires_at).toLocaleString("zh-TW", {timeZone:"Asia/Taipei"})}（台北時間）</p>}<button onClick={() => setReload(n => n + 1)}>重新載入綁定家屬</button><p>家屬接受後，請在既有設定與隱私頁逐項授權。</p></> : <form onSubmit={e => { e.preventDefault(); void action(async () => { await vocareApi.acceptInvitation(session, invite); setInvite(""); setReload(n => n + 1); }); }}><label>長者邀請碼<input required value={invite} onChange={e => setInvite(e.target.value)} /></label><button disabled={busy}>接受邀請</button></form>}</details>;
  return <>
    <details className={`account-menu account-menu-${session.role}`}>
      {session.role === "senior" ? <summary className="account-menu-summary" aria-label={`帳號與登入：${session.name}`}><ProfileAvatar session={session} name={session.name} source={{ kind: "self" }} className="account-menu-avatar" /><span className="account-menu-identity"><strong>{greeting}，{session.name}</strong><small>帳號與登入</small></span><span className="account-menu-chevron" aria-hidden="true">⌄</span></summary> : <summary>帳號與登入</summary>}
      <header className="account-bar">
        {session.role === "family" ? <>
          <section className="family-account-section family-account-info" aria-labelledby="family-account-info-title">
            <h3 id="family-account-info-title">帳號資訊</h3>
            <strong>{session.isDemo ? "展示模式" : "正式帳號"}・家屬</strong>
            <span>{session.email}（{session.emailVerified ? "Email 已驗證" : "Email 尚未驗證"}）</span>
          </section>
          <ProfileAvatarEditor session={session} name={session.name} />
          <UiSoundPreference session={session} compact />
          <section className="family-account-section family-account-care" aria-labelledby="family-account-care-title">
            <h3 id="family-account-care-title">照護對象</h3>
            {seniors.length > 0 ? <label htmlFor="family-care-recipient"><span>目前查看</span><select id="family-care-recipient" value={selected} onChange={e => setSelected(Number(e.target.value))}>{seniors.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label> : <p>尚無可查看的照護對象。</p>}
          </section>
          <section className="family-account-section family-account-actions" aria-labelledby="family-account-actions-title">
            <h3 id="family-account-actions-title">帳號操作</h3>
            <div>{accountActions}</div>
          </section>
          {invitationSettings}
        </> : <>
          <strong>{session.isDemo ? "展示模式" : "正式帳號"}・長者</strong>
          <span>{session.email}（{session.emailVerified ? "Email 已驗證" : "Email 尚未驗證"}）</span>
          <ProfileAvatarEditor session={session} name={session.name} />
          {family.length > 0 && <label>聯絡／授權家屬<select value={familyId} onChange={e => setFamilyId(Number(e.target.value))}>{family.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label>}
          {accountActions}
          {invitationSettings}
        </>}
        {error && <p className="account-menu-error" role="alert">{error}</p>}
      </header>
    </details>
    {familyLoadError ? <main className="auth-screen"><p role="alert">家屬綁定讀取失敗，請重新載入。</p><button onClick={() => setReload(n => n + 1)}>重新載入</button></main> : !familyLoaded ? <main className="auth-screen"><p role="status">正在確認家屬綁定…</p></main> : selected ? children(session, selected, familyId, selectedSeniorName, selectedFamilyName) : <main className="auth-screen"><p>尚無已綁定的長者。請接受長者邀請；綁定後仍需長者逐項授權。</p><button onClick={() => setReload(n => n + 1)}>重新載入</button></main>}
  </>;

}
