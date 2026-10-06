import type { ApiSession } from "./vocare-api";

const base = (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "") ?? "/api/v1";
export type LoginSession = ApiSession & { accountId: number; email: string; name: string; isDemo: boolean; emailVerified: boolean };
let current: LoginSession | null = null;
let generation = 0;
let managed = false;
let refreshing: Promise<LoginSession> | null = null;
const listeners = new Set<() => void>();
export const subscribeAuth = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
export const getAuth = () => current;
export const getServerAuth = () => null;
export const requestToken = (fallback?: string) => managed ? current?.accessToken : fallback;
function publish(value: LoginSession | null) { current = value; listeners.forEach(listener => listener()); }
export function expireSession() { managed = true; generation++; publish(null); }

async function authFetch<T = unknown>(path: string, body?: unknown, token?: string): Promise<T> {
  const response = await fetch(`${base}/auth/${path}`, {
    method: path === "me" ? "GET" : "POST", credentials: "include", cache: "no-store",
    headers: { "Content-Type": "application/json", "X-VoCare-CSRF": "1", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    const result = await response.json().catch(() => ({})) as { error?: { message?: string } };
    throw new Error(result.error?.message ?? "登入已失效，請重新登入");
  }
  return (response.status === 204 ? null : await response.json()) as T;
}
async function establish(path: string, body?: unknown) {
  const epoch = generation;
  const token = await authFetch<{ access_token: string }>(path, body);
  const me = await authFetch<{ account_id: number; profile_id: number; role: "senior" | "family"; email: string; name: string; is_demo: boolean; email_verified: boolean }>("me", undefined, token.access_token);
  if (epoch !== generation) throw new Error("登入狀態已變更");
  if (!["senior", "family"].includes(me.role)) throw new Error("不支援此登入角色");
  managed = true;
  const session: LoginSession = { accessToken: token.access_token, accountId: me.account_id, profileId: me.profile_id, role: me.role, email: me.email, name: me.name, isDemo: me.is_demo, emailVerified: me.email_verified };
  publish(session);
  return session;
}
export async function loginAccount(email: string, password: string) { expireSession(); return establish("login", { email, password }); }
export async function registerAccount(data: { email: string; password: string; name: string; role: "senior" | "family" }) { expireSession(); return authFetch<{ message: string }>("register", data); }
export async function enterDemo(role: "senior" | "family") { expireSession(); return establish("demo", { role }); }
export function recoverSession(): Promise<LoginSession> {
  if (!refreshing) {
    managed = true;
    const epoch = generation;
    const run = async () => {
      if (typeof navigator !== "undefined" && navigator.locks) return await navigator.locks.request("vocare-refresh", () => establish("refresh"));
      return establish("refresh");
    };
    refreshing = run().catch(error => { if (generation === epoch) expireSession(); throw error; }).finally(() => { refreshing = null; });
  }
  return refreshing;
}
export async function logoutAccount(all = false) {
  const token = current?.accessToken;
  expireSession();
  await authFetch(all ? "logout-all" : "logout", undefined, token);
}

export async function accountAction(path: string, body: unknown) { return authFetch<{ message: string }>(path, body); }
