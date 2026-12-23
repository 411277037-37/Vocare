"use client";
import { useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { enterDemo, expireSession, getAuth, getServerAuth, loginAccount, logoutAccount, recoverSession, registerAccount, subscribeAuth, type LoginSession } from "./auth-session";
import { RecoveryForm, readRecoveryLink } from "./account-recovery";
import { accountAction } from "./auth-session";
import { vocareApi } from "./vocare-api";
import { ChevronRight, KeyRound, LogOut, Mail, MailCheck, RefreshCw, Repeat2, ShieldCheck, SlidersHorizontal, Ticket, UserRound, Users } from "lucide-react";
import { ProfileAvatar, ProfileAvatarEditor } from "./profile-avatar";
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
      <button type="submit" className="auth-submit-button primary-wide" disabled={busy}>{busy ? "處理中…" : register ? "註冊" : "登入"}</button>
    </form>
    {notice && <p className="auth-feedback is-success" role="status">{notice}</p>}
    <div className="auth-secondary-actions">
      {sent && <button className="auth-text-button" disabled={busy} onClick={() => void submit(async () => { const result = await accountAction("email-verification/request", { email }); setNotice(result.message); })}>重新寄送驗證信</button>}
      <button className="auth-text-button" disabled={busy} onClick={() => setForgot(true)}>忘記密碼</button>
      <button className="auth-text-button" disabled={busy} onClick={() => void submit(async () => { const result = await accountAction("email-verification/request", { email }); setNotice(result.message); })}>寄送 Email 驗證信</button>
      <button className="auth-text-button is-emphasized" disabled={busy} onClick={() => { setRegister(!register); setError(""); }}>{register ? "已有帳號，登入" : "建立長者／家屬帳號"}</button>
    </div>
    {demo && <section className="demo-login" aria-labelledby="demo-login-title"><div><p className="auth-brand-kicker">展示模式</p><h2 id="demo-login-title">展示模式</h2></div><p>快速體驗介面，不會使用正式照護資料。</p><div className="demo-login-actions"><button className="auth-demo-button" disabled={busy} onClick={() => void submit(() => enterDemo("senior"))}>進入展示模式：長者</button><button className="auth-demo-button" disabled={busy} onClick={() => void submit(() => enterDemo("family"))}>進入展示模式：家屬</button></div></section>}
  </section></main>;
}

function AccountWorkspace({ session, demo, children, onError }: { session: LoginSession; demo: boolean; children: (session: LoginSession, seniorId: number, familyId: number, seniorName: string, familyName: string) => ReactNode; onError: (message: string) => void }) {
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
  const switchDemo = () => void action(async () => { await logoutAccount(); await enterDemo(session.role === "senior" ? "family" : "senior"); });
  const menuRef = useRef<HTMLDetailsElement>(null);
  const [securityNotice, setSecurityNotice] = useState("");
  /** Rows that live on the settings page: close the menu and let the home page open it. */
  function openAccountPage(target: "profile" | "interface") {
    menuRef.current?.removeAttribute("open");
    window.dispatchEvent(new CustomEvent("vocare:open-account-page", { detail: { target } }));
  }
  const createInvitation = () => void action(async () => { const epoch = actionGeneration.current; const result = await vocareApi.createInvitation(session, selected); if (epoch === actionGeneration.current) setNewCode(result); });
  const rowBody = (Icon: typeof Users, title: string, hint: string) => <>
    <span className="senior-account-row-icon" aria-hidden="true"><Icon /></span>
    <span className="senior-account-row-copy"><strong>{title}</strong><small>{hint}</small></span>
    <ChevronRight className="senior-account-row-chevron" aria-hidden="true" />
  </>;
  return <>
    <details ref={menuRef} className={`account-menu account-menu-${session.role}`}>
      <summary className="account-menu-summary" aria-label={`帳號與登入：${session.name}`}>
        <ProfileAvatar session={session} name={session.name} source={{ kind: "self" }} className="account-menu-avatar" />
      </summary>
      <header className="account-bar">
        {session.role === "family" ? <>
          {/* 11-28: the same clean list as the senior menu — photo and name, who is being looked after, rows, then sign-out. */}
          <section className="senior-account-head" aria-label="我的帳號">
            <ProfileAvatarEditor session={session} name={session.name} variant="face" />
            <span className="senior-account-identity"><strong>{session.name}</strong><span>{session.isDemo ? "展示帳號・家屬" : "正式帳號・家屬"}</span></span>
          </section>
          <section className="family-account-care" aria-labelledby="family-account-care-title">
            <h3 id="family-account-care-title">照護對象</h3>
            {seniors.length > 0 ? <label htmlFor="family-care-recipient"><span className="fo-sr-only">目前查看</span><select id="family-care-recipient" value={selected} onChange={e => setSelected(Number(e.target.value))}>{seniors.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label> : <p>尚無可查看的照護對象。</p>}
          </section>
          <nav className="senior-account-list" aria-label="帳號選單">
            <details className="senior-account-group account-invitation-settings">
              <summary className="senior-account-row">{rowBody(Ticket, "接受長者邀請", "輸入長者給的邀請碼")}</summary>
              <div className="senior-account-panel">
                <form className="family-invite-form" onSubmit={e => { e.preventDefault(); void action(async () => { await vocareApi.acceptInvitation(session, invite); setInvite(""); setReload(n => n + 1); }); }}><label><span>長者邀請碼</span><input required value={invite} onChange={e => setInvite(e.target.value)} /></label><button type="submit" className="senior-account-action is-primary" disabled={busy}>接受邀請</button></form>
                <p className="senior-account-hint">接受後，長者仍會逐項決定要分享哪些資料。</p>
              </div>
            </details>
            <details className="senior-account-group">
              <summary className="senior-account-row">{rowBody(ShieldCheck, "帳號與安全", "Email 與登入裝置")}</summary>
              <div className="senior-account-panel">
                <p className="senior-account-email"><Mail aria-hidden="true" /><span><strong>{session.email}</strong><em className={session.emailVerified ? "is-verified" : "is-pending"}>{session.emailVerified ? "Email 已驗證" : "Email 尚未驗證"}</em></span></p>
                <button type="button" className="senior-account-action is-danger" disabled={busy} onClick={() => void action(() => logoutAccount(true))}><LogOut aria-hidden="true" />登出所有裝置</button>
              </div>
            </details>
          </nav>
          <div className="senior-account-foot">
            {demo && session.isDemo && <button type="button" className="senior-account-row" disabled={busy} onClick={switchDemo}>{rowBody(Repeat2, "切換使用身分", "改看長者端的展示畫面")}</button>}
            <button type="button" className="senior-account-row senior-account-logout" disabled={busy} onClick={() => void action(() => logoutAccount())}><span className="senior-account-row-icon" aria-hidden="true"><LogOut /></span><span className="senior-account-row-copy"><strong>登出帳號</strong></span></button>
          </div>
        </> : <>
          {/* Tap the avatar to upload, change or remove the photo. */}
          <section className="senior-account-head" aria-label="我的帳號">
            <ProfileAvatarEditor session={session} name={session.name} variant="face" />
            <span className="senior-account-identity"><strong>{session.name}</strong><span>{session.isDemo ? "展示帳號・長者" : "正式帳號・長者"}</span></span>
          </section>
          <nav className="senior-account-list" aria-label="帳號選單">
            <button type="button" className="senior-account-row" onClick={() => openAccountPage("profile")}>{rowBody(UserRound, "我的個人資料", "身高、體重等基本資料")}</button>
            <button type="button" className="senior-account-row" onClick={() => openAccountPage("interface")}>{rowBody(SlidersHorizontal, "顯示與操作設定", "按鍵音效與回覆聲音")}</button>
            <details className="senior-account-group account-invitation-settings">
              <summary className="senior-account-row">{rowBody(Users, "家人與邀請", "聯絡家人與邀請碼")}</summary>
              <div className="senior-account-panel">
                {family.length > 0 && <label className="senior-account-family"><span>聯絡／授權家屬</span><select value={familyId} onChange={e => setFamilyId(Number(e.target.value))}>{family.map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label>}
                {/* 11-28: one clear main action (建立邀請碼, its limits under it), the code shown large once made, then a quiet reload. */}
                <button type="button" className="senior-account-action is-primary" disabled={busy} onClick={createInvitation}><Ticket aria-hidden="true" />建立邀請碼</button>
                <p className="senior-account-hint">一小時內有效，只能用一次。</p>
                {newCode && <div className="senior-invite-code" role="status"><span>邀請碼</span><strong>{newCode.invitation_code}</strong><small>有效到 {new Date(newCode.expires_at).toLocaleString("zh-TW", { timeZone: "Asia/Taipei", month: "numeric", day: "numeric", hour: "numeric", minute: "2-digit" })}（台北時間）</small></div>}
                <button type="button" className="senior-account-action" onClick={() => setReload(n => n + 1)}><RefreshCw aria-hidden="true" />重新載入綁定家屬</button>
                <p className="senior-account-hint">家屬接受後，請在既有設定與隱私頁逐項授權。</p>
              </div>
            </details>
            <details className="senior-account-group">
              <summary className="senior-account-row">{rowBody(ShieldCheck, "帳號與安全", "Email、密碼與登入裝置")}</summary>
              <div className="senior-account-panel">
                <p className="senior-account-email"><Mail aria-hidden="true" /><span><strong>{session.email}</strong><em className={session.emailVerified ? "is-verified" : "is-pending"}>{session.emailVerified ? "Email 已驗證" : "Email 尚未驗證"}</em></span></p>
                {!session.isDemo && <button type="button" className="senior-account-action" disabled={busy} onClick={() => void action(async () => { const result = await accountAction("password-reset/request", { email: session.email }); setSecurityNotice(result.message); })}><KeyRound aria-hidden="true" />寄送重設密碼信</button>}
                {!session.isDemo && !session.emailVerified && <button type="button" className="senior-account-action" disabled={busy} onClick={() => void action(async () => { const result = await accountAction("email-verification/request", { email: session.email }); setSecurityNotice(result.message); })}><MailCheck aria-hidden="true" />寄送 Email 驗證信</button>}
                <button type="button" className="senior-account-action is-danger" disabled={busy} onClick={() => void action(() => logoutAccount(true))}><LogOut aria-hidden="true" />登出所有裝置</button>
                {securityNotice && <p className="senior-account-hint" role="status">{securityNotice}</p>}
              </div>
            </details>
          </nav>
          {/* Like the reference: a full-width line, then switching and signing out. */}
          <div className="senior-account-foot">
            {demo && session.isDemo && <button type="button" className="senior-account-row" disabled={busy} onClick={switchDemo}>{rowBody(Repeat2, "切換使用身分", "改看家屬端的展示畫面")}</button>}
            <button type="button" className="senior-account-row senior-account-logout" disabled={busy} onClick={() => void action(() => logoutAccount())}><span className="senior-account-row-icon" aria-hidden="true"><LogOut /></span><span className="senior-account-row-copy"><strong>登出帳號</strong></span></button>
          </div>
        </>}
        {error && <p className="account-menu-error" role="alert">{error}</p>}
      </header>
    </details>
    {familyLoadError ? <main className="auth-screen"><p role="alert">家屬綁定讀取失敗，請重新載入。</p><button onClick={() => setReload(n => n + 1)}>重新載入</button></main> : !familyLoaded ? <main className="auth-screen"><p role="status">正在確認家屬綁定…</p></main> : selected ? children(session, selected, familyId, selectedSeniorName, selectedFamilyName) : <main className="auth-screen"><p>尚無已綁定的長者。請接受長者邀請；綁定後仍需長者逐項授權。</p><button onClick={() => setReload(n => n + 1)}>重新載入</button></main>}
  </>;

}
