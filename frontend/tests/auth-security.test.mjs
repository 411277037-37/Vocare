import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
globalThis.window = window; globalThis.document = window.document; globalThis.HTMLElement = window.HTMLElement;
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));
const { AuthGate, LoginForm } = await import(await clientModuleUrl('../app/auth-gate.tsx'));
const { vocareApi } = await import(await clientModuleUrl('../app/vocare-api.ts'));
let root, container, requests, fail, refreshFail, demo, role;
function installFetch() {
  globalThis.fetch = async (url, options = {}) => {
    requests.push({ url: String(url), ...options });
    if (url.endsWith('/auth/config')) return Response.json({ demo_mode: demo });
    if (fail || (refreshFail && url.endsWith('/auth/refresh'))) return Response.json({ error: { message: '登入失敗' } }, { status: 401 });
    if (url.endsWith('/auth/me')) return Response.json({ account_id: 1, profile_id: 1, role, email: 'test@example.com', is_demo: false, email_verified: false });
    if (url.endsWith('/auth/logout') || url.endsWith('/auth/logout-all')) return new Response(null, { status: 204 });
    if (url.includes('/auth/')) return Response.json({ access_token: 'test-access' });
    if (url.includes('/family-members')) return Response.json([]);
    if (url.endsWith('/seniors')) return Response.json([{ id: 1, name: '測試長者' }]);
    return Response.json([]);
  };
}
async function mount(Component, props) { container = document.createElement('div'); document.body.append(container); root = createRoot(container); await act(async () => root.render(createElement(Component, props))); }
async function enter(selector, value) { await act(async () => { const input = container.querySelector(selector); Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(input, value); input.dispatchEvent(new window.Event('input', { bubbles: true })); }); }
async function click(text) { const button = [...container.querySelectorAll('button')].find(b => b.textContent === text); assert.ok(button, text); await act(async () => button.click()); }
test.beforeEach(() => { auth.expireSession(); requests = []; fail = false; refreshFail = false; demo = false; role = 'senior'; installFetch(); });
test.afterEach(async () => { if (root) { await act(async () => root.unmount()); root = null; container.remove(); } auth.expireSession(); });

test('login success takes role from me and sends only credentials', async () => {
  role = 'family';
  await auth.loginAccount('test@example.com', 'TestingPassword123!');
  assert.equal(auth.getAuth().role, 'family');
  assert.ok(requests.some(r => r.url.endsWith('/auth/me')));
  assert.equal(requests[0].credentials, 'include');
  assert.equal(requests[0].headers['X-VoCare-CSRF'], '1');
  assert.equal('refreshToken' in auth.getAuth(), false);
});
test('registration cannot choose final role by UI state', async () => {
  role = 'family';
  await auth.registerAccount({ email: 'test@example.com', password: 'TestingPassword123!', name: '測試', role: 'senior' });
  assert.equal(auth.getAuth().role, 'family');
});
test('login form error, labels, show password and duplicate submission lock', async () => {
  await mount(LoginForm, { demo: false });
  assert.doesNotMatch(container.textContent, /進入展示模式/);
  await enter('input[type=email]', 'test@example.com'); await enter('input[type=password]', 'TestingPassword123!');
  await click('顯示密碼'); assert.ok(container.querySelector('input[type=text]'));
  await click('隱藏密碼');
  let release; const realFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => { if (url.endsWith('/login')) await new Promise(resolve => { release = resolve; }); return realFetch(url, options); };
  await act(async () => { const form = container.querySelector('form'); form.dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })); form.dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })); });
  assert.equal(container.querySelector('button.primary-wide').disabled, true);
  fail = true; await act(async () => release());
  assert.equal(requests.filter(r => r.url.endsWith('/login')).length, 1);
  assert.match(container.textContent, /登入失敗/); assert.equal(auth.getAuth(), null);
});
test('reload restores through cookie refresh and me without browser token storage', async () => {
  await mount(AuthGate, { children: () => createElement('p', null, '受保護飲水資料') });
  assert.match(container.textContent, /受保護飲水資料/);
  const refresh = requests.find(r => r.url.endsWith('/refresh'));
  assert.equal(refresh.credentials, 'include'); assert.equal(refresh.body, undefined);
  assert.equal(window.localStorage.length, 0); assert.equal(window.sessionStorage.length, 0);
});
test('failed refresh clears protected UI and never tries demo', async () => {
  await mount(AuthGate, { children: () => createElement('p', null, '敏感通話紀錄') });
  assert.match(container.textContent, /敏感通話紀錄/);
  refreshFail = true;
  await act(async () => { await auth.recoverSession().catch(() => {}); });
  assert.match(container.textContent, /登入 VoCare/); assert.doesNotMatch(container.textContent, /敏感通話紀錄/);
  assert.equal(requests.filter(r => r.url.endsWith('/demo')).length, 0);
});
test('logout clears all protected UI and calls the backend revoke endpoint', async () => {
  await mount(AuthGate, { children: () => createElement('p', null, '敏感聯絡電話') });
  await click('登出');
  assert.match(container.textContent, /登入 VoCare/); assert.doesNotMatch(container.textContent, /敏感聯絡電話/);
  assert.ok(requests.some(r => r.url.endsWith('/logout')));
});
test('concurrent refresh shares one request', async () => {
  await Promise.all([auth.recoverSession(), auth.recoverSession(), auth.recoverSession()]);
  assert.equal(requests.filter(r => r.url.endsWith('/refresh')).length, 1);
});
test('expired API access retries safely with a refreshed memory token', async () => {
  await auth.loginAccount('test@example.com', 'TestingPassword123!');
  const session = auth.getAuth(); const original = globalThis.fetch; let once = true;
  globalThis.fetch = async (url, options) => { if (url.endsWith('/seniors') && once) { once = false; return new Response(null, { status: 401 }); } return original(url, options); };
  const seniors = await vocareApi.accessibleSeniors(session);
  assert.equal(seniors[0].id, 1); assert.equal(requests.filter(r => r.url.endsWith('/refresh')).length, 1);
});
test('no frontend demo passwords, token persistence or platform identity override', async () => {
  const api = await readFile(new URL('../app/vocare-api.ts', import.meta.url), 'utf8');
  const state = await readFile(new URL('../app/auth-session.ts', import.meta.url), 'utf8');
  const page = await readFile(new URL('../app/page.tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(api + page, /SeniorDemo123|FamilyDemo123|loginDemo/);
  assert.doesNotMatch(state, /localStorage|sessionStorage|document.cookie/);
  assert.match(page, /session.role === "family" \? "family" : "face"/);
});
