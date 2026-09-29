import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { default: Page } = await import(await clientModuleUrl('../app/page.tsx'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));
const { vocareApi } = await import(await clientModuleUrl('../app/vocare-api.ts'));
let root, container, plans, calls, allowed, patchStatus, getStatus, held, release, role, accountId;
const fixture = () => ({ id: 5, senior_id: 3, name: '合成測試用藥', dosage: '測試劑量', instruction: '合成說明', reminder_times: ['08:00', '23:59'], active: true, created_at: '2026-01-01T00:00:00Z' });
function installFetch() {
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input); calls.push({ url, options });
    if (url.endsWith('/auth/config')) return Response.json({ demo_mode: false });
    if (/\/auth\/(login|refresh)$/.test(url)) return Response.json({ access_token: 'test' });
    if (url.endsWith('/auth/me')) return Response.json({ account_id: accountId, profile_id: role === 'family' ? 8 : 3, role, email: 'test@example.com', email_verified: true });
    if (url.endsWith('/auth/logout')) return new Response(null, { status: 204 });
    if (url.endsWith('/seniors')) return Response.json([{ id: 3, name: '測試長者' }]);
    if (url.includes('/family-members?')) return Response.json([{ id: 8, name: '測試家屬' }]);
    if (url.includes('/family-links/')) return Response.json({ can_view_health: allowed });
    if (url.endsWith('/medications') && options.method !== 'POST') {
      const snapshot = structuredClone(plans.filter(p => p.active));
      if (held) await new Promise(resolve => release.push(resolve));
      return getStatus === 200 ? Response.json(snapshot) : Response.json({ error: { message: 'private-response' } }, { status: getStatus });
    }
    if (url.endsWith('/medications/5')) {
      if (patchStatus !== 200) return Response.json({ error: { message: 'private-response' } }, { status: patchStatus });
      plans[0] = { ...plans[0], ...JSON.parse(options.body) };
      return Response.json(plans[0]);
    }
    if (/daily-summary|weekly-trend/.test(url)) return Response.json(null);
    return Response.json([]);
  };
}
async function click(name) {
  const button = [...container.querySelectorAll('button')].find(b => b.getAttribute('aria-label') === name || b.textContent === name);
  assert.ok(button, name); await act(async () => button.click());
}
async function mount() {
  await act(async () => root.render(createElement(Page)));
  if (role === 'family') await click('健康與用藥');
  else {
    await click('更多功能');
    await click('用藥與健康');
    const button = [...container.querySelectorAll('button')].find(b => /今日用藥/.test(b.textContent));
    assert.ok(button); await act(async () => button.click());
  }
}
async function input(label, value) {
  const field = [...container.querySelectorAll('label')].find(l => l.textContent.startsWith(label))?.querySelector('input');
  assert.ok(field, label);
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(field, value);
    field.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
}
const refresh = () => act(async () => window.dispatchEvent(new window.Event('focus')));
test.beforeEach(async () => {
  accountId = 7; role = 'family'; plans = [fixture()]; calls = []; allowed = true; patchStatus = getStatus = 200; held = false; release = [];
  window.happyDOM.setURL('http://localhost:5173/'); installFetch();
  await auth.loginAccount('test@example.com', 'test-password');
  container = document.createElement('div'); document.body.append(container); root = createRoot(container);
});
test.afterEach(async () => { await act(async () => root.unmount()); container.remove(); await window.happyDOM.abort(); });
test('API exposes PATCH and effective plans are independent of empty daily schedule', async () => {
  assert.equal(typeof vocareApi.updateMedication, 'function'); await mount();
  assert.equal(container.querySelectorAll('.medication-plans article').length, 1);
  assert.match(container.querySelector('.medication-plans').textContent, /08:00、23:59/);
  assert.ok(calls.some(c => c.url.endsWith('/seniors/3/medications')));
});
test('authorized family edits through PATCH, reloads persisted fields and times', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥');
  await input('藥品名稱', '已更新測試用藥'); await input('每次劑量', '新測試劑量'); await input('提醒時間', '09:00, 21:00');
  await click('儲存變更');
  const patch = calls.find(c => c.options.method === 'PATCH');
  assert.ok(patch.url.endsWith('/medications/5'));
  assert.equal(patch.options.headers.Authorization, 'Bearer test');
  assert.deepEqual(JSON.parse(patch.options.body), { name: '已更新測試用藥', dosage: '新測試劑量', instruction: '合成說明', reminder_times: ['09:00', '21:00'] });
  await refresh(); assert.match(container.querySelector('.medication-plans').textContent, /已更新測試用藥/);
  assert.match(container.textContent, /用藥計畫已更新/);
});
test('failed PATCH preserves form and does not show false success or upstream content', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥'); patchStatus = 500;
  await input('藥品名稱', '保留的輸入'); await click('儲存變更');
  assert.ok([...container.querySelectorAll('input')].some(i => i.value === '保留的輸入'));
  assert.match(container.querySelector('[role="alert"]').textContent, /暫時無法確認/);
  assert.doesNotMatch(container.textContent, /private-response|用藥計畫已更新/);
});
test('deactivation requires confirmation and removes only active display after PATCH', async () => {
  await mount(); await click('停用用藥計畫：合成測試用藥');
  assert.match(container.querySelector('[role="dialog"]').textContent, /過去已服用、略過與漏服紀錄會保留/);
  assert.equal(calls.filter(c => c.options.method === 'PATCH').length, 0);
  await click('取消'); assert.equal(plans[0].active, true);
  await click('停用用藥計畫：合成測試用藥'); await click('確認停用');
  assert.equal(plans[0].active, false); assert.equal(plans.length, 1);
  assert.deepEqual(JSON.parse(calls.find(c => c.options.method === 'PATCH').options.body), { active: false });
  assert.match(container.querySelector('.medication-plans').textContent, /目前沒有有效用藥計畫/);
});
test('revocation clears plans and an open editor; unauthorized family does not request plans', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥'); allowed = false; calls = [];
  await refresh();
  assert.equal(container.querySelector('.medication-plans'), null);
  assert.equal(container.querySelector('[role="dialog"]'), null);
  assert.doesNotMatch(container.textContent, /合成測試用藥/);
  assert.equal(calls.filter(c => c.url.endsWith('/medications')).length, 0);
});
test('failed plan GET clears prior sensitive data', async () => {
  await mount(); getStatus = 403; await refresh();
  assert.equal(container.querySelectorAll('.medication-plans article').length, 0);
  assert.doesNotMatch(container.textContent, /合成測試用藥/);
});
test('slow pre-edit GET cannot restore an old plan after successful PATCH', async () => {
  await mount(); held = true; await refresh();
  await click('編輯用藥計畫：合成測試用藥'); held = false;
  await input('藥品名稱', '最新計畫'); await click('儲存變更');
  await act(async () => release.splice(0).forEach(resolve => resolve()));
  assert.match(container.querySelector('.medication-plans').textContent, /最新計畫/);
  assert.doesNotMatch(container.querySelector('.medication-plans').textContent, /合成測試用藥/);
});
test('senior sees the same unique plans even before any dose is due', async () => {
  role = 'senior'; await auth.loginAccount('test@example.com', 'test-password'); await mount();
  assert.equal(container.querySelectorAll('.medication-plans article').length, 1);
  await click('編輯用藥計畫：合成測試用藥');
  assert.equal(container.querySelector('[role="dialog"]').getAttribute('aria-label'), '編輯用藥計畫');
  await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  assert.equal(container.querySelector('[role="dialog"]'), null);
  assert.equal(calls.filter(c => c.options.method === 'PATCH').length, 0);
});
test('logout clears active plan data and editor', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥');
  await act(async () => auth.logoutAccount());
  assert.doesNotMatch(container.textContent, /合成測試用藥/);
  assert.equal(container.querySelector('.medication-plans'), null);
});
test('invalid reminder time is rejected before PATCH and form is retained', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥');
  await input('提醒時間', '25:00'); await click('儲存變更');
  assert.equal(calls.filter(c => c.options.method === 'PATCH').length, 0);
  assert.ok([...container.querySelectorAll('input')].some(i => i.value === '25:00'));
});

test('account switch discards the previous account plans and draft', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥');
  accountId = 99; plans = [];
  await act(async () => auth.loginAccount('other@example.com', 'test-password'));
  assert.doesNotMatch(container.textContent, /合成測試用藥/);
  assert.equal(container.querySelector('[aria-label="編輯用藥計畫"]'), null);
});
