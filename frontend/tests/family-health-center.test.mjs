import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { FamilyHealthCenter, medicationDisplayStatus } = await import(await clientModuleUrl('../app/family-health-center.tsx'));

const permissions = { can_view_health: true, can_view_life_status: true, can_view_daily_summary: true };
const availability = {
  health: { available: true, has_data: true, reason: null },
  life_status: { available: true, has_data: true, reason: null },
  safety: { available: true, has_data: true, reason: null },
  alerts: { available: true, has_data: true, reason: null },
};
const summary = {
  medication_total: 3, medication_taken: 1, medication_pending: 1, medication_snoozed: 1, medication_missed: 0,
  hydration_total_ml: 650, meals_finished: 2, meals_partial: 0, meals_skipped: 0, sleep_hours: 7.5, discomfort_max_level: 0,
};
const day = (date, overrides = {}) => ({
  date, availability, medication_total: 2, medication_taken: 1, medication_pending: 1, medication_snoozed: 0,
  medication_missed: 0, medication_skipped: 0, medication_adherence_rate: 50,
  hydration_total_ml: 500, meals_finished: 2, meals_partial: 0, meals_skipped: 0, sleep_hours: 7,
  latest_check_in_status: 'safe', check_in_count: 1, need_help_count: 0, alerts_created: 0, ...overrides,
});
const trend = { days: Array.from({ length: 7 }, (_, index) => day(`2026-10-${String(24 + index).padStart(2, '0')}`)) };
const medicine = (overrides = {}) => ({ id: 1, recordId: 2, name: '長名稱測試藥物', dose: '一顆', time: '上午 8:00', scheduledAt: '2026-10-30T00:00:00Z', status: 'pending', instruction: '飯後服用', note: '', ...overrides });
const plan = { id: 1, senior_id: 3, active: true, created_at: '2026-10-01T00:00:00Z', name: '很長但必須完整換行顯示的有效用藥計畫名稱', dosage: '一顆', instruction: '完整注意事項必須保留且可以閱讀', reminder_times: ['08:00', '20:00'] };

async function render(overrides = {}) {
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  const props = {
    permissions, permissionState: 'ready', medicationLoadState: 'success', dailySummaryLoadState: 'success', weeklyTrendLoadState: 'success',
    medicines: [medicine()], medicationPlans: [plan], dailySummary: summary, weeklyTrend: trend, medicationSaving: false,
    onAddMedication() {}, onEditMedication() {}, onDisableMedication() {}, onRetry() {}, ...overrides,
  };
  await act(async () => root.render(createElement(FamilyHealthCenter, props)));
  return { container, async unmount() { await act(async () => root.unmount()); container.remove(); } };
}

test('pending medicine distinguishes future schedule from due confirmation without inventing missed state', () => {
  assert.deepEqual(medicationDisplayStatus(medicine({ scheduledAt: '2099-01-01T00:00:00Z' }), new Date('2026-10-30T00:00:00Z')), { key: 'upcoming', label: '尚未到服藥時間' });
  assert.deepEqual(medicationDisplayStatus(medicine({ scheduledAt: '2026-10-29T00:00:00Z' }), new Date('2026-10-30T00:00:00Z')), { key: 'pending', label: '尚待本人確認' });
  assert.deepEqual(medicationDisplayStatus(medicine({ status: 'missed' })), { key: 'missed', label: '已標示為漏服' });
});

test('family health center orders real summary, today data, plans and seven-day comparison', async () => {
  const view = await render();
  const text = view.container.textContent;
  assert.match(text, /健康、生活與用藥趨勢.*1 \/ 3 已服用.*需要留意.*2 項.*4 \/ 4 項有紀錄.*1 項/s);
  // 11-29: summary cards follow the mockup: ratio + ring for completion, labelled counts, one real-data line each.
  const notes = [...view.container.querySelectorAll('.family-health-summary article > p')].map(node => node.textContent);
  assert.deepEqual(notes, ['截至目前已到時間的藥', '待本人確認 1 項・稍後提醒 1 項', '四項都有紀錄', '很長但必須完整換行顯示的有效用藥計畫名稱']);
  const rings = [...view.container.querySelectorAll('.family-health-summary .family-health-ring > span')].map(node => node.textContent);
  assert.deepEqual(rings, ['33%', '100%']);
  assert.match(view.container.querySelector('.family-health-summary .attention').textContent, /需要留意待確認服藥2 項/);
  assert.ok(view.container.querySelector('.family-health-summary .attention').classList.contains('has-pending'));
  assert.doesNotMatch(text, /後端/);
  assert.match(text, /今日用藥.*今日生活回報.*有效用藥計畫.*照護趨勢/s);
  assert.match(text, /長名稱測試藥物.*很長但必須完整換行顯示的有效用藥計畫名稱.*完整注意事項必須保留且可以閱讀/s);
  assert.equal(view.container.querySelectorAll('.care-chart-day').length, 7);
  assert.equal(view.container.querySelectorAll('.family-health-trend-table tbody tr').length, 7);
  assert.equal(view.container.querySelectorAll('.family-health-plan-grid > article').length, 1);
  await view.unmount();
});

test('load failures remain distinct from zero and do not claim empty plans or progress', async () => {
  const view = await render({ medicationLoadState: 'error', dailySummaryLoadState: 'error', weeklyTrendLoadState: 'error', medicines: [], medicationPlans: [], dailySummary: null, weeklyTrend: null });
  const summaryCards = [...view.container.querySelectorAll('.family-health-summary article strong')].map(node => node.textContent);
  assert.deepEqual(summaryCards, ['資料讀取失敗', '資料讀取失敗', '資料讀取失敗', '資料讀取失敗']);
  assert.match(view.container.textContent, /暫時無法取得今日用藥.*暫時無法取得生活回報.*暫時無法取得用藥計畫.*暫時無法取得七日趨勢/s);
  assert.doesNotMatch(view.container.textContent, /目前沒有有效用藥計畫|今日無已到期項目/);
  await view.unmount();
});

test('unauthorized family sees explicit restrictions and no medication management actions', async () => {
  const view = await render({ permissions: { can_view_health: false, can_view_life_status: false, can_view_daily_summary: false }, medicines: [], medicationPlans: [], dailySummary: null, weeklyTrend: null });
  assert.match(view.container.textContent, /未獲授權查看健康與用藥.*未獲授權查看生活回報.*未獲授權管理用藥計畫.*未獲授權查看七日趨勢/s);
  assert.equal([...view.container.querySelectorAll('button')].some(button => /編輯|停用|新增用藥/.test(button.textContent)), false);
  await view.unmount();
});

test('successful empty data stays neutral and a day without due medication is not rendered as zero percent', async () => {
  const noMedicationDay = day('2026-10-24', {
    availability: { ...availability, health: { available: true, has_data: false, reason: null }, life_status: { available: true, has_data: false, reason: null } },
    medication_total: 0, medication_taken: 0, medication_pending: 0, medication_adherence_rate: null,
    hydration_total_ml: null, meals_finished: null, meals_partial: null, meals_skipped: null, sleep_hours: null,
  });
  const emptySummary = { medication_total: 0, medication_taken: 0, medication_pending: 0, medication_snoozed: 0, medication_missed: 0, hydration_total_ml: null, meals_finished: null, meals_partial: null, meals_skipped: null, sleep_hours: null, discomfort_max_level: null };
  const view = await render({ medicines: [], medicationPlans: [], dailySummary: emptySummary, weeklyTrend: { days: [noMedicationDay, ...trend.days.slice(1)] } });
  assert.match(view.container.textContent, /今日無已到期項目.*目前無待確認項目.*0 \/ 4 項有紀錄.*0 項/s);
  const noDataDay = view.container.querySelector('.care-chart-day');
  assert.equal(noDataDay.querySelector('.care-chart-value').textContent, '—');
  assert.match(noDataDay.querySelector('[role=button]').getAttribute('aria-label'), /尚未有到期用藥/);
  assert.doesNotMatch(noDataDay.querySelector('[role=button]').getAttribute('aria-label'), /0%/);
  assert.equal(noDataDay.querySelector('.care-chart-bar'), null);
  await view.unmount();
});
