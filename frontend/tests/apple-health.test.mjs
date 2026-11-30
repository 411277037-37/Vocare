import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

// Synthetic Apple 健康 responses only; nothing here stands for a real person's health record.
const window = new Window({ url: 'http://localhost:5173/' });
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: window.navigator });
const { act, createElement, useState } = await import('react');
const { createRoot } = await import('react-dom/client');
const { qrMatrix } = await import(await clientModuleUrl('../app/qr-code.ts'));
const apple = await import(await clientModuleUrl('../app/apple-health.tsx'));
const { FamilyHealthCenter } = await import(await clientModuleUrl('../app/family-health-center.tsx'));
const { vocareApi } = await import(await clientModuleUrl('../app/vocare-api.ts'));

const session = { role: 'family', profileId: 8, accessToken: 'apple-test' };
const senior = { role: 'senior', profileId: 3, accessToken: 'apple-senior' };
let host, root, calls, responses;
const connection = (synced) => ({ id: 1, device_name: '測試 iPhone', connection_status: 'active', connected_at: '2026-11-29T00:00:00Z', last_synced_at: synced, revoked_at: null, scopes: { metrics: ['steps', 'heart_rate', 'sleep_analysis', 'systolic_blood_pressure', 'diastolic_blood_pressure'], companion_summary: false }, unavailable_metrics: [] });
const status = (state, synced = '2026-11-29T01:00:00Z', lastSync = null) => ({ provider: 'apple_health', state, connection: state === 'not_connected' ? null : connection(synced), last_sync: lastSync, can_manage: false, sync_url: 'https://vocare.example/api/v1/health/apple/sync' });
const empty = { state: 'no_data', value: null };
const summary = (overrides = {}) => ({
  connected: true, connection: connection('2026-11-29T01:00:00Z'), last_synced_at: '2026-11-29T01:00:00Z', generated_at: '2026-11-29T02:00:00Z', timezone: 'Asia/Taipei',
  metrics: {
    steps: { ...empty, unit: '步', measured_at: null, sources: [], trend: [] },
    heart_rate: { ...empty, unit: 'bpm', measured_at: null, source: null, trend: [] },
    sleep: { state: 'no_data', hours: null, unit: '小時', night_of: '2026-11-29', start: null, end: null, stages: {}, source: null, in_bed_only: false },
    blood_pressure: { state: 'no_data', systolic: null, diastolic: null, unit: 'mmHg', measured_at: null, source: null, unpaired: false },
    ...overrides,
  },
});

test.beforeEach(() => {
  calls = []; responses = {};
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options });
    const key = Object.keys(responses).find(path => url.includes(path) && (responses[path].method ?? 'GET') === (options.method ?? 'GET'));
    if (!key) throw new Error(`Unexpected request: ${options.method ?? 'GET'} ${url}`);
    const { status: code = 200, body } = responses[key];
    return Response.json(typeof body === 'function' ? body() : body, { status: code });
  };
  host = document.createElement('div'); document.body.append(host); root = createRoot(host);
});
test.afterEach(async () => { await act(async () => root.unmount()); host.remove(); document.body.innerHTML = ''; });

function SyncHarness({ who = session, onSynced }) {
  const health = apple.useAppleHealth(who, 3, true);
  return createElement(apple.AppleHealthSyncButton, { session: who, seniorId: 3, health, onSynced });
}
const settle = () => act(async () => { for (let i = 0; i < 5; i++) await new Promise(resolve => setTimeout(resolve, 0)); });
const button = (text) => [...document.querySelectorAll('button')].find(element => element.textContent.includes(text));

test('the QR encoder draws finder patterns and fits a pairing URL', () => {
  const matrix = qrMatrix('https://vocare.example/#apple-health-pair=' + 'a'.repeat(43));
  assert.equal(matrix.length % 4, 1);
  for (const [x, y] of [[0, 0], [matrix.length - 7, 0], [0, matrix.length - 7]]) {
    assert.ok(matrix[y][x] && matrix[y + 6][x + 6] && !matrix[y + 1][x + 1] && matrix[y + 3][x + 3]);
  }
  assert.throws(() => qrMatrix('x'.repeat(500)), /too long/);
});

test('not connected: 同步健康資料 opens the QR made from the real pairing response', async () => {
  responses = {
    '/health/apple/status': { body: status('not_connected') },
    '/health/summary': { body: { ...summary(), connected: false, connection: null } },
    '/health/apple/pair': { method: 'POST', status: 201, body: { pairing_id: '00000000-0000-4000-8000-000000000001', pairing_url: 'https://vocare.example/#apple-health-pair=' + 'b'.repeat(43),
      pairing_code: '4F7K-9Q2M', activation_url: 'https://vocare.example/api/v1/health/apple/shortcut/activate?code=4F7K9Q2M',
      shortcut_run_url: 'shortcuts://run-shortcut?name=VoCare%20Health%20Sync&input=text&text=' + encodeURIComponent('https://vocare.example/api/v1/health/apple/shortcut/activate?code=4F7K9Q2M'),
      shortcut_install_url: 'https://www.icloud.com/shortcuts/0123456789abcdef', expires_at: new Date(Date.now() + 600_000).toISOString(), expires_in_seconds: 600 } },
  };
  await act(async () => root.render(createElement(SyncHarness)));
  await settle();
  await act(async () => button('同步健康資料').click());
  await settle();
  const post = calls.find(call => call.options.method === 'POST');
  assert.deepEqual(JSON.parse(post.options.body), { senior_id: 3 });
  const dialog = document.querySelector('.apple-health-dialog');
  assert.match(dialog.textContent, /連結 Apple 健康.*連結 iPhone 與 Apple Watch 的健康資料/s);
  assert.ok(dialog.querySelector('svg[role="img"][aria-label*="QR Code"] path').getAttribute('d').length > 100);
  assert.match(dialog.textContent, /剩餘 (9|10):\d\d/);
  assert.match(dialog.textContent, /等待 iPhone 完成配對/);
  assert.match(dialog.textContent, /VoCare Health Sync/);
  // One QR opens the installed Shortcut with the code, the other installs it; the code can also be typed.
  assert.equal(dialog.querySelector('.apple-health-code').textContent, '4F7K-9Q2M');
  assert.equal(dialog.querySelectorAll('svg.apple-health-qr').length, 2);
  assert.match(dialog.textContent, /安裝「VoCare Health Sync」捷徑（只要一次）.*掃描左邊的 QR Code.*允許讀取健康資料/s);
});

test('connected: a refresh with nothing new tells the family to run the iPhone Shortcut', async () => {
  responses = { '/health/apple/status': { body: status('connected') }, '/health/summary': { body: summary() } };
  await act(async () => root.render(createElement(SyncHarness)));
  await settle();
  await act(async () => button('同步健康資料').click());
  await settle();
  assert.equal(calls.filter(call => call.url.includes('/health/apple/status')).length, 2);
  assert.match(document.querySelector('.apple-health-sync-notice').textContent, /iPhone 還沒有上傳新資料.*VoCare Health Sync/);
  assert.equal(calls.some(call => call.options.method === 'POST'), false);
});

test('connected: newer data shows success with the last sync time; a failure keeps the old data', async () => {
  let synced = '2026-11-29T01:00:00Z';
  responses = { '/health/apple/status': { body: () => status('connected', synced) }, '/health/summary': { body: summary() } };
  await act(async () => root.render(createElement(SyncHarness)));
  await settle();
  synced = '2026-11-29T02:30:00Z';
  await act(async () => button('同步健康資料').click());
  await settle();
  assert.match(document.querySelector('.apple-health-sync-notice.is-success').textContent, /已更新 Apple 健康資料・最後同步 11\/29\s10:30/);
  responses['/health/apple/status'] = { status: 503, body: { detail: 'down' } };
  await act(async () => button('同步健康資料').click());
  await settle();
  const notice = document.querySelector('.apple-health-sync-notice.is-error');
  assert.match(notice.textContent, /同步失敗，已保留原有資料/);
  assert.ok(button('重新同步'));
});

test('without the separate Apple 健康 grant the family sees why, not an empty page', async () => {
  responses = { '/health/apple/status': { status: 403, body: { detail: '長者尚未授權查看這項資料' } }, '/health/summary': { status: 403, body: {} } };
  await act(async () => root.render(createElement(SyncHarness)));
  await settle();
  await act(async () => button('同步健康資料').click());
  assert.match(document.querySelector('.apple-health-dialog').textContent, /尚未分享 Apple 健康資料.*家人與分享/s);
  assert.equal(calls.some(call => call.options.method === 'POST'), false);
});

test('the iPhone page sends the senior\'s choices once and shows the credential only after confirmation', async () => {
  responses = { '/health/apple/pair/confirm': { method: 'POST', status: 201, body: { connection_id: 1, device_name: '測試 iPhone', connected_at: '2026-11-29T01:00:00Z', scopes: { metrics: ['steps'], companion_summary: false }, sync_token: 'vch_synthetic-token-for-tests', sync_url: 'https://vocare.example/api/v1/health/apple/sync' } } };
  await act(async () => root.render(createElement(apple.AppleHealthPairPage, { session: senior, token: 'c'.repeat(43), onDone() {} })));
  assert.doesNotMatch(host.textContent, /vch_/);
  for (const label of ['心率', '睡眠', '血壓']) {
    const box = [...host.querySelectorAll('.apple-health-choices label')].find(item => item.textContent.includes(label)).querySelector('input');
    await act(async () => box.click());
  }
  await act(async () => button('同意並連結').click());
  await settle();
  const body = JSON.parse(calls.at(-1).options.body);
  assert.deepEqual(body, { pairing_token: 'c'.repeat(43), device_name: 'iPhone', metrics: ['steps'], companion_summary: false });
  assert.match(host.textContent, /已連結這支 iPhone.*vch_synthetic-token-for-tests.*之後怎麼同步/s);
});

test('the iPhone page explains an expired QR and refuses a family account', async () => {
  responses = { '/health/apple/pair/confirm': { method: 'POST', status: 410, body: { detail: 'expired' } } };
  await act(async () => root.render(createElement(apple.AppleHealthPairPage, { session: senior, token: 'd'.repeat(43), onDone() {} })));
  await act(async () => button('同意並連結').click());
  await settle();
  assert.match(host.querySelector('[role="alert"]').textContent, /已過期，請回到電腦重新產生/);
  await act(async () => root.render(createElement(apple.AppleHealthPairPage, { session, token: 'd'.repeat(43), onDone() {} })));
  assert.match(host.textContent, /請用長者本人的帳號/);
  assert.equal(apple.readPairToken('#apple-health-pair=' + 'e'.repeat(43)), 'e'.repeat(43));
  assert.equal(apple.readPairToken('#other=1'), null);
});

test('Apple 健康 sleep updates the 睡眠 item once; other readings are shown but not counted', async () => {
  const daily = { medication_total: 0, medication_taken: 0, medication_pending: 0, medication_snoozed: 0, medication_missed: 0, hydration_total_ml: 300, meals_finished: null, meals_partial: null, meals_skipped: null, sleep_hours: null, discomfort_max_level: null };
  const device = summary({
    sleep: { state: 'ok', hours: 6.7, unit: '小時', night_of: '2026-11-29', start: '2026-11-28T15:00:00Z', end: '2026-11-28T22:00:00Z', stages: { deep: 60 }, source: 'Apple Watch', in_bed_only: false },
    steps: { state: 'ok', value: 3214, unit: '步', measured_at: '2026-11-29T01:30:00Z', sources: ['iPhone'], trend: [] },
    blood_pressure: { state: 'stale', systolic: 128, diastolic: 82, unit: 'mmHg', measured_at: '2026-10-20T00:10:00Z', source: 'Cuff', unpaired: false },
  });
  await act(async () => root.render(createElement(FamilyHealthCenter, {
    permissions: { can_view_health: true, can_view_life_status: true, can_view_daily_summary: true }, permissionState: 'ready',
    medicationLoadState: 'success', dailySummaryLoadState: 'success', weeklyTrendLoadState: 'success', medicines: [], medicationPlans: [],
    dailySummary: daily, weeklyTrend: { days: [] }, medicationSaving: false, onAddMedication() {}, onEditMedication() {}, onDisableMedication() {}, onRetry() {},
    deviceHealth: device, healthSync: createElement('button', { type: 'button', className: 'family-health-sync' }, '同步健康資料'),
  })));
  const actions = host.querySelector('.family-health-heading-actions');
  assert.deepEqual([...actions.querySelectorAll('button')].map(node => node.textContent), ['新增用藥', '同步健康資料']);
  const sleep = [...host.querySelectorAll('.family-health-life-list article')].find(node => node.textContent.includes('睡眠'));
  assert.match(sleep.textContent, /6\.7 小時Apple 健康/);
  assert.doesNotMatch(sleep.textContent, /\d{2}:\d{2}–\d{2}:\d{2}/); // no 入睡–起床 times (11-30)
  assert.match(host.querySelector('.family-health-summary .life').textContent, /2 \/ 4 項有紀錄/);
  const readings = host.querySelector('.family-health-device').textContent;
  assert.match(readings, /今日步數3,214步.*最近血壓128\/82mmHg.*較早的量測/s);
  assert.doesNotMatch(readings, /心率/);
});

test('the pairing dialog says why no QR was made instead of a generic error', async () => {
  for (const [code, body, expected] of [
    [404, { detail: 'Not Found' }, /還沒有 Apple 健康配對服務（HTTP 404）.*重新啟動後端/],
    [503, { error: { message: '配對網址目前是本機位址（localhost），iPhone 打不開。' } }, /本機位址（localhost），iPhone 打不開。（HTTP 503）/],
  ]) {
    responses = { '/health/apple/pair': { method: 'POST', status: code, body } };
    await act(async () => root.render(createElement(apple.AppleHealthPairDialog, { session, seniorId: 3, onClose() {}, onConnected() {} })));
    await settle();
    const alert = document.querySelector('.apple-health-dialog [role="alert"]');
    assert.match(alert.textContent, expected);
    assert.equal(document.querySelector('.apple-health-qr'), null);
    assert.ok(button('重新產生 QR Code'));
    await act(async () => root.render(createElement('div')));
  }
});

test('a sync that reached VoCare without samples is not reported as an update', async () => {
  let synced = '2026-11-29T01:00:00Z', lastSync = null;
  responses = { '/health/apple/status': { body: () => status('connected', synced, lastSync) }, '/health/summary': { body: summary() } };
  await act(async () => root.render(createElement(SyncHarness)));
  await settle();
  synced = '2026-11-29T15:46:34Z';
  lastSync = { status: 'success', created_at: synced, imported: 0, duplicates: 0, rejected: 0, error: '沒有收到樣本：samples（文字，0 行）' };
  await act(async () => button('同步健康資料').click());
  await settle();
  const notice = document.querySelector('.apple-health-sync-notice');
  assert.match(notice.textContent, /iPhone 有連上.*沒有送來任何健康樣本：收到 samples（文字，0 行）/);
  assert.doesNotMatch(notice.textContent, /已更新/);
});

test('just after midnight the readings show yesterday labelled as yesterday, never as today', async () => {
  const yesterday = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date(Date.now() - 86_400_000));
  const device = summary({ steps: { state: 'no_data', value: null, unit: '步', measured_at: null, sources: [], trend: [{ date: '2026-01-01', value: 10 }, { date: yesterday, value: 6234 }] } });
  assert.equal(apple.yesterdaySteps(device), 6234);
  await act(async () => root.render(createElement(FamilyHealthCenter, {
    permissions: { can_view_health: true, can_view_life_status: true, can_view_daily_summary: true }, permissionState: 'ready',
    medicationLoadState: 'success', dailySummaryLoadState: 'success', weeklyTrendLoadState: 'success', medicines: [], medicationPlans: [],
    dailySummary: null, weeklyTrend: { days: [] }, medicationSaving: false, onAddMedication() {}, onEditMedication() {}, onDisableMedication() {}, onRetry() {},
    deviceHealth: device,
  })));
  const readings = host.querySelector('.family-health-device').textContent;
  assert.match(readings, /昨天步數6,234步.*今天還沒有步數資料/s);
  assert.doesNotMatch(readings, /今日步數/);
});

test('the 7-day table fills nights without a self report from Apple 健康, labelled; no record stays 尚無紀錄', async () => {
  const availability = { health: { available: true, has_data: true }, life_status: { available: true, has_data: true }, safety: { available: true, has_data: true }, alerts: { available: true, has_data: true } };
  const day = (date, sleep_hours) => ({ date, availability, medication_total: 0, medication_taken: 0, medication_adherence_rate: null, hydration_total_ml: null, meals_finished: null, meals_partial: null, meals_skipped: null, sleep_hours, check_in_count: 0, alerts_created: 0 });
  const history = { days: [{ date: '2026-11-28', steps: 100, sleep_hours: 6.7 }, { date: '2026-11-29', steps: 200, sleep_hours: null }, { date: '2026-11-30', steps: null, sleep_hours: 7.1 }], heart_rate: [], blood_pressure: [], timezone: 'Asia/Taipei' };
  const nights = apple.appleNightlySleep(history);
  assert.deepEqual(nights, { '2026-11-28': 6.7, '2026-11-30': 7.1 });
  await act(async () => root.render(createElement(FamilyHealthCenter, {
    permissions: { can_view_health: true, can_view_life_status: true, can_view_daily_summary: true }, permissionState: 'ready',
    medicationLoadState: 'success', dailySummaryLoadState: 'success', weeklyTrendLoadState: 'success', medicines: [], medicationPlans: [],
    dailySummary: null, weeklyTrend: { days: [day('2026-11-28', null), day('2026-11-29', null), day('2026-11-30', 5.5)] }, medicationSaving: false,
    onAddMedication() {}, onEditMedication() {}, onDisableMedication() {}, onRetry() {}, appleNights: nights,
  })));
  const cells = [...host.querySelectorAll('.family-health-trend-table tbody tr')].map(row => row.querySelectorAll('td')[3].textContent);
  assert.deepEqual(cells, ['6.7 小時Apple 健康', '—', '5.5 小時本人回報']);
});

test('sync re-fetches care endpoints and updates the active chart and daily table together', async () => {
  const date = '2026-11-29';
  const availability = Object.fromEntries(['health', 'life_status', 'safety', 'alerts'].map(key => [key, { available: true, has_data: true }]));
  const before = { date, availability, medication_total: 2, medication_taken: 1, medication_adherence_rate: 50,
    hydration_total_ml: 250, sleep_hours: null, meals_finished: null, meals_partial: null, meals_skipped: null, check_in_count: 0, alerts_created: 0 };
  let latest = false;
  responses = {
    '/health/apple/status': { body: () => status('connected', latest ? '2026-11-29T02:00:00Z' : '2026-11-29T01:00:00Z') },
    '/health/summary': { body: summary() },
    '/health/history': { body: () => ({ days: [{ date, sleep_hours: latest ? 7.4 : null, steps: null }], timezone: 'Asia/Taipei' }) },
    '/seniors/3/daily-summary': { body: () => ({ ...before, hydration_total_ml: latest ? 800 : 250 }) },
    '/seniors/3/weekly-trend': { body: () => ({ start_date: date, end_date: date, days: [{ ...before, hydration_total_ml: latest ? 800 : 250 }] }) },
  };
  function CareSyncHarness() {
    const health = apple.useAppleHealth(session, 3, true);
    const [daily, setDaily] = useState(before);
    const [trend, setTrend] = useState({ start_date: date, end_date: date, days: [before] });
    const refreshCare = async () => {
      const [nextDaily, nextTrend] = await Promise.all([vocareApi.dailySummary(session, 3, date), vocareApi.weeklyTrend(session, 3, date)]);
      setDaily(nextDaily); setTrend(nextTrend);
    };
    return createElement(FamilyHealthCenter, {
      permissions: { can_view_health: true, can_view_life_status: true, can_view_daily_summary: true, can_view_device_health: true }, permissionState: 'ready',
      medicationLoadState: 'success', dailySummaryLoadState: 'success', weeklyTrendLoadState: 'success', medicines: [], medicationPlans: [], medicationSaving: false,
      dailySummary: daily, weeklyTrend: trend, appleNights: apple.appleNightlySleep(health.history), deviceHealth: health.summary,
      onAddMedication() {}, onEditMedication() {}, onDisableMedication() {}, onRetry() {},
      healthSync: createElement(apple.AppleHealthSyncButton, { session, seniorId: 3, health, onSynced: refreshCare }),
    });
  }
  await act(async () => root.render(createElement(CareSyncHarness)));
  await settle();
  await act(async () => [...host.querySelectorAll('[role=tab]')].find(node => node.textContent === '睡眠').click());
  assert.equal(host.querySelector('.care-chart-value').textContent, '—');
  latest = true; calls.length = 0;
  await act(async () => button('同步健康資料').click());
  await settle();
  for (const endpoint of ['/health/history', '/daily-summary', '/weekly-trend']) assert.ok(calls.some(call => call.url.includes(endpoint)), endpoint);
  assert.equal(host.querySelector('[role=tab][aria-selected=true]').textContent, '睡眠');
  assert.equal(host.querySelector('.care-chart-value').textContent, '7.4');
  const cells = host.querySelector('.care-table tbody tr').querySelectorAll('td');
  assert.equal(cells[1].textContent, '800 ml');
  assert.equal(cells[3].textContent, '7.4 小時Apple 健康');
});

test('care refresh failure after Apple sync has an explicit retry notice', async () => {
  responses = { '/health/apple/status': { body: status('connected') }, '/health/summary': { body: summary() } };
  await act(async () => root.render(createElement(SyncHarness, { onSynced: async () => { throw new Error('care service unavailable'); } })));
  await settle();
  await act(async () => button('同步健康資料').click());
  await settle();
  assert.match(host.querySelector('.apple-health-sync-notice').textContent, /已取得 Apple 健康資料，照護資料暫時無法重新整理/);
  assert.ok(button('重新同步'));
});
