import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

// Fixtures exercise missing/zero values and sources; no real health records are changed.
const window = new Window({ url: 'http://localhost:5173/' });
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { FamilyCareAnalytics, carePoints } = await import(await clientModuleUrl('../app/family-care-analytics.tsx'));
const availability = Object.fromEntries(['health', 'life_status', 'safety', 'alerts'].map(key => [key, { available: true, has_data: true, reason: null }]));
const day = (date, overrides = {}) => ({ date, availability, medication_total: 2, medication_taken: 1, medication_adherence_rate: 50,
  hydration_total_ml: 500, meals_finished: 1, meals_partial: 0, meals_skipped: 0, sleep_hours: 7,
  check_in_count: 1, need_help_count: 0, latest_check_in_status: 'safe', alerts_created: 0, ...overrides });
const days = [
  day('2026-11-24', { medication_taken: 0, medication_adherence_rate: 0, hydration_total_ml: 0, sleep_hours: 0 }),
  day('2026-11-25', { medication_total: 0, medication_taken: 0, medication_adherence_rate: null, hydration_total_ml: null, sleep_hours: null, meals_finished: null, meals_partial: null, meals_skipped: null, check_in_count: 0, latest_check_in_status: null, alerts_created: null }),
  day('2026-11-26', { sleep_hours: null, latest_check_in_status: 'need_help', need_help_count: 1, alerts_created: 2 }),
  day('2026-11-27', { medication_taken: 2, medication_adherence_rate: 100, sleep_hours: 5.5 }),
];
const trend = { start_date: days[0].date, end_date: days.at(-1).date, days };
let container, root;
test.beforeEach(() => { container = document.createElement('div'); document.body.append(container); root = createRoot(container); });
test.afterEach(async () => { await act(async () => root.unmount()); container.remove(); });
async function render(overrides = {}) { await act(async () => root.render(createElement(FamilyCareAnalytics, { trend, state: 'success', authorized: true, ...overrides }))); }
async function select(label) { const tab = [...container.querySelectorAll('[role=tab]')].find(node => node.textContent === label); assert.ok(tab); await act(async () => tab.click()); }
const cells = row => [...container.querySelectorAll('.care-table tbody > tr')][row].querySelectorAll('td');

test('due-only rates keep real 0%, missing doses and the server rate distinct in chart and table', async () => {
  await render();
  assert.deepEqual([...container.querySelectorAll('.care-chart-grid + text')].map(node => node.textContent), ['0%', '25%', '50%', '75%', '100%']);
  const points = container.querySelectorAll('.care-chart-day');
  assert.equal(points[0].querySelector('.care-chart-value').textContent, '0%');
  assert.equal(points[0].querySelector('.care-chart-bar'), null);
  assert.equal(points[1].querySelector('.care-chart-value').textContent, '—');
  assert.equal(points[1].querySelector('.care-chart-bar'), null);
  assert.equal(cells(0)[0].querySelector('[role=progressbar]').getAttribute('aria-valuenow'), '0');
  assert.equal(cells(0)[0].querySelector('i').style.width, '0%');
  assert.equal(cells(1)[0].textContent, '尚未有到期用藥');
  assert.equal(cells(1)[0].querySelector('[role=progressbar]'), null);
  assert.equal(cells(3)[0].querySelector('i').style.width, '100%');
  const serverRate = day('2026-11-28', { medication_adherence_rate: 49.9 });
  assert.equal(carePoints([serverRate], 'medication', {})[0].value, 49.9);
});

test('tabs share one chart, keep null water separate from zero, and support keyboard navigation', async () => {
  await render();
  await select('飲水');
  assert.equal(container.querySelectorAll('[role=tabpanel]').length, 1);
  assert.deepEqual([...container.querySelectorAll('.care-chart-value')].slice(0, 2).map(node => node.textContent), ['0', '—']);
  assert.equal(cells(0)[1].textContent, '0 ml');
  assert.equal(cells(1)[1].textContent, '—');
  const tab = container.querySelector('[role=tab][aria-selected=true]');
  await act(async () => tab.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })));
  assert.equal(container.querySelector('[role=tab][aria-selected=true]').textContent, '睡眠');
  assert.equal(document.activeElement.textContent, '睡眠');
});

test('sleep uses one source per day, preserves zero, and exposes source plus date in the tooltip', async () => {
  await render({ appleNights: { '2026-11-26': 7.4, '2026-11-27': 8 } });
  await select('睡眠');
  assert.equal(cells(0)[3].textContent, '0 小時本人回報');
  assert.equal(cells(1)[3].textContent, '—');
  assert.equal(cells(2)[3].textContent, '7.4 小時Apple 健康');
  assert.equal(cells(3)[3].textContent, '5.5 小時本人回報');
  await act(async () => container.querySelectorAll('.care-chart-hit')[2].dispatchEvent(new window.FocusEvent('focusin', { bubbles: true })));
  assert.match(container.querySelector('[role=tooltip]').textContent, /11\/26.*7.4 小時.*Apple 健康/);
});

test('activity only appears for real in-range step data and never turns gaps into zero', async () => {
  await render();
  assert.equal([...container.querySelectorAll('[role=tab]')].some(node => node.textContent === '活動量'), false);
  await render({ steps: [{ date: '2026-11-24', value: 0 }, { date: '2026-11-26', value: 3214 }] });
  await select('活動量');
  assert.deepEqual([...container.querySelectorAll('.care-chart-value')].map(node => node.textContent), ['0', '—', '3,214', '—']);
  assert.equal(container.querySelectorAll('.care-chart-bar').length, 1);
  await render({ steps: [] });
  assert.equal(container.querySelector('[role=tab][aria-selected=true]').textContent, '用藥完成率');
});

test('safety does not call absent reports safe; alert expansion shows only the matching Taipei date', async () => {
  const viewed = [];
  await render({ onViewAlert: id => viewed.push(id), alerts: [
    { id: 1, created_at: '2026-11-25T23:45:00Z', title: '當日警報', message: '已載入的事件內容', status: 'open' },
    { id: 2, created_at: '2026-11-26T17:00:00Z', title: '隔日警報', message: '不應列入當天', status: 'resolved' },
  ] });
  assert.equal(cells(1)[4].textContent, '尚未回報');
  assert.match(cells(2)[4].querySelector('.care-safety-help').textContent, /有求助回報/);
  assert.equal(cells(0)[5].querySelector('button'), null);
  assert.equal(cells(1)[5].textContent, '—');
  await act(async () => cells(2)[5].querySelector('button').click());
  const detail = container.querySelector('.care-alert-details');
  assert.match(detail.textContent, /當日警報.*當日共 2 件，目前已載入 1 件明細/s);
  assert.doesNotMatch(detail.textContent, /隔日警報/);
  await act(async () => [...detail.querySelectorAll('button')].find(node => node.textContent === '查看詳情').click());
  assert.deepEqual(viewed, [1]);
});

test('loading, error, denied categories and denied overview never expose values as missing zeros', async () => {
  for (const props of [{ state: 'loading' }, { state: 'error' }, { authorized: false }]) {
    await render(props);
    assert.equal(container.querySelector('.care-table'), null);
    assert.equal(container.querySelector('.care-chart-bar'), null);
  }
  const denied = Object.fromEntries(Object.keys(availability).map(key => [key, { available: false, has_data: false }]));
  await render({ trend: { ...trend, days: [day('2026-11-24', { availability: denied })] } });
  assert.equal(container.querySelector('.care-chart-bar'), null);
  assert.deepEqual([...cells(0)].map(cell => cell.textContent), Array(6).fill('未獲授權'));
});
