import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window();
Object.assign(globalThis, {
  window,
  document: window.document,
  HTMLElement: window.HTMLElement,
  Node: window.Node,
  IS_REACT_ACT_ENVIRONMENT: true,
});
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { default: AuthenticatedPage } = await import(await clientModuleUrl('../app/page.tsx'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));

let role;
let profileName;
let seniors;
let calls;
let root;
let container;

const permissions = {
  can_view_health: false,
  can_view_schedule: false,
  can_view_life_status: false,
  can_view_daily_summary: false,
  can_view_safety_status: false,
  can_receive_alerts: false,
  can_view_device: false,
  can_view_location: false,
  can_use_messages: false,
};

function installFetch() {
  globalThis.fetch = async (url, options = {}) => {
    const target = String(url);
    calls.push({ url: target, options });
    if (target.endsWith('/auth/config')) return Response.json({ demo_mode: false });
    if (target.endsWith('/auth/login') || target.endsWith('/auth/refresh')) return Response.json({ access_token: 'profile-token' });
    if (target.endsWith('/auth/me')) return Response.json({
      account_id: role === 'senior' ? 7 : 9,
      profile_id: role === 'senior' ? 3 : 8,
      role,
      email: `${role}@example.com`,
      name: profileName,
      email_verified: true,
      is_demo: false,
    });
    if (target.endsWith('/seniors')) return Response.json(seniors);
    if (target.includes('/family-members?')) return Response.json([{ id: 8, name: '陳美玲' }]);
    if (target.includes('/family-links/')) return Response.json(permissions);
    if (target.endsWith('/settings')) return Response.json({
      height_cm: null,
      weight_kg: null,
      water_cup_size_ml: 200,
      camera_enabled: false,
      microphone_enabled: false,
      updated_at: '2026-10-06T00:00:00Z',
    });
    if (target.includes('/device-status/latest') || target.includes('/daily-self-report')) return Response.json(null);
    return Response.json([]);
  };
}

async function mount() {
  await auth.loginAccount(`${role}@example.com`, 'TestingPassword123!');
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await act(async () => Promise.resolve());
}

async function clickByLabel(label) {
  const button = [...container.querySelectorAll('button')].find(item => item.getAttribute('aria-label') === label);
  assert.ok(button, `找不到按鈕：${label}`);
  await act(async () => button.click());
}

test.beforeEach(() => {
  window.happyDOM.setURL('http://localhost:5173/');
  auth.expireSession();
  role = 'senior';
  profileName = '林奶奶';
  seniors = [{ id: 3, name: '林奶奶' }];
  calls = [];
  installFetch();
});

test.afterEach(async () => {
  if (root) await act(async () => root.unmount());
  root = undefined;
  container?.remove();
  container = undefined;
  auth.expireSession();
  await window.happyDOM.abort();
});

test('senior account menu displays the authenticated profile name and initial outside the sidebar', async () => {
  await mount();
  await clickByLabel('更多功能');
  const sidebar = container.querySelector('.senior-dashboard > .sidebar');
  const account = container.querySelector('.account-menu-summary');
  assert.ok(sidebar);
  assert.equal(sidebar.querySelector('.profile-chip'), null);
  assert.ok(account);
  assert.equal(account.getAttribute('aria-label'), '帳號與登入：林奶奶');
  assert.equal(account.textContent.trim(), '林');
  assert.equal(container.querySelector('.senior-account-identity > strong').textContent, '林奶奶');
  assert.doesNotMatch(container.textContent, /午安，子昂|吳爸爸/);
});

test('family identity and selected senior name update from real profile lists', async () => {
  role = 'family';
  profileName = '陳美玲';
  seniors = [{ id: 3, name: '林奶奶' }, { id: 4, name: '王伯伯' }];
  await mount();

  const familyProfile = container.querySelector('.family-sidebar .profile-chip');
  const account = container.querySelector('.account-menu-family > .account-menu-summary');
  assert.equal(account.getAttribute('aria-label'), '帳號與登入：陳美玲');
  assert.equal(account.querySelector('.account-menu-avatar > span').textContent, '陳');
  assert.equal(account.querySelector('.account-menu-identity'), null);
  assert.equal(familyProfile.querySelector('span').textContent, '陳');
  assert.equal(familyProfile.querySelector('strong').textContent, '陳美玲');
  assert.equal(familyProfile.querySelector('small').textContent, '林奶奶 的主要家屬');
  assert.equal(container.querySelector('.care-person-card .care-avatar').textContent, '林');
  assert.equal(container.querySelector('.care-person-card strong').textContent, '林奶奶');

  const selector = container.querySelector('#family-care-recipient');
  assert.ok(selector);
  const callsBeforeSwitch = calls.filter(call => call.url.endsWith('/seniors')).length;
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value').set.call(selector, '4');
    selector.dispatchEvent(new window.Event('change', { bubbles: true }));
  });

  assert.equal(container.querySelector('.family-sidebar .profile-chip small').textContent, '王伯伯 的主要家屬');
  assert.equal(container.querySelector('.care-person-card .care-avatar').textContent, '王');
  assert.equal(container.querySelector('.care-person-card strong').textContent, '王伯伯');
  assert.equal(calls.filter(call => call.url.endsWith('/seniors')).length, callsBeforeSwitch);
  assert.doesNotMatch(container.textContent, /吳爸爸|>美</);
});
