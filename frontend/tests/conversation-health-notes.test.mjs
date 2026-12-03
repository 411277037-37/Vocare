import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { ConversationHealthNotes } = await import(await clientModuleUrl('../app/conversation-health-notes.tsx'));
const { FamilyHealthCenter } = await import(await clientModuleUrl('../app/family-health-center.tsx'));

const session = { accessToken: 'synthetic-family-token', role: 'family', profileId: 8 };
const entry = (overrides = {}) => ({ id: 1, category: 'pain', label: '疼痛', content: '最近膝蓋痛', state: 'present', state_label: '提到', confidence: 'high', observed_at: '2026-11-17T14:05:00+08:00', ...overrides });
let calls, respond, polls;
const setInterval = window.setInterval.bind(window);
test.beforeEach(() => {
  calls = [];
  polls = [];
  window.setInterval = (callback, delay, ...args) => {
    if (delay === 30_000) polls.push(callback);
    return setInterval(callback, delay, ...args);
  };
  respond = () => Response.json({ days: 30, total: 2, entries: [entry(), entry({ id: 2, category: 'sleep', label: '睡眠', content: '這幾天睡得比較好', state: 'resolved', state_label: '已好轉' })] });
  globalThis.fetch = async (url, options = {}) => { calls.push({ url: String(url), options }); return respond(); };
});
test.afterEach(() => { window.setInterval = setInterval; });
const settle = () => new Promise(resolve => setImmediate(resolve));

async function render(props) {
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  await act(async () => root.render(createElement(ConversationHealthNotes, { session, seniorId: 3, authorized: true, permissionState: 'ready', ...props })));
  await act(async () => { await new Promise(resolve => setImmediate(resolve)); });
  return { container, root, async unmount() { await act(async () => root.unmount()); container.remove(); } };
}

test('an authorized family member sees what was noted in conversations, with its source made plain', async () => {
  const view = await render();
  assert.equal(calls.length, 1);
  assert.match(calls[0].url, /\/seniors\/3\/conversation-health\?days=30$/);
  assert.equal(calls[0].options.headers?.Authorization ?? new Headers(calls[0].options.headers).get('Authorization'), 'Bearer synthetic-family-token');
  const text = view.container.textContent;
  assert.match(text, /對話中提到的身體與心情/);
  assert.match(text, /摘要，不是對話全文.*也不是診斷/s);
  assert.match(text, /疼痛.*11\/17.*14:05.*最近膝蓋痛.*提到/s);
  assert.match(text, /睡眠.*這幾天睡得比較好.*已好轉/s);
  assert.equal(view.container.querySelector('li[data-state="resolved"] .conversation-health-current p').textContent, '這幾天睡得比較好');
  await view.unmount();
});

test('a newer mention becomes the visible summary while earlier mentions stay in collapsed history', async () => {
  respond = () => Response.json({ days: 30, total: 3, entries: [
    entry({ id: 1, category: 'mood', label: '心情', content: '心情不好', observed_at: '2026-11-16T14:00:00+08:00' }),
    entry({ id: 3, category: 'mood', label: '心情', content: '今天心情不錯', observed_at: '2026-11-17T15:00:00+08:00' }),
    entry({ id: 2, category: 'sleep', label: '睡眠', content: '最近失眠' }),
  ] });
  const view = await render();
  const current = [...view.container.querySelectorAll('.conversation-health-current p')].map(p => p.textContent);
  assert.deepEqual(current, ['今天心情不錯', '最近失眠']);
  const history = view.container.querySelector('details');
  assert.equal(history.open, false);
  assert.match(history.textContent, /查看較早紀錄（1）.*心情不好/s);
  await act(async () => history.querySelector('summary').click());
  assert.equal(history.open, true);
  await view.unmount();
});

test('topic totals and hidden history use the complete API result even when flat entries are truncated', async () => {
  const latest = entry({ category: 'mood', label: '心情', content: '今天很開心' });
  respond = () => Response.json({ days: 30, total: 120, entries: [latest], topics: [
    { category: 'mood', label: '心情', total: 119, latest, history: [entry({ id: 2, category: 'mood', label: '心情', content: '前幾天心情低落' })] },
    { category: 'sleep', label: '睡眠', total: 1, latest: entry({ id: 3, category: 'sleep', label: '睡眠', content: '最近睡不好' }), history: [] },
  ] });
  const view = await render();
  assert.equal(view.container.querySelectorAll('.conversation-health-current').length, 2);
  assert.match(view.container.textContent, /查看較早紀錄（118）/);
  assert.match(view.container.textContent, /另有 117 筆較早紀錄未列出/);
  assert.match(view.container.textContent, /最近睡不好/);
  await view.unmount();
});

test('visible polling and returning to the page refresh the same topic without adding duplicate rows', async () => {
  const view = await render();
  assert.equal(polls.length, 1);
  respond = () => Response.json({ days: 30, total: 2, entries: [
    entry({ id: 3, content: '膝蓋已經好多了', state: 'resolved', state_label: '已好轉', observed_at: '2026-11-17T16:00:00+08:00' }),
    entry(),
  ] });
  await act(async () => { polls[0](); await settle(); });
  assert.equal(calls.length, 2);
  assert.equal(view.container.querySelectorAll('.conversation-health-current').length, 1);
  assert.equal(view.container.querySelector('.conversation-health-current p').textContent, '膝蓋已經好多了');
  assert.equal(view.container.querySelector('.conversation-health-current small').textContent, '已好轉');
  await act(async () => { window.dispatchEvent(new window.Event('focus')); await settle(); });
  assert.equal(calls.length, 3);
  await view.unmount();
  await act(async () => { polls[0](); window.dispatchEvent(new window.Event('focus')); await settle(); });
  assert.equal(calls.length, 3);
});

test('failed background updates keep the last snapshot with a clear notice and can recover manually', async () => {
  const view = await render();
  respond = () => Response.json({ detail: 'Unavailable' }, { status: 503 });
  await act(async () => { polls[0](); await settle(); });
  assert.match(view.container.textContent, /暫時無法更新，以下為上次取得的紀錄/);
  assert.match(view.container.textContent, /最近膝蓋痛/);
  respond = () => Response.json({ days: 30, total: 0, entries: [] });
  await act(async () => { view.container.querySelector('[aria-label="更新對話摘要"]').click(); await settle(); });
  assert.match(view.container.textContent, /最近 30 天沒有相關紀錄/);
  assert.doesNotMatch(view.container.textContent, /上次取得|最近膝蓋痛/);
  await view.unmount();
});

test('authorization revoked on refresh immediately hides the protected snapshot', async () => {
  const view = await render();
  respond = () => Response.json({ detail: 'Forbidden' }, { status: 403 });
  await act(async () => { polls[0](); await settle(); });
  assert.match(view.container.textContent, /目前無法查看健康資料/);
  assert.doesNotMatch(view.container.textContent, /最近膝蓋痛|這幾天睡得比較好/);
  assert.equal(view.container.querySelector('details'), null);
  await view.unmount();
});

test('an invalid response renders a safe section error without crashing the rest of the page', async () => {
  respond = () => Response.json([]);
  const view = await render();
  assert.match(view.container.textContent, /暫時無法取得對話紀錄/);
  assert.equal(view.container.querySelector('.conversation-health-current'), null);
  await view.unmount();
});

test('late responses and protected data from a previous senior cannot appear in the new view', async () => {
  const view = await render();
  let release;
  respond = () => new Promise(resolve => { release = resolve; });
  await act(async () => { polls[0](); });
  respond = () => Response.json({ days: 30, total: 0, entries: [] });
  await act(async () => {
    view.root.render(createElement(ConversationHealthNotes, { session, seniorId: 4, authorized: true, permissionState: 'ready' }));
    await settle();
  });
  assert.doesNotMatch(view.container.textContent, /最近膝蓋痛/);
  await act(async () => { release(Response.json({ days: 30, total: 1, entries: [entry({ content: '舊帳號的私人內容' })] })); await settle(); });
  assert.doesNotMatch(view.container.textContent, /舊帳號的私人內容|最近膝蓋痛/);
  assert.match(view.container.textContent, /最近 30 天沒有相關紀錄/);
  await view.unmount();
});

test('overlapping focus and polling requests are deduplicated while a refresh is pending', async () => {
  const view = await render();
  let release;
  respond = () => new Promise(resolve => { release = resolve; });
  await act(async () => { polls[0](); polls[0](); window.dispatchEvent(new window.Event('focus')); });
  assert.equal(calls.length, 2);
  assert.equal(view.container.querySelector('[aria-label="更新對話摘要"]').disabled, true);
  await act(async () => { release(Response.json({ days: 30, total: 0, entries: [] })); await settle(); });
  await view.unmount();
});

test('without the health permission nothing is requested', async () => {
  const view = await render({ authorized: false });
  assert.equal(calls.length, 0);
  assert.match(view.container.textContent, /未獲授權查看健康資料/);
  await view.unmount();
  const waiting = await render({ permissionState: 'loading' });
  assert.equal(calls.length, 0);
  assert.match(waiting.container.textContent, /正在確認授權/);
  await waiting.unmount();
});

test('a failure is said as such and can be retried; an empty month is not a failure', async () => {
  respond = () => Response.json({ detail: '本機 AI 服務暫時無法完成' }, { status: 503 });
  const view = await render();
  assert.match(view.container.textContent, /暫時無法取得對話紀錄/);
  respond = () => Response.json({ days: 30, total: 0, entries: [] });
  await act(async () => [...view.container.querySelectorAll('button')].find(button => button.textContent === '重新整理').click());
  await act(async () => { await new Promise(resolve => setImmediate(resolve)); });
  assert.equal(calls.length, 2);
  assert.match(view.container.textContent, /最近 30 天沒有相關紀錄/);
  await view.unmount();
});

test('the family health page shows the section between today and the medication plans', async () => {
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  await act(async () => root.render(createElement(FamilyHealthCenter, {
    permissions: { can_view_health: true, can_view_life_status: true, can_view_daily_summary: true }, permissionState: 'ready',
    medicationLoadState: 'success', dailySummaryLoadState: 'success', weeklyTrendLoadState: 'success', medicines: [], medicationPlans: [],
    dailySummary: null, weeklyTrend: null, medicationSaving: false, onAddMedication() {}, onEditMedication() {}, onDisableMedication() {}, onRetry() {},
    conversationNotes: createElement('section', { className: 'conversation-health' }, '對話中提到的身體與心情'),
  })));
  assert.match(container.textContent, /今日生活回報.*對話中提到的身體與心情.*有效用藥計畫/s);
  await act(async () => root.unmount()); container.remove();
});
