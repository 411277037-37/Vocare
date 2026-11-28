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
let calls, respond;
test.beforeEach(() => {
  calls = [];
  respond = () => Response.json({ days: 30, total: 2, entries: [entry(), entry({ id: 2, category: 'sleep', label: '睡眠', content: '這幾天睡得比較好', state: 'resolved', state_label: '已好轉' })] });
  globalThis.fetch = async (url, options = {}) => { calls.push({ url: String(url), options }); return respond(); };
});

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
  assert.match(text, /11\/17.*14:05.*疼痛.*最近膝蓋痛.*提到/s);
  assert.match(text, /睡眠.*這幾天睡得比較好.*已好轉/s);
  assert.equal(view.container.querySelector('li[data-state="resolved"]').querySelector('p').textContent, '這幾天睡得比較好');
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
