import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { default: AuthenticatedPage } = await import(await clientModuleUrl('../app/page.tsx'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));

let root;
let container;
let calls;
let accountId;
let accountRole;
let permissions;
let summaryValue;
let holdTrend;
let trendReleases;
let holdSummary;
let summaryReleases;
let deviceFailure;

const plan = {
  id: 41,
  senior_id: 3,
  active: true,
  created_at: '2026-10-01T00:00:00Z',
  name: '獨立載入用藥',
  dosage: '一份測試劑量',
  instruction: null,
  reminder_times: ['08:00'],
};
const record = {
  id: 51,
  medication_id: 41,
  scheduled_at: '2026-10-07T00:00:00Z',
  status: 'pending',
  snoozed_until: null,
  taken_at: null,
  note: null,
};
const message = {
  id: 61,
  senior_id: 3,
  family_member_id: 8,
  sender_role: 'senior',
  content: '獨立顯示的家人訊息',
  read_at: null,
  created_at: '2026-10-07T01:00:00Z',
};
function summary(amount) {
  return {
    hydration_total_ml: amount,
    medication_total: 1,
    medication_taken: 0,
    medication_pending: 1,
    medication_snoozed: 0,
    medication_skipped: 0,
    medication_missed: 0,
    availability: { health: { available: true, has_data: true, reason: null } },
    latest_activity_at: null,
  };
}
function installFetch() {
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input);
    calls.push({ url, options });
    if (url.endsWith('/auth/config')) return Response.json({ demo_mode: false });
    if (/\/auth\/(login|refresh)$/.test(url)) return Response.json({ access_token: `token-${accountId}` });
    if (url.endsWith('/auth/me')) return Response.json({ account_id: accountId, profile_id: accountRole === 'senior' ? 3 : 8, role: accountRole, email: `${accountRole}-${accountId}@example.com`, name: `測試${accountRole === 'senior' ? '長者' : '家屬'}${accountId}`, email_verified: true, is_demo: false });
    if (url.endsWith('/auth/logout')) return new Response(null, { status: 204 });
    if (url.endsWith('/seniors')) return Response.json([{ id: 3, name: '測試長者' }]);
    if (url.includes('/family-members?')) return Response.json([{ id: 8, name: '測試家人', relationship_label: '家人' }]);
    if (url.includes('/family-links/')) return Response.json(permissions);
    if (url.includes('/daily-summary?')) {
      const snapshot = structuredClone(summaryValue);
      if (holdSummary) await new Promise(resolve => summaryReleases.push(resolve));
      return Response.json(snapshot);
    }
    if (url.includes('/weekly-trend')) {
      if (holdTrend) await new Promise(resolve => trendReleases.push(resolve));
      return Response.json(null);
    }
    if (url.endsWith('/seniors/3/medications')) return Response.json([plan]);
    if (url.includes('/seniors/3/medication-schedule?')) return Response.json([record]);
    if (url.includes('/messages?')) return Response.json([message]);
    if (/\/messages\/\d+\/read$/.test(url) && options.method === 'PATCH') return Response.json({ ...message, read_at: '2026-10-07T02:00:00Z' });
    if (url.includes('/device-status/latest') && deviceFailure) return Response.json({ error: { message: 'synthetic secondary failure' } }, { status: 503 });
    return Response.json([]);
  };
}
async function settle() {
  await act(async () => { await new Promise(resolve => window.setTimeout(resolve, 0)); });
}
async function click(label) {
  const button = [...container.querySelectorAll('button')].find(item => item.getAttribute('aria-label') === label || item.textContent.includes(label));
  assert.ok(button, label);
  await act(async () => button.click());
}

test.beforeEach(async () => {
  accountId = 7;
  accountRole = 'family';
  permissions = {
    senior_id: 3,
    family_member_id: 8,
    can_view_schedule: false,
    can_view_health: true,
    can_view_life_status: true,
    can_view_safety_status: false,
    can_receive_alerts: false,
    can_view_daily_summary: true,
    can_use_messages: true,
    can_view_device: true,
    can_view_location: false,
  };
  summaryValue = summary(450);
  holdTrend = false;
  trendReleases = [];
  holdSummary = false;
  summaryReleases = [];
  deviceFailure = false;
  calls = [];
  window.happyDOM.setURL('http://localhost:5173/');
  installFetch();
  await auth.loginAccount('family@example.com', 'test-password');
  calls = [];
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
});

test.afterEach(async () => {
  holdTrend = false;
  holdSummary = false;
  trendReleases.splice(0).forEach(resolve => resolve());
  summaryReleases.splice(0).forEach(resolve => resolve());
  await act(async () => root.unmount());
  container.remove();
  await window.happyDOM.abort();
});

test('summary, medication and messages render while trend is pending and a secondary device request fails', async () => {
  holdTrend = true;
  deviceFailure = true;
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await settle();

  assert.equal(trendReleases.length, 1);
  assert.match(container.querySelector('[aria-label="查看今日飲水詳情"]').textContent, /今日飲水450 ml.*本人今日回報/s);
  await click('健康與用藥');
  assert.match(container.querySelector('.medication-plans').textContent, /獨立載入用藥/);
  assert.match(container.textContent, /08:00/);
  await click('留言與聯絡');
  assert.match(container.textContent, /獨立顯示的家人訊息/);
  assert.doesNotMatch(container.textContent, /synthetic secondary failure/);

  holdTrend = false;
  await act(async () => trendReleases.splice(0).forEach(resolve => resolve()));
});

test('a stale summary response cannot overwrite the next authenticated account', async () => {
  permissions = { ...permissions, can_view_health: false, can_use_messages: false, can_view_device: false };
  summaryValue = summary(111);
  holdSummary = true;
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await settle();
  assert.equal(summaryReleases.length, 1);

  holdSummary = false;
  summaryValue = summary(999);
  accountId = 9;
  await act(async () => auth.loginAccount('other-family@example.com', 'test-password'));
  await settle();
  assert.match(container.querySelector('[aria-label="查看今日飲水詳情"]').textContent, /今日飲水999 ml.*本人今日回報/s);

  await act(async () => summaryReleases.splice(0).forEach(resolve => resolve()));
  assert.match(container.querySelector('[aria-label="查看今日飲水詳情"]').textContent, /今日飲水999 ml.*本人今日回報/s);
  assert.doesNotMatch(container.querySelector('[aria-label="查看今日飲水詳情"]').textContent, /111 ml/);
});


test('the open senior family section owns message polling and global sync resumes after leaving', async () => {
  accountRole = 'senior';
  await auth.loginAccount('senior@example.com', 'test-password');
  calls = [];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await settle();
  await click('更多功能');
  await settle();

  calls = [];
  await click('家人聯絡');
  await settle();
  assert.equal(calls.filter(call => call.url.includes('/messages?')).length, 1);

  calls = [];
  await act(async () => window.dispatchEvent(new window.Event('focus')));
  await settle();
  assert.equal(calls.filter(call => call.url.includes('/messages?')).length, 1);

  calls = [];
  await click('行程與提醒');
  await settle();
  assert.ok(calls.some(call => call.url.includes('/messages?')));
});
