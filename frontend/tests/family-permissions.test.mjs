import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { default: AuthenticatedPage } = await import(await clientModuleUrl('../app/page.tsx'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));

const location = { id: 1, senior_id: 3, latitude: 23.45678, longitude: 121.23456, accuracy_m: 18, captured_at: '2026-09-16T01:02:03Z', received_at: '2026-09-16T01:03:00Z', source: 'network', client_event_id: 'test-location' };
const device = { id: 2, senior_id: 3, battery_percent: 37, is_charging: true, network_type: 'cellular', app_version: '2.3.4', captured_at: location.captured_at, received_at: location.received_at, client_event_id: 'test-device' };
let healthSettings, holdSettings, oldSettingsResponses;
let root, container, permissions, calls, empty, forbidden, held, release, accountId;
let overviewSummary, overviewReminders, overviewMessages, overviewAlerts, overviewCheckIns, overviewMedications, overviewMedicationSchedule, overviewWaterTotal, overviewWaterRows;
let bound = true, role = "senior", patchStatus = 200, getStatus = 200, membersFail = false, holdPatch = false, releasePatch, checkInPostFail = false, checkInGetFail = false, alertsGetFail = false, medicationsGetFail = false, dailySummaryGetFail = false, settingsGetFail = false, accessLogsGetFail = false;
function installFetch() {
  globalThis.fetch = async (url, options) => {
    calls.push({ url: String(url), options });
    if (url.endsWith('/auth/config')) return Response.json({ demo_mode: false });
    if (url.endsWith('/auth/me')) return Response.json({ account_id: accountId, profile_id: role === 'senior' ? 3 : 8, role, email: 'test@example.com', name: role === 'senior' ? '測試長者' : '測試家屬', email_verified: true, is_demo: false });
    if (url.endsWith('/auth/logout')) return new Response(null, { status: 204 });
    if (url.endsWith('/auth/refresh') || url.endsWith('/auth/login')) return Response.json({ access_token: 'test' });
    if (url.endsWith('/seniors')) return Response.json([{ id: 3, name: '測試長者' }]);
    if (url.includes('/family-members?')) return membersFail ? new Response('{}', {status: 403}) : Response.json(bound ? [{ id: 8, name: '測試家屬' }] : []);
    if (url.includes('/family-links/')) {
      if (options?.method === 'PATCH') {
        if (holdPatch) await new Promise(resolve => { releasePatch = resolve; });
        if (patchStatus !== 200) return Response.json({error: {message: 'API PostgreSQL Token private-response-payload traceback'}}, {status: patchStatus});
        permissions = {...permissions, ...JSON.parse(options.body)};
      }
      if (options?.method !== 'PATCH' && getStatus !== 200) return Response.json({error: {message: 'FamilyLink HTTP 403 private-response-payload'}}, {status: getStatus});
      const snapshot = {...permissions};
      if (held && options?.method !== 'PATCH') await new Promise(resolve => release.push(resolve));
      return Response.json(snapshot);
    }
    if (/locations\?|device-status/.test(url)) {
      if (held) await new Promise(resolve => release.push(resolve));
      if (forbidden) return Response.json({ error: { message: '長者尚未授權' } }, { status: 403 });
      return Response.json(url.includes('/locations?') ? (empty ? [] : [location]) : (empty ? null : device));
    }
    if (url.endsWith('/life-statuses') && options?.method === 'POST') {
      const body = JSON.parse(options.body); const row = {id: overviewWaterRows.length + 1, ...body};
      overviewWaterRows.push(row); overviewWaterTotal += body.amount_ml; return Response.json(row, {status: 201});
    }
    if (url.includes('/seniors/3/water-intake/') && options?.method === 'DELETE') {
      const row = overviewWaterRows.pop(); if (row) overviewWaterTotal -= row.amount_ml;
      return Response.json({senior_id: 3, total_ml: overviewWaterTotal, undo_id: overviewWaterRows.at(-1)?.id ?? null, report_date: '2026-10-16', day_ends_at: new Date(Date.now() + 3600000).toISOString()});
    }
    if (url.endsWith('/seniors/3/water-intake')) return Response.json({senior_id: 3, total_ml: overviewWaterTotal, undo_id: overviewWaterRows.at(-1)?.id ?? null, report_date: '2026-10-16', day_ends_at: new Date(Date.now() + 3600000).toISOString()});
    if (url.includes('/daily-summary?')) return dailySummaryGetFail ? Response.json({error: {message: 'synthetic summary failure'}}, {status: 503}) : Response.json(overviewSummary);
    if (url.endsWith('/seniors/3/medications')) return medicationsGetFail ? Response.json({error: {message: 'synthetic medications failure'}}, {status: 503}) : Response.json(overviewMedications);
    if (url.includes('/seniors/3/medication-schedule?')) return medicationsGetFail ? Response.json({error: {message: 'synthetic schedule failure'}}, {status: 503}) : Response.json(overviewMedicationSchedule);
    if (url.includes('/weekly-trend')) return Response.json(null);
    if (url.includes('/reminders?')) return Response.json(overviewReminders);
    if (url.includes('/messages?')) return Response.json(overviewMessages);
    if (/\/alerts\/\d+$/.test(String(url)) && options?.method === 'PATCH') {
      const id = Number(String(url).split('/').at(-1));
      const body = JSON.parse(options.body);
      overviewAlerts = overviewAlerts.map(alert => alert.id === id ? {...alert, status: body.status, handled_by_family_member_id: body.family_member_id, handled_at: '2026-10-25T05:00:00Z'} : alert);
      return Response.json(overviewAlerts.find(alert => alert.id === id));
    }
    if (url.endsWith('/seniors/3/alerts')) return alertsGetFail ? Response.json({error: {message: 'synthetic alerts read failure'}}, {status: 503}) : Response.json(overviewAlerts);
    if (url.endsWith('/check-ins') && options?.method === 'POST') {
      if (checkInPostFail) return Response.json({error: {message: 'synthetic failure'}}, {status: 503});
      const body = JSON.parse(options.body);
      const row = {id: 800 + overviewCheckIns.length, ...body, checked_at: '2026-10-25T03:00:00Z'};
      overviewCheckIns = [row, ...overviewCheckIns];
      return Response.json(row, {status: 201});
    }
    if (url.includes('/seniors/3/check-ins?')) return checkInGetFail ? Response.json({error: {message: 'synthetic read failure'}}, {status: 503}) : Response.json(overviewCheckIns);
    if (url.endsWith('/seniors/3/daily-self-report')) return Response.json({
      senior_id: 3, report_date: '2026-10-16', day_ends_at: new Date(Date.now() + 3600000).toISOString(),
      sleep_status: null, physical_status: null, has_eaten: null,
    });
    if (url.includes('/access-logs?')) return accessLogsGetFail ? Response.json({error:{message:'synthetic access log failure'}},{status:503}) : Response.json([]);
    if (url.endsWith('/settings')) {
      if (!options?.method && settingsGetFail) return Response.json({error:{message:'synthetic settings failure'}},{status:503});
      if (options?.method === 'PATCH') healthSettings = {...healthSettings, ...JSON.parse(options.body)};
      const snapshot = {...healthSettings};
      if (holdSettings && options?.method !== 'PATCH') await new Promise(resolve => oldSettingsResponses.push(resolve));
      return Response.json(snapshot);
    }
    return Response.json([]);
  };
}
async function mount(expand = true) {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  await click('設定與隱私');
  if (expand) for (const button of container.querySelectorAll('.permission-group-toggle')) await act(async () => button.click());
}
async function click(label) {
  const button = [...container.querySelectorAll('button')].find(b => b.getAttribute('aria-label') === label || b.textContent.includes(label));
  assert.ok(button, label); await act(async () => button.click());
}
const switches = () => [...container.querySelectorAll('[data-family-permissions] button[aria-pressed]')];
async function refresh() { await act(async () => window.dispatchEvent(new window.Event('focus'))); }
const patches = () => calls.filter(c => c.options?.method === 'PATCH');
test.beforeEach(async () => {
  healthSettings = {height_cm: 170, weight_kg: 50, camera_enabled: false, microphone_enabled: false, updated_at: '2026-09-21T00:00:00Z'};
  holdSettings = false; oldSettingsResponses = [];
  accountId = 7; bound = true; role = "senior"; patchStatus = 200; getStatus = 200; membersFail = false; holdPatch = false; releasePatch = undefined; checkInPostFail = false; checkInGetFail = false; alertsGetFail = false; medicationsGetFail = false; dailySummaryGetFail = false; settingsGetFail = false; accessLogsGetFail = false;
  window.happyDOM.setURL('http://localhost:5173/');
  permissions = {};
  overviewSummary = null; overviewReminders = []; overviewMessages = []; overviewAlerts = []; overviewCheckIns = []; overviewMedications = []; overviewMedicationSchedule = []; overviewWaterTotal = 0; overviewWaterRows = [];
  calls = []; empty = false; forbidden = false; held = false; release = [];
  installFetch(); await auth.loginAccount('test@example.com', 'test-password'); calls = []; container = document.createElement('div'); document.body.append(container); root = createRoot(container);
});
test.afterEach(async () => { await act(async () => root.unmount()); container.remove(); await window.happyDOM.abort(); });
test('unbound senior sees explicit message instead of ten disabled switches', async () => {
  bound = false; await mount();
  assert.match(container.textContent, /目前還沒有已連結的家人/);
  assert.equal(calls.filter(c => c.url.includes('/family-links/')).length, 0);
});

test('bound senior can save all ten permissions with correct identity, body and token', async () => {
  await mount();
  assert.equal(switches().length, 10);
  const fields = ['can_view_health', 'can_view_schedule', 'can_view_life_status', 'can_view_daily_summary', 'can_view_device_health', 'can_view_safety_status', 'can_receive_alerts', 'can_view_device', 'can_view_location', 'can_use_messages'];
  assert.ok(calls.some(c => c.url.endsWith('/family-members?senior_id=3')));
  assert.ok(calls.some(c => c.url.endsWith('/family-links/3/8')));
  for (let i = 0; i < fields.length; i++) {
    assert.equal(switches()[i].disabled, false);
    await act(async () => switches()[i].click());
    const request = patches().at(-1);
    assert.equal(request.url, '/api/v1/family-links/3/8');
    assert.deepEqual(JSON.parse(request.options.body), {[fields[i]]: true});
    assert.equal(request.options.headers.Authorization, 'Bearer test');
    assert.equal(switches()[i].getAttribute('aria-pressed'), 'true');
    await refresh();
    assert.equal(switches()[i].getAttribute('aria-pressed'), 'true');
  }
  assert.equal(patches().length, 10);
});
for (const status of [403, 404]) test(`PATCH ${status} preserves state and displays error`, async () => {
  permissions.can_view_health = true; await mount(); patchStatus = status;
  await act(async () => switches()[0].click());
  assert.equal(switches()[0].getAttribute('aria-pressed'), 'true');
  assert.match(container.querySelector('[role="alert"]').textContent, /分享設定沒有變更，請稍後再試/);
  assert.doesNotMatch(container.textContent, /private-response-payload|PostgreSQL|Token|traceback|API/);
});
test('PATCH 401 uses existing session refresh then safely expires protected UI', async () => {
  await mount(); patchStatus = 401;
  await act(async () => switches()[0].click());
  assert.match(container.textContent, /歡迎來到 VoCare/);
  assert.equal(container.querySelector('[data-family-permissions]'), null);
});
const familyPermissionFields = [
  'can_view_health', 'can_view_schedule', 'can_view_life_status',
  'can_view_safety_status', 'can_receive_alerts', 'can_use_messages',
  'can_view_device', 'can_view_location', 'can_view_daily_summary', 'can_view_device_health',
];
const completeFamilyPermissions = enabled => Object.fromEntries(familyPermissionFields.map(field => [field, enabled]));
async function openFamilyAccess() {
  role = 'family';
  await act(async () => root.render(createElement(AuthenticatedPage)));
  assert.ok(container.querySelector('.family-portal'));
  assert.match(container.textContent, /家屬照護中心/);
  await click('授權與紀錄');
  return container.querySelector('.family-access-center');
}

test('family access center is read only and groups all ten real permission fields', async () => {
  permissions = {
    ...completeFamilyPermissions(false),
    can_view_health: true,
    can_view_schedule: true,
    can_view_safety_status: true,
    can_use_messages: true,
  };
  const center = await openFamilyAccess();
  assert.ok(center);
  assert.match(center.textContent, /已授權 4 \/ 10 項/);
  assert.deepEqual([...center.querySelectorAll('.family-access-group h3')].map(node => node.textContent), [
    '健康與日常照護', '安全與裝置', '家庭互動與總覽',
  ]);
  assert.equal(center.querySelectorAll('.family-access-status').length, 10);
  assert.equal(center.querySelectorAll('.family-access-status[aria-label$="已授權"]').length, 4);
  assert.equal(center.querySelectorAll('.family-access-status[aria-label$="未授權"]').length, 6);
  assert.equal(center.querySelectorAll('button[aria-pressed], input[type="checkbox"]').length, 0);
  assert.equal(switches().length, 0);
  assert.equal(patches().length, 0);
  assert.equal(calls.filter(call => call.url.includes('/access-logs')).length, 0);
});

test('family access center calculates fully granted and fully denied states from API data', async () => {
  permissions = completeFamilyPermissions(true);
  let center = await openFamilyAccess();
  assert.match(center.textContent, /已授權 10 \/ 10 項/);
  assert.equal(center.querySelectorAll('.family-access-status[aria-label$="已授權"]').length, 10);

  permissions = completeFamilyPermissions(false);
  await refresh();
  center = container.querySelector('.family-access-center');
  assert.match(center.textContent, /已授權 0 \/ 10 項/);
  assert.equal(center.querySelectorAll('.family-access-status[aria-label$="未授權"]').length, 10);
});

test('family access API failure clears stale permissions and retry restores only current values', async () => {
  permissions = completeFamilyPermissions(true);
  let center = await openFamilyAccess();
  assert.match(center.textContent, /已授權 10 \/ 10 項/);

  getStatus = 503;
  await refresh();
  center = container.querySelector('.family-access-center');
  assert.match(center.textContent, /目前無法取得授權資訊/);
  assert.doesNotMatch(center.textContent, /已授權 [0-9]+ \/ 10 項/);
  assert.equal(center.querySelectorAll('.family-access-status').length, 0);

  permissions = {...completeFamilyPermissions(false), can_view_location: true};
  getStatus = 200;
  await click('重新讀取');
  center = container.querySelector('.family-access-center');
  assert.match(center.textContent, /已授權 1 \/ 10 項/);
  assert.equal(center.querySelectorAll('.family-access-status[aria-label$="已授權"]').length, 1);
});
test('stale permission response cannot overwrite a newly authenticated family identity', async () => {
  permissions = completeFamilyPermissions(true);
  let center = await openFamilyAccess();
  assert.match(center.textContent, /已授權 10 \/ 10 項/);

  held = true;
  await refresh();
  assert.ok(release.length >= 1);

  held = false;
  permissions = completeFamilyPermissions(false);
  accountId = 9;
  await act(async () => auth.loginAccount('other-family@example.com', 'test-password'));
  await click('授權與紀錄');
  center = container.querySelector('.family-access-center');
  assert.match(center.textContent, /已授權 0 \/ 10 項/);

  await act(async () => release.splice(0).forEach(resolve => resolve()));
  center = container.querySelector('.family-access-center');
  assert.match(center.textContent, /已授權 0 \/ 10 項/);
  assert.equal(center.querySelectorAll('.family-access-status[aria-label$="已授權"]').length, 0);
});

test('family care overview follows the care, attention, summary and daily context order with real states', async () => {
  role = 'family';
  permissions = {
    can_view_health: true, can_view_schedule: true, can_view_life_status: true,
    can_view_safety_status: true, can_receive_alerts: true, can_view_daily_summary: true,
    can_view_device: true, can_view_location: true, can_use_messages: true,
  };
  overviewSummary = {
    availability: {health: {available: true, has_data: true, reason: null}},
    medication_taken: 1, medication_total: 2, hydration_total_ml: 450,
    meals_finished: 2, meals_partial: 0, meals_skipped: 0, sleep_hours: 7.5,
    latest_activity_at: '2026-10-25T03:00:00Z',
  };
  overviewCheckIns = [{id: 3, senior_id: 3, status: 'safe', help_type: null, note: null, checked_at: '2026-10-25T03:00:00Z'}];
  overviewAlerts = [
    {id: 1, senior_id: 3, alert_type: 'medication', severity: 'warning', title: '較新的用藥提醒', message: '真實後端事件', status: 'open', handled_by_family_member_id: null, handled_at: null, created_at: '2026-10-25T04:00:00Z'},
    {id: 2, senior_id: 3, alert_type: 'fall', severity: 'critical', title: '優先查看的安全事件', message: '真實後端事件', status: 'open', handled_by_family_member_id: null, handled_at: null, created_at: '2026-10-25T02:00:00Z'},
    {id: 3, senior_id: 3, alert_type: 'device', severity: 'info', title: '已查看仍待處理', message: '保留真實處理狀態', status: 'acknowledged', handled_by_family_member_id: 8, handled_at: '2026-10-25T03:30:00Z', created_at: '2026-10-25T01:00:00Z'},
    {id: 4, senior_id: 3, alert_type: 'device', severity: 'critical', title: '已結案事件不列入關注', message: '歷史事件仍保留於完整列表', status: 'resolved', handled_by_family_member_id: 8, handled_at: '2026-10-25T04:30:00Z', created_at: '2026-10-25T04:20:00Z'},
  ];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  const overview = container.querySelector('.family-care-overview');
  assert.ok(overview);
  assert.deepEqual([...overview.querySelectorAll(':scope > section, :scope > div')].map(node => node.className.split(' ')[0]), [
    'family-welcome', 'care-person-card', 'family-attention-section', 'family-summary-section', 'family-overview-grid',
  ]);
  assert.match(overview.querySelector('.family-care-person').textContent, /測試長者.*最近活動或回報.*資料更新於/s);
  assert.doesNotMatch(overview.querySelector('.family-care-person').textContent, /授權已同步/);
  assert.equal(overview.querySelectorAll('.family-stat').length, 4);
  const attentionItems = [...overview.querySelectorAll('.family-attention-item')];
  assert.equal(attentionItems.length, 3);
  assert.equal(attentionItems[0].querySelector('strong').textContent, '優先查看的安全事件');
  for (const text of ['累積待處理 3 件', '本人已回報平安', '450 ml', '7.5 小時', '電量 37%・行動網路']) assert.ok(overview.textContent.includes(text), text);
  assert.match(overview.querySelector('.family-log-panel').textContent, /安全警報.*本人平安回報/s);
  assert.match(overview.querySelector('.family-care-person').textContent, /裝置最後回報.*電量 37%/s);
  assert.match(overview.querySelector('.fo-today').textContent, /今日提醒.*今日用餐.*完成 2 餐・部分 0 餐・略過 0 餐/s);
  assert.match(overview.querySelector('[aria-label="查看平安回報詳情"]').textContent, /安全狀態.*累積待處理 3 件.*本人已回報平安/s);
  assert.match(overview.querySelector('[aria-label="查看活動與裝置詳情"]').textContent, /尚無活動資料.*不會估算步數/s);
  assert.doesNotMatch(overview.textContent, /\d[\d,]* 步/);
  assert.equal(attentionItems[0].querySelector('.family-attention-actions').querySelectorAll('button').length, 2);
  const acknowledged = attentionItems.find(item => item.textContent.includes('已查看仍待處理'));
  assert.ok(acknowledged);
  assert.equal(acknowledged.querySelector('.family-event-status').textContent, '已查看・待處理');
  assert.equal(acknowledged.querySelector('.family-event-status').getAttribute('aria-label'), '事件狀態：已查看但尚未處理');
  assert.equal(acknowledged.querySelectorAll('.family-attention-actions button').length, 1);
  assert.doesNotMatch(overview.querySelector('.family-attention-section').textContent, /已結案事件不列入關注/);
  assert.match(overview.querySelector('.family-log-panel').textContent, /收到警報/);
});

test('family overview opens the matching alert and keeps acknowledgement separate from confirmed resolution', async () => {
  role = 'family';
  permissions = {...completeFamilyPermissions(true)};
  overviewAlerts = [{
    id: 71, senior_id: 3, alert_type: 'medication', severity: 'warning', title: '待確認用藥警報',
    message: '真實事件內容', status: 'open', handled_by_family_member_id: null, handled_at: null,
    created_at: '2026-10-25T04:00:00Z',
  }];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  const preview = container.querySelector('.family-attention-item');
  await act(async () => [...preview.querySelectorAll('button')].find(button => button.textContent === '查看詳情').click());
  let dialog = container.querySelector('.family-alert-detail');
  assert.ok(dialog);
  assert.match(dialog.textContent, /待確認用藥警報.*建議先聯絡長者.*已查看不代表事件已處理/s);
  await act(async () => [...dialog.querySelectorAll('button')].find(button => button.textContent === '標記為已查看').click());
  assert.equal(overviewAlerts[0].status, 'acknowledged');
  assert.match(dialog.textContent, /已查看・待處理/);
  await act(async () => [...dialog.querySelectorAll('button')].find(button => button.textContent === '標記已處理').click());
  assert.match(dialog.textContent, /確認將此事件標記為已處理/);
  await act(async () => [...dialog.querySelectorAll('button')].find(button => button.textContent === '取消').click());
  assert.equal(overviewAlerts[0].status, 'acknowledged');
  assert.doesNotMatch(dialog.textContent, /確認將此事件標記為已處理/);
  await act(async () => [...dialog.querySelectorAll('button')].find(button => button.textContent === '標記已處理').click());
  await act(async () => [...dialog.querySelectorAll('button')].find(button => button.textContent === '確認標記已處理').click());
  assert.equal(overviewAlerts[0].status, 'resolved');
  dialog = container.querySelector('.family-alert-detail');
  assert.match(dialog.textContent, /已處理/);
});

test('family overview medication progress includes only truly due schedule records', async () => {
  role = 'family';
  permissions = {
    can_view_health: true, can_view_schedule: true, can_view_life_status: true,
    can_view_safety_status: true, can_receive_alerts: true, can_view_daily_summary: true,
    can_view_device: true, can_view_location: true, can_use_messages: true,
  };
  const past = new Date(Date.now() - 60_000).toISOString();
  const future = new Date(Date.now() + 60 * 60_000).toISOString();
  overviewMedications = [
    {id: 11, senior_id: 3, active: true, created_at: past, name: '已服用藥物', dosage: '一顆', instruction: null, reminder_times: ['08:00']},
    {id: 12, senior_id: 3, active: true, created_at: past, name: '待確認藥物', dosage: '一顆', instruction: null, reminder_times: ['09:00']},
    {id: 13, senior_id: 3, active: true, created_at: past, name: '漏服藥物', dosage: '一顆', instruction: null, reminder_times: ['10:00']},
    {id: 14, senior_id: 3, active: true, created_at: past, name: '尚未到期藥物', dosage: '一顆', instruction: null, reminder_times: ['23:00']},
  ];
  overviewMedicationSchedule = [
    {id: 101, medication_id: 11, scheduled_at: past, status: 'taken', snoozed_until: null, taken_at: past, note: null},
    {id: 102, medication_id: 12, scheduled_at: past, status: 'pending', snoozed_until: null, taken_at: null, note: null},
    {id: 103, medication_id: 13, scheduled_at: past, status: 'missed', snoozed_until: null, taken_at: null, note: null},
    {id: 104, medication_id: 14, scheduled_at: future, status: 'pending', snoozed_until: null, taken_at: null, note: null},
  ];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  const medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.match(medication.textContent, /1 \/ 3 已服用.*33%.*漏服 1 項・逾時待確認 1 項/s);
  assert.ok(medication.classList.contains('has-missed'));
  const progress = medication.querySelector('[role="progressbar"]');
  assert.equal(progress.getAttribute('aria-valuenow'), '33');
  assert.equal(progress.getAttribute('aria-label'), '今日已到期用藥完成');
  assert.equal(progress.textContent, '33%');
});

test('family overview never exposes a medication percentage for empty, failed or unauthorized data', async () => {
  role = 'family';
  permissions = {
    can_view_health: true, can_view_schedule: true, can_view_life_status: true,
    can_view_safety_status: true, can_receive_alerts: true, can_view_daily_summary: true,
    can_view_device: true, can_view_location: true, can_use_messages: true,
  };
  await act(async () => root.render(createElement(AuthenticatedPage)));
  let medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.match(medication.textContent, /今日無已到期用藥/);
  assert.equal(medication.querySelector('[role="progressbar"]'), null);
  assert.doesNotMatch(medication.textContent, /0%|100%/);

  medicationsGetFail = true;
  await refresh();
  medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.match(medication.textContent, /資料載入失敗.*暫時無法取得用藥資料/s);
  assert.equal(medication.querySelector('[role="progressbar"]'), null);
  assert.doesNotMatch(medication.textContent, /\d+%/);

  medicationsGetFail = false;
  permissions = {...permissions, can_view_health: false};
  await refresh();
  medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.match(medication.textContent, /未獲授權.*無法查看用藥資料/s);
  assert.equal(medication.querySelector('[role="progressbar"]'), null);
  assert.doesNotMatch(medication.textContent, /\d+%/);
});

test('family overview hides stale medication progress while access and data are revalidated', async () => {
  role = 'family';
  permissions = {
    can_view_health: true, can_view_schedule: true, can_view_life_status: true,
    can_view_safety_status: true, can_receive_alerts: true, can_view_daily_summary: true,
    can_view_device: true, can_view_location: true, can_use_messages: true,
  };
  const past = new Date(Date.now() - 60_000).toISOString();
  overviewMedications = [
    {id: 11, senior_id: 3, active: true, created_at: past, name: '已服用藥物', dosage: '一顆', instruction: null, reminder_times: ['08:00']},
  ];
  overviewMedicationSchedule = [
    {id: 101, medication_id: 11, scheduled_at: past, status: 'taken', snoozed_until: null, taken_at: past, note: null},
  ];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  let medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.equal(medication.querySelector('[role="progressbar"]').getAttribute('aria-valuenow'), '100');

  held = true;
  await refresh();
  medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.match(medication.textContent, /資料載入中.*正在取得今日用藥/s);
  assert.equal(medication.querySelector('[role="progressbar"]'), null);
  assert.doesNotMatch(medication.textContent, /\d+%/);

  held = false;
  await act(async () => {
    release.splice(0).forEach(resolve => resolve());
    await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  });
  medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.equal(medication.querySelector('[role="progressbar"]').getAttribute('aria-valuenow'), '100');

  medicationsGetFail = true;
  await refresh();
  medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.match(medication.textContent, /資料載入失敗.*暫時無法取得用藥資料/s);
  assert.equal(medication.querySelector('[role="progressbar"]'), null);
  assert.doesNotMatch(medication.textContent, /\d+%/);

  medicationsGetFail = false;
  await refresh();
  medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.equal(medication.querySelector('[role="progressbar"]').getAttribute('aria-valuenow'), '100');

  permissions = {...permissions, can_view_health: false};
  held = true;
  await refresh();
  medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.match(medication.textContent, /資料載入中.*正在取得今日用藥/s);
  assert.equal(medication.querySelector('[role="progressbar"]'), null);
  assert.doesNotMatch(medication.textContent, /\d+%/);

  held = false;
  await act(async () => {
    release.splice(0).forEach(resolve => resolve());
    await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  });
  medication = container.querySelector('[aria-label="查看今日用藥詳情"]');
  assert.match(medication.textContent, /未獲授權.*無法查看用藥資料/s);
  assert.equal(medication.querySelector('[role="progressbar"]'), null);
  assert.doesNotMatch(medication.textContent, /\d+%/);
});

test('family overview keeps partial API failures distinct from empty and authorized states', async () => {
  role = 'family';
  permissions = {
    can_view_health: true, can_view_schedule: true, can_view_life_status: true,
    can_view_safety_status: true, can_receive_alerts: true, can_view_daily_summary: true,
    can_view_device: true, can_view_location: true, can_use_messages: true,
  };
  alertsGetFail = true;
  dailySummaryGetFail = true;
  overviewCheckIns = [{id: 3, senior_id: 3, status: 'safe', help_type: null, note: null, checked_at: '2026-10-25T03:00:00Z'}];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  const overview = container.querySelector('.family-care-overview');
  assert.match(overview.querySelector('.family-attention-section').textContent, /暫時無法取得關注事件/);
  assert.doesNotMatch(overview.querySelector('.family-attention-section').textContent, /目前沒有需要關注/);
  assert.match(overview.querySelector('[aria-label="查看今日飲水詳情"]').textContent, /資料載入失敗.*暫時無法取得飲水資料/s);
  assert.match(overview.querySelector('[aria-label="查看睡眠紀錄詳情"]').textContent, /資料載入失敗.*暫時無法取得睡眠資料/s);
  assert.match(overview.querySelector('[aria-label="查看平安回報詳情"]').textContent, /警報讀取失敗.*本人已回報平安.*警報讀取失敗/s);
  assert.doesNotMatch(overview.textContent, /0 件待處理/);
});


test('family overview does not present an incomplete activity response as an empty history', async () => {
  role = 'family';
  permissions = {
    can_view_health: true, can_view_schedule: true, can_view_life_status: true,
    can_view_safety_status: true, can_receive_alerts: true, can_view_daily_summary: true,
    can_view_device: true, can_view_location: true, can_use_messages: true,
  };
  alertsGetFail = true;
  dailySummaryGetFail = true;
  await act(async () => root.render(createElement(AuthenticatedPage)));
  const emptyActivity = container.querySelector('.family-log-empty');
  assert.ok(emptyActivity);
  assert.match(emptyActivity.textContent, /最近動態暫時無法完整取得.*無法確認是否沒有新動態/s);
  assert.doesNotMatch(emptyActivity.textContent, /尚無最近動態/);
});

test('family sidebar keeps large real alert counts readable without changing their accessible value', async () => {
  role = 'family';
  permissions = {can_receive_alerts: true};
  overviewAlerts = Array.from({length: 150}, (_, index) => ({
    id: index + 1, senior_id: 3, alert_type: 'device', severity: 'warning', title: `事件 ${index + 1}`,
    message: '隔離測試事件', status: 'open', handled_by_family_member_id: null, handled_at: null,
    created_at: new Date(Date.UTC(2026, 9, 25, 2, index % 60)).toISOString(),
  }));
  await act(async () => root.render(createElement(AuthenticatedPage)));
  const badge = container.querySelector('.family-sidebar nav i');
  assert.equal(badge.textContent, '99+');
  assert.equal(badge.getAttribute('aria-label'), '150 件未處理警報');
});

test('family alert center summarizes, filters and paginates a complete 158-event response', async () => {
  role = 'family';
  permissions = {can_receive_alerts: true};
  const types = ['medication', 'check_in', 'health', 'fall', 'device'];
  const severities = ['info', 'warning', 'critical'];
  overviewAlerts = Array.from({length: 158}, (_, index) => ({
    id: index + 1, senior_id: 3, alert_type: types[index % types.length], severity: severities[index % severities.length],
    title: `事件 ${index + 1}`, message: `完整事件說明 ${index + 1}`,
    status: index % 4 === 0 ? 'resolved' : index % 4 === 1 ? 'acknowledged' : 'open',
    handled_by_family_member_id: index % 4 < 2 ? 8 : null,
    handled_at: index % 4 < 2 ? new Date(Date.UTC(2026, 9, 20, 0, index)).toISOString() : null,
    created_at: new Date(Date.UTC(2026, 9, 20, 0, index)).toISOString(),
  }));
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('警報與事件');
  const center = container.querySelector('.family-alert-center');
  assert.ok(center);
  assert.equal(center.querySelectorAll('.family-alert-row').length, 10);
  assert.match(center.querySelector('.family-alert-stats .pending').textContent, /118/);
  assert.match(center.querySelector('.family-alert-stats .acknowledged').textContent, /40/);
  assert.match(center.querySelector('.family-alert-stats .resolved').textContent, /40/);
  assert.match(center.querySelector('.family-alert-pagination').textContent, /第 1 頁，共 16 頁/);
  const firstPageIds = [...center.querySelectorAll('.family-alert-row > div:nth-child(2) > small')].map(node => node.textContent);
  await act(async () => [...center.querySelectorAll('.family-alert-pagination button')].find(button => button.textContent.includes('下一頁')).click());
  const secondPageIds = [...center.querySelectorAll('.family-alert-row > div:nth-child(2) > small')].map(node => node.textContent);
  assert.equal(secondPageIds.length, 10);
  assert.ok(firstPageIds.every(id => !secondPageIds.includes(id)));
  const resolvedFilter = center.querySelector('[data-alert-status="resolved"]');
  await act(async () => resolvedFilter.click());
  assert.equal(resolvedFilter.getAttribute('aria-pressed'), 'true');
  assert.match(center.querySelector('.family-alert-results-summary').textContent, /共 40 筆符合條件/);
  assert.match(center.querySelector('.family-alert-pagination').textContent, /第 1 頁，共 4 頁/);
  assert.ok([...center.querySelectorAll('.family-alert-row')].every(row => row.classList.contains('status-resolved')));
});

test('family alert center keeps API failure distinct from an empty event list', async () => {
  role = 'family'; permissions = {can_receive_alerts: true}; alertsGetFail = true;
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('警報與事件');
  const center = container.querySelector('.family-alert-center');
  assert.match(center.textContent, /暫時無法取得警報紀錄/);
  assert.match(center.querySelector('.family-alert-stats').textContent, /無法取得/);
  assert.doesNotMatch(center.textContent, /目前沒有警報紀錄|0 筆/);
});

test('failed family list is not confused with an empty binding', async () => {
  membersFail = true; await act(async () => root.render(createElement(AuthenticatedPage)));
  assert.match(container.textContent, /家屬綁定讀取失敗/);
  assert.doesNotMatch(container.textContent, /目前還沒有已連結的家人/);
});
for (const status of [403, 404]) test(`link GET ${status} is visibly explained`, async () => {
  getStatus = status; await mount();
  assert.equal(switches().length, 0); assert.match(container.textContent, /暫時無法取得分享設定，請稍後再試/);
  assert.doesNotMatch(container.textContent, /FamilyLink|HTTP 403|private-response-payload/);
});
test('pre-write slow GET cannot overwrite successful PATCH and polling pauses until save completes', async () => {
  await mount(); held = true; await refresh(); assert.equal(release.length, 2);
  holdPatch = true;
  await act(async () => switches()[0].click());
  assert.equal(switches()[0].getAttribute('aria-pressed'), 'false');
  assert.doesNotMatch(container.textContent, /分享設定已儲存/);
  assert.ok(switches().every(b => b.disabled));
  // The senior's own Apple 健康 reads (on focus, since 11-30) are not the permission polling this pauses.
  const polling = () => calls.filter(call => !String(call.url).includes('/health/')).length;
  const count = polling(); await refresh(); assert.equal(polling(), count);
  await act(async () => releasePatch());
  assert.match(container.textContent, /分享設定已儲存/);
  assert.equal(switches()[0].getAttribute('aria-pressed'), 'true');
  await act(async () => release.forEach(resolve => resolve()));
  assert.equal(switches()[0].getAttribute('aria-pressed'), 'true');
  held = false; await refresh(); assert.equal(switches()[0].getAttribute('aria-pressed'), 'true');
});

test('single settings page keeps distinct sections and opens the existing invitation with focus', async () => {
  bound = false; await mount();
  assert.equal(container.querySelector('[role="dialog"]'), null);

  const settings = container.querySelector('.settings-page-stack');
  assert.ok(settings);

  const sections = [...settings.querySelectorAll(':scope > section')];
  assert.equal(sections.length, 3);

  assert.deepEqual(
    sections.map(section => section.querySelector('h2')?.textContent),
    ['個人與介面', '感測與資料', '家人與分享']
  );

  assert.ok(sections[0].querySelector('.health-settings-form'));
  assert.doesNotMatch(
    sections[0].textContent,
    /目前還沒有已連結的家人|相機感測/
  );

  assert.match(sections[1].textContent, /相機感測/);
  assert.match(sections[1].textContent, /麥克風感測/);
  assert.doesNotMatch(
    sections[1].textContent,
    /目前還沒有已連結的家人/
  );

  assert.match(
    sections[2].textContent,
    /目前還沒有已連結的家人/
  );

  assert.match(settings.textContent, /家屬查看紀錄/);
  await click('前往帳號與登入');
  const account = container.querySelector('.account-menu');
  assert.equal(account.open, true); assert.equal(account.querySelector('details').open, true);
  assert.ok(document.activeElement === account.querySelector('details').querySelector('summary'), 'invitation summary receives focus');
});

test('settings summary uses loaded values and tab switching preserves an unfinished personal draft', async () => {
  healthSettings.water_cup_ml = 300;
  await mount(false);
  const cards = [...container.querySelectorAll('.settings-summary-card')];
  assert.equal(cards.length, 3);
  assert.match(cards[0].textContent, /170 cm/);
  assert.match(cards[0].textContent, /50 kg/);
  assert.match(cards[0].textContent, /300 ml/);
  assert.match(cards[1].textContent, /相機感測已關閉/);
  assert.match(cards[2].textContent, /已連結 1 位家屬/);
  const height = container.querySelector('.health-settings-form input');
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(height, '177');
    height.dispatchEvent(new window.Event('input', {bubbles:true}));
  });
  await click('管理設定');
  assert.equal(container.querySelector('[role="tab"][aria-selected="true"]').textContent, '感測與資料');
  assert.equal(container.querySelector('#settings-personal-panel').hidden, true);
  await click('個人與介面');
  assert.equal(container.querySelector('.health-settings-form input').value, '177');
});

test('settings read failures stay distinct from honest empty data and never enable unknown sensor controls', async () => {
  settingsGetFail = true;
  accessLogsGetFail = true;
  await mount(false);
  const cards = [...container.querySelectorAll('.settings-summary-card')];
  assert.match(cards[0].textContent, /暫時無法取得個人資料/);
  assert.match(cards[1].textContent, /暫時無法取得感測設定/);
  await click('管理設定');
  const panel = container.querySelector('#settings-sensors-panel');
  assert.match(panel.textContent, /暫時無法取得感測設定，開關已停用/);
  assert.match(panel.textContent, /暫時無法取得家屬查看紀錄/);
  assert.ok([...panel.querySelectorAll('.setting-list button')].every(button => button.disabled));
  assert.doesNotMatch(panel.textContent, /目前還沒有查看紀錄/);
});

test('permission groups start collapsed, expose unique controls and count shares', async () => {
  permissions = {can_view_health: true, can_view_daily_summary: true, can_view_location: true, can_use_messages: true};
  await mount(false);
  const groups = [...container.querySelectorAll('.permission-group-toggle')];
  assert.equal(groups.length, 3); assert.equal(switches().length, 0);
  for (const [i, text] of ['日常照護已分享 2／5 項', '安全與裝置已分享 1／4 項', '聯絡互動已分享 1／1 項'].entries()) {
    assert.ok(groups[i].textContent.includes(text));
    assert.equal(groups[i].getAttribute('aria-expanded'), 'false');
    assert.ok(document.getElementById(groups[i].getAttribute('aria-controls')).hidden);
    await act(async () => groups[i].click());
    assert.equal(groups[i].getAttribute('aria-expanded'), 'true');
  }
  assert.equal(switches().length, 10);
  assert.equal(new Set(switches().map(b => b.querySelector('strong').textContent)).size, 10);
  await act(async () => switches()[0].click());
  assert.match(groups[0].textContent, /已分享 1／5 項/);
  await act(async () => groups[0].click());
  assert.equal(groups[0].getAttribute('aria-expanded'), 'false');
  await click('今日總覽'); await click('設定與隱私');
  assert.ok([...container.querySelectorAll('.permission-group-toggle')].every(b => b.getAttribute('aria-expanded') === 'false'));
});

test('senior home keeps its primary actions and the redesigned overview links to existing features', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  const home = container.querySelector('[aria-label="主要操作"]');
  assert.deepEqual([...home.querySelectorAll('button')].map(b => b.getAttribute('aria-label')), ['更多功能', '打電話']);
  assert.equal(home.querySelectorAll('span').length, 0);
  assert.equal(container.querySelectorAll('.account-menu > summary').length, 1);
  assert.equal(container.querySelector('.family-entry'), null);
  assert.doesNotMatch(container.querySelector('.companion-screen').textContent, /家屬端|查看照護摘要/);
  assert.doesNotMatch(container.querySelector('.companion-screen').textContent, /設定與隱私/);
  await click('打電話'); assert.ok(container.querySelector('[role="dialog"]'));
  await click('關閉通話視窗'); await click('更多功能');
  await click('設定與隱私');
  assert.deepEqual(
    [...container.querySelectorAll('.settings-page-panel h2')].map(
      e => e.textContent
    ),
    ['個人與介面', '感測與資料', '家人與分享']
  );
  assert.ok(container.querySelector('.health-settings-form'));
  await click('返回陪伴畫面'); await click('更多功能');
  const overview = container.querySelector('.today-overview');
  assert.ok(overview);
  assert.equal(overview.querySelectorAll('.today-health-card').length, 4);
  assert.match(overview.textContent, /開始語音對話/);
  assert.match(overview.textContent, /查看全部/);
  assert.equal(overview.querySelector('.status-card'), null);
  await click('查看全部');
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'), '行程與提醒');
});

test('today overview presents real summaries, sorted reminders, latest family message and collapsed check-in', async () => {
  permissions = {can_use_messages: true};
  overviewWaterTotal = 450;
  overviewSummary = {
    hydration_total_ml: 450, medication_taken: 1, medication_total: 2,
    sleep_hours: 7.5, unread_family_messages: 2,
  };
  overviewReminders = [
    {id: 2, reminder_type: 'other', title: '較晚提醒', description: '晚一點', location: null, scheduled_at: '2026-10-16T08:00:00Z', status: 'pending'},
    {id: 1, reminder_type: 'appointment', title: '較早提醒', description: '先完成', location: null, scheduled_at: '2026-10-16T01:00:00Z', status: 'pending'},
  ];
  overviewMessages = [
    {id: 1, senior_id: 3, family_member_id: 8, sender_role: 'family', content: '較早家人留言', read_at: null, created_at: '2026-10-16T01:00:00Z'},
    {id: 2, senior_id: 3, family_member_id: 8, sender_role: 'senior', content: '長者較新的回覆', read_at: null, created_at: '2026-10-16T03:00:00Z'},
    {id: 3, senior_id: 3, family_member_id: 8, sender_role: 'family', content: '最新家人留言', read_at: null, created_at: '2026-10-16T02:00:00Z'},
  ];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  const overview = container.querySelector('.today-overview');
  assert.ok(overview);
  assert.match(overview.textContent, /測試長者/);
  assert.deepEqual([...overview.querySelectorAll('.today-health-card strong')].map(node => node.textContent), ['450 ml', '1 / 2 已服用', '7.5 小時', '尚無活動資料']);
  assert.match(overview.textContent, /本人回報，非裝置量測/);
  assert.match(overview.textContent, /等待裝置資料/);
  assert.doesNotMatch(overview.textContent, /步|步數/);
  assert.deepEqual([...overview.querySelectorAll('.timeline strong')].map(node => node.textContent), ['較早提醒', '較晚提醒']);
  assert.match(overview.querySelector('.today-family-message').textContent, /最新家人留言/);
  assert.doesNotMatch(overview.querySelector('.today-family-message').textContent, /長者較新的回覆|較早家人留言/);
  assert.match(overview.textContent, /2 則未讀/);
  assert.equal(overview.querySelector('.daily-checkin'), null);
  const toggle = [...overview.querySelectorAll('button')].find(button => button.textContent.includes('更新今日狀況'));
  assert.equal(toggle.getAttribute('aria-expanded'), 'false');
  await act(async () => toggle.click());
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');
  assert.ok(overview.querySelector('.daily-checkin'));
  const voiceButton = [...overview.querySelectorAll('button')].find(button => button.getAttribute('aria-label') === '開始語音對話');
  assert.equal(voiceButton.textContent.trim(), '開始語音對話');
  assert.equal(overview.querySelector('.today-overview-voice small'), null);
  assert.equal(overview.querySelector('.today-overview-voice .wake-toggle'), null);
  await click('開始語音對話');
  assert.ok(container.querySelector('[role="dialog"]'));
});

test('today overview quick water adds one cup without opening details and exposes existing full controls on demand', async () => {
  overviewWaterTotal = 200;
  overviewSummary = {hydration_total_ml: 200, medication_taken: null, medication_total: null, sleep_hours: null, unread_family_messages: 0};
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  const card = container.querySelector('.today-water-card');
  assert.ok(card);
  assert.match(card.textContent, /200 ml/);
  assert.equal(card.querySelector('.today-water-details'), null);
  const more = card.querySelector('[aria-label="展開更多飲水控制"]');
  assert.equal(more.getAttribute('aria-expanded'), 'false');
  await click('快速記錄喝一杯');
  assert.match(card.textContent, /400 ml/);
  assert.equal(card.querySelector('.today-water-details'), null);
  assert.equal(more.getAttribute('aria-expanded'), 'false');
  const post = calls.find(call => call.url.endsWith('/life-statuses') && call.options?.method === 'POST');
  assert.equal(JSON.parse(post.options.body).amount_ml, 200);
  await click('展開更多飲水控制');
  const details = card.querySelector('.today-water-details');
  assert.ok(details);
  assert.deepEqual([...details.querySelectorAll('button')].slice(0, 3).map(button => button.textContent), ['＋ 喝一杯', '＋ 喝半杯', '撤銷上一筆']);
  assert.equal(card.querySelector('.today-water-more').getAttribute('aria-expanded'), 'true');
  await click('收合飲水控制');
  assert.equal(card.querySelector('.today-water-details'), null);
});

test('today overview prioritizes unresolved safety events over the safe check prompt', async () => {
  overviewAlerts = [{
    id: 9, senior_id: 3, alert_type: 'fall', severity: 'critical', title: '跌倒警報待確認',
    message: '合成測試事件', status: 'open', handled_by_family_member_id: null, handled_at: null,
    created_at: '2026-10-16T02:00:00Z',
  }];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  assert.match(container.querySelector('.today-safety-alert').textContent, /跌倒警報待確認/);
  assert.equal(container.querySelector('.today-safe-check'), null);
  await click('查看安全紀錄');
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'), '安全與求助');
});

test('today overview hides safety prompts after a real safe check-in and keeps an honest empty message state', async () => {
  overviewCheckIns = [{id: 4, senior_id: 3, status: 'safe', help_type: null, note: null, checked_at: '2026-10-16T02:00:00Z'}];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  assert.equal(container.querySelector('.today-safety-alert'), null);
  assert.equal(container.querySelector('.today-safe-check'), null);
  assert.match(container.querySelector('.today-family-message').textContent, /目前沒有家人留言/);
});

test('safety center separates real check-in, alerts, emergency help and honest capability states', async () => {
  overviewAlerts = [
    {id: 9, senior_id: 3, alert_type: 'fall', severity: 'critical', title: '跌倒警報待確認', message: '合成測試事件說明', status: 'open', handled_by_family_member_id: null, handled_at: null, created_at: '2026-10-25T02:00:00Z'},
    {id: 8, senior_id: 3, alert_type: 'device', severity: 'info', title: '裝置事件已處理', message: '合成已處理事件', status: 'resolved', handled_by_family_member_id: 8, handled_at: '2026-10-25T02:30:00Z', created_at: '2026-10-25T01:00:00Z'},
  ];
  empty = true;
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  await click('安全與求助');
  const center = container.querySelector('.safety-center-page');
  assert.ok(center);
  assert.equal(center.querySelector('.section-card-grid'), null);
  assert.equal(center.querySelector('.explain-panel'), null);
  assert.match(center.textContent, /今天尚未回報平安/);
  assert.match(center.textContent, /1 件待處理.*跌倒警報待確認/s);
  assert.match(center.textContent, /裝置連線回報尚未連線/s);
  assert.match(center.textContent, /離線求助尚未提供/s);

  await click('我很平安');
  assert.match(center.textContent, /本人已回報平安/);
  const post = calls.find(call => call.url.endsWith('/check-ins') && call.options?.method === 'POST');
  assert.ok(post);
  assert.deepEqual(JSON.parse(post.options.body), {senior_id: 3, status: 'safe', note: '本人從 VoCare 前端回報平安'});

  await click('我需要幫助');
  assert.match(container.querySelector('[role="dialog"]').textContent, /我在這裡，您需要什麼幫助/);
});

test('a check-in read failure stays distinct while alerts, devices and the help entry remain available', async () => {
  checkInGetFail = true;
  overviewAlerts = [{id: 10, senior_id: 3, alert_type: 'check_in', severity: 'warning', title: '其他 API 仍正常', message: '合成單一 API 失敗事件', status: 'open', handled_by_family_member_id: null, handled_at: null, created_at: '2026-10-25T02:00:00Z'}];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  await click('安全與求助');
  const center = container.querySelector('.safety-center-page');
  assert.match(center.textContent, /暫時無法取得平安紀錄/);
  assert.doesNotMatch(center.textContent, /今天尚未回報平安/);
  assert.match(center.textContent, /其他 API 仍正常/);
  assert.match(center.textContent, /裝置連線回報已有裝置回報/s);
  const capability = center.querySelector('.safety-capability-card').textContent;
  assert.match(capability, /求助流程入口可開啟求助選項/);
  assert.match(capability, /送出後才會確認是否成功記錄/);
  assert.doesNotMatch(capability, /通知已送達|離線求助可用/);

  await click('我需要幫助');
  assert.match(container.querySelector('[role="dialog"]').textContent, /我在這裡，您需要什麼幫助/);
});

test('an alerts read failure is not shown as zero events while check-in and device data remain available', async () => {
  alertsGetFail = true;
  overviewCheckIns = [{id: 12, senior_id: 3, status: 'safe', help_type: null, note: null, checked_at: '2026-10-25T03:00:00Z'}];
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  await click('安全與求助');
  const center = container.querySelector('.safety-center-page');
  const events = center.querySelector('.safety-events-card');
  assert.match(events.textContent, /暫時無法取得安全事件紀錄/);
  assert.doesNotMatch(events.textContent, /目前沒有安全事件紀錄|0 件待處理/);
  assert.match(center.textContent, /本人已回報平安/);
  assert.match(center.textContent, /裝置連線回報已有裝置回報/s);
});

test('safety-event summary stays compact and the read-only browser filters and paginates all loaded events', async () => {
  overviewAlerts = Array.from({length: 25}, (_, index) => ({
    id: index + 1,
    senior_id: 3,
    alert_type: index % 4 === 0 ? 'fall' : index % 3 === 0 ? 'check_in' : 'medication',
    severity: index === 21 ? 'critical' : index % 2 === 0 ? 'warning' : 'info',
    title: index === 21 ? '最高優先事件' : `合成安全事件 ${index + 1}`,
    message: `隔離事件說明 ${index + 1}`,
    status: index % 5 === 0 ? 'resolved' : index % 4 === 0 ? 'acknowledged' : 'open',
    handled_by_family_member_id: index % 5 === 0 ? 8 : null,
    handled_at: index % 5 === 0 ? '2026-10-25T02:30:00Z' : null,
    created_at: new Date(Date.UTC(2026, 9, 1 + index, 2)).toISOString(),
  }));
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  await click('安全與求助');
  let center = container.querySelector('.safety-center-page');
  assert.equal(center.querySelectorAll('.safety-events-card .safety-event-row').length, 3);
  assert.match(center.querySelector('.safety-events-card').textContent, /最高優先事件/);

  await click('查看全部事件');
  center = container.querySelector('.safety-center-page');
  assert.match(center.textContent, /本次載入 25 筆/);
  assert.equal(center.querySelectorAll('.safety-event-browser-list .safety-event-row').length, 10);
  assert.match(center.textContent, /第 1 \/ 3 頁/);
  await click('下一頁');
  assert.match(center.textContent, /第 2 \/ 3 頁/);

  await click('待處理事件');
  assert.match(center.textContent, /「待處理」包含尚未查看與家屬已查看但尚未處理的事件/);
  const updateCalls = calls.filter(call => call.options?.method === 'PATCH' && call.url.includes('/alerts/'));
  assert.equal(updateCalls.length, 0);

  const type = center.querySelector('.safety-event-filters select');
  await act(async () => {
    type.value = 'fall';
    type.dispatchEvent(new window.Event('change', {bubbles: true}));
  });
  assert.match(center.textContent, /篩選後/);
  assert.ok([...center.querySelectorAll('.safety-event-browser-list .safety-event-row')].every(row => row.textContent.includes('跌倒／不適事件')));
  await click('返回安全中心摘要');
  assert.ok(container.querySelector('.safety-events-card'));
});

test('failed safety check-in remains pending and never shows false success', async () => {
  checkInPostFail = true;
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  await click('安全與求助');
  await click('我很平安');
  const center = container.querySelector('.safety-center-page');
  assert.match(center.textContent, /今天尚未回報平安/);
  assert.doesNotMatch(center.textContent, /本人已回報平安/);
  assert.match(container.querySelector('[role="status"]').textContent, /暫時無法確認平安回報/);
});

test('senior settings use plain copy and ten explanations match actual PATCH keys', async () => {
  await mount();
  const expected = [
    ['can_view_health', '健康與用藥', '讓家人查看用藥和健康紀錄'],
    ['can_view_schedule', '行程與提醒', '讓家人查看行程、提醒及完成情況'],
    ['can_view_life_status', '每日生活回報', '讓家人查看飲水、飲食、睡眠與身體狀況'],
    ['can_view_daily_summary', '照護總覽', '讓家人查看每日照護摘要'],
    ['can_view_device_health', 'Apple 健康資料', '讓家人查看你從 iPhone 同步的步數、心率、睡眠與血壓'],
    ['can_view_safety_status', '平安狀態', '讓家人查看平安回報與安全確認'],
    ['can_receive_alerts', '警報與求助紀錄', '讓家人查看警報與求助紀錄，不代表推播或簡訊'],
    ['can_view_device', '裝置狀態', '讓家人查看裝置的電量、充電與網路狀態'],
    ['can_view_location', '位置資料', '讓家人查看你分享的位置與定位時間'],
    ['can_use_messages', '留言與聯絡', '讓你和家人互相留言及聯絡'],
  ];
  for (const [i, [key, name, copy]] of expected.entries()) {
    assert.equal(switches()[i].querySelector('strong').textContent, name);
    assert.equal(switches()[i].querySelector('small').textContent, copy + '・已關閉');
    await act(async () => switches()[i].click());
    assert.deepEqual(JSON.parse(patches().at(-1).options.body), {[key]: true});
  }
  const technical = /PostgreSQL|FamilyLink|Token|API|同步序號|擷取時間|private-response-payload/;
  assert.doesNotMatch(container.textContent, technical);
  for (const panel of container.querySelectorAll('.settings-page-panel')) {
    assert.doesNotMatch(panel.textContent, technical);
  }
  await click('今日總覽'); await click('行程與提醒');
  assert.doesNotMatch(container.textContent, technical);
  assert.match(container.querySelector('.schedule-medication-card').textContent, /依已設定時間提醒/);
});

test('slow pre-save settings GET cannot replace the newly saved weight', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能'); await click('設定與隱私');
  const form = () => container.querySelector('.health-settings-form');
  assert.equal(form().querySelectorAll('input')[1].value, '50');
  holdSettings = true; await refresh(); assert.ok(oldSettingsResponses.length > 0);
  await act(async () => {
    const field = form().querySelectorAll('input')[1];
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(field, '65');
    field.dispatchEvent(new window.Event('input', {bubbles:true}));
  });
  await act(async () => form().dispatchEvent(new window.Event('submit', {bubbles:true,cancelable:true})));
  assert.equal(healthSettings.weight_kg, 65);
  const request = patches().find(call => call.url.endsWith('/seniors/3/settings'));
  assert.ok(request); assert.deepEqual(JSON.parse(request.options.body), {height_cm:170,weight_kg:65,water_cup_ml:200});
  assert.match(request.options.headers.Authorization, /^Bearer /);
  await act(async () => { holdSettings = false; oldSettingsResponses.forEach(resolve => resolve()); });
  // Remount the form to assert the parent state, not only its protected local draft.
  await click('今日總覽');
  await click('設定與隱私');
  assert.equal(form().querySelectorAll('input')[1].value, '65');
});


test('senior sidebar omits retired entries, preserves navigation order and custom water access', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  const nav = () => [...container.querySelectorAll('.sidebar nav > button')];
  assert.deepEqual(nav().map(b => b.getAttribute('aria-label')), ['今日總覽', '家人聯絡', '回憶時光', '行程與提醒', '安全與求助', '機器人與裝置', '設定與隱私']);
  assert.equal(nav().filter(b => b.classList.contains('active')).length, 1);
  assert.equal(nav()[0].classList.contains('active'), true);
  assert.equal(container.querySelector('.dashboard-shell').classList.contains('today-overview-shell'), true);
  assert.ok(container.querySelector('.today-overview'));
  assert.equal(container.querySelectorAll('.today-health-card').length, 4);
  for (const b of nav()) {
    assert.equal(b.disabled, false); assert.equal(b.tabIndex, 0);
    b.focus(); assert.equal(document.activeElement, b);
  }
  await click('行程與提醒');
  assert.equal(nav()[3].classList.contains('active'), true);
  assert.equal(container.querySelector('.dashboard-shell').classList.contains('today-overview-shell'), false);
  assert.ok(container.querySelector('.schedule-care-page input[aria-describedby="water-help water-message"]'));
  assert.equal(container.querySelector('[role="dialog"]'), null);
  await click('今日總覽');
  assert.equal(nav()[0].classList.contains('active'), true);
  assert.equal(container.querySelector('.dashboard-shell').classList.contains('today-overview-shell'), true);
  assert.ok(container.querySelector('.today-overview'));
});


test('schedule page exposes real care flows directly without the retired three-card launcher', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  await click('行程與提醒');
  assert.ok(container.querySelector('.schedule-care-page'));
  assert.match(container.querySelector('.schedule-today-card').textContent, /今日行程與提醒/);
  assert.match(container.querySelector('.schedule-life-card').textContent, /飲水紀錄.*今天有吃飯.*昨晚睡得還可以/s);
  assert.match(container.querySelector('.schedule-medication-card').textContent, /用藥提醒與家屬協作.*有效用藥計畫/s);
  assert.equal(container.querySelector('.section-card-grid'), null);
  assert.equal(container.querySelector('.explain-panel'), null);
  assert.equal(container.querySelector('[role="dialog"]'), null);
});

test('retired health and companion states resolve to overview without deleting old tools', async () => {
  const source = await readFile(new URL('../app/page.tsx', import.meta.url), 'utf8');
  assert.match(source, /const visibleSection = section === "health" \|\| section === "companion" \? "overview" : section;/);
  assert.match(source, /className=\{activeNavSection === id \? "active" : ""\}/);
  assert.match(source, /visibleSection === "overview" \? renderOverview\(\) : renderSectionPage\(visibleSection\)/);
  assert.match(source, /case "health":/);
  assert.match(source, /case "companion":/);
  for (const title of ["陪 VoCare 聊聊天", "互動遊戲與活動", "個人記憶"]) assert.ok(source.includes(`title: "${title}"`));
  assert.match(source, /case "life":/);
  assert.match(source, /id: "life", title: "日常生活提醒"/);
});

test('device sidebar opens the redesigned management dashboard with real and honest states', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');

  assert.ok(container.querySelector('.sidebar nav [aria-label="機器人與裝置"]'));
  await click('機器人與裝置');
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'),'機器人與裝置');

  const center = container.querySelector('[aria-label="裝置管理中心"]');
  assert.ok(center);
  assert.ok(center.querySelector('.device-dashboard-grid'));
  assert.ok(center.querySelector('[aria-label="裝置摘要"]'));
  assert.equal(center.querySelectorAll('.device-summary-strip article').length, 4);
  assert.equal(center.querySelectorAll('.device-dashboard-side > section').length, 3);
  assert.deepEqual(
    [...center.querySelectorAll('.device-dashboard-side h2')].map(element => element.textContent),
    ['機器人目前狀態', '聲音感知', '自主移動'],
  );
  assert.match(center.querySelector('.device-scan-card').textContent, /環境即時掃描.*等待連線.*尚未取得 LiDAR 掃描資料/s);
  assert.equal(container.querySelectorAll('.section-card').length, 0);
  assert.match(center.textContent, /Android 手機/);
  assert.match(center.textContent, /電量 37%・充電中/);
  assert.match(center.textContent, /行動網路/);
  assert.match(center.textContent, /最後回報/);
  assert.match(center.textContent, /移動底盤尚未串接/);
  assert.match(center.textContent, /呼喚辨識開發中/);
  assert.equal(center.querySelectorAll('.device-direction-pad button').length, 5);
  for (const button of center.querySelectorAll('.device-direction-pad button')) assert.equal(button.disabled, true);
  assert.equal(center.querySelectorAll('.device-vision-list article').length, 2);
  assert.equal(center.querySelector('button[aria-label="暫停自主移動，尚未串接"]').disabled, true);
  assert.match(center.textContent, /待同步事件尚未提供同步佇列回報/);
  assert.doesNotMatch(center.textContent, /0 件待同步|同步完成|正在掃描/);
  assert.match(center.textContent, /安全與離線原則/);

  const source = await readFile(new URL('../app/page.tsx', import.meta.url), 'utf8');
  assert.match(source, /case "device":/);
  assert.match(source, /device: "機器人與裝置狀態"/);

  await click('設定與隱私');
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'),'設定與隱私');
  assert.equal(container.querySelector('[role="dialog"]'), null);
  const settings = container.querySelector('.settings-page-stack');
  assert.ok(settings);
  assert.match(settings.textContent, /相機感測/);
  assert.match(settings.textContent, /麥克風感測/);
});

test('device dashboard never invents scan, sound, movement or sync data without reports', async () => {
  empty = true;
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  await click('機器人與裝置');

  const center = container.querySelector('[aria-label="裝置管理中心"]');
  assert.ok(center);
  assert.match(center.textContent, /尚無裝置回報/);
  assert.match(center.textContent, /尚無網路回報/);
  assert.match(center.textContent, /尚未串接・等待硬體回報/);
  assert.match(center.querySelector('.device-scan-card').textContent, /尚未連線.*等待連線.*尚未取得 LiDAR 掃描資料/s);
  const camera = [...center.querySelectorAll('.device-status-cards article')].find(article => article.textContent.includes('視野／相機'));
  assert.ok(camera);
  assert.match(camera.textContent, /尚未串接・等待感測資料/);
  assert.doesNotMatch(camera.textContent, /正常/);
  assert.match(center.textContent, /感測設定：已關閉/);
  assert.match(center.querySelector('.device-sound-card').textContent, /聲音狀態尚未啟用.*偵測方向—.*最近偵測—.*呼喚辨識開發中/s);
  assert.match(center.querySelector('.device-autonomy-card').textContent, /目前模式尚未啟用.*任務狀態等待連線/s);
  assert.doesNotMatch(center.textContent, /麥克風正常|偵測方向前|障礙物 0|正在掃描/);
  assert.match(center.textContent, /待同步事件尚未提供同步佇列回報/);
  assert.doesNotMatch(center.textContent, /0 件待同步|同步完成/);
});

test('overview hides companion preview while return retains the real home controls', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  const seniorShell = container.querySelector('.dashboard-shell.senior-dashboard');
  assert.ok(seniorShell);
  assert.equal(seniorShell.querySelector('.sidebar .profile-chip'), null);
  const account = container.querySelector('.account-menu-summary');
  assert.equal(account.getAttribute('aria-label'), '帳號與登入：測試長者');
  assert.equal(account.textContent.trim(), '測');
  assert.doesNotMatch(container.querySelector('.sidebar nav').textContent, /陪伴與活動/);
  assert.doesNotMatch(container.querySelector('.content-inner').textContent, /陪伴活動|聊天、放鬆與短問答/);
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'), '今日總覽');
  const helpCard = container.querySelector('.sidebar-help-card');
  assert.ok(helpCard);
  assert.match(helpCard.textContent, /需要幫忙時.*119.*安心專線.*1925.*24 小時都有人接聽/s);
  assert.ok(helpCard.querySelector('svg'));
  assert.equal(helpCard.querySelector('a, button'), null);
  assert.equal(helpCard.parentElement.classList.contains('senior-sidebar-bottom'), true);
  assert.equal(helpCard.nextElementSibling.classList.contains('sidebar-footer'), true);
  const back = [...container.querySelectorAll('.sidebar-footer button')].find(b => b.textContent === '返回陪伴畫面');
  assert.ok(back); assert.ok(back.querySelector('svg')); assert.equal(back.tabIndex, 0);
  back.focus(); assert.equal(document.activeElement, back);
  await act(async () => back.click());
  assert.ok(container.querySelector('.companion-screen'));
  assert.match(container.querySelector('.companion-screen').textContent, /隨時跟我說話/);
  assert.ok(container.querySelector('button[aria-label="打電話"]'));
  assert.match(container.querySelector('.face-help-button').textContent, /我需要幫助/);
  await click('更多功能');
  assert.ok(container.querySelector('.dashboard-shell'));
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'), '今日總覽');
});


test('family messaging replaces old cards and keeps overview medication and sharing settings', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  assert.equal(container.querySelector('#family-group'), null);
  assert.match(container.querySelector('.content-inner').textContent, /今日用藥/);
  await click('家人聯絡');
  assert.equal(container.querySelector('h1').textContent, '家人聯絡');
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'), '家人聯絡');
  assert.equal(container.querySelector('.section-card'), null);
  assert.match(container.textContent, /目前沒有已連結且開啟留言分享的家人/);
  await click('邀請家人');
  assert.equal(container.querySelector('.account-menu').open, true);
  await click('設定與隱私');
  assert.ok(container.querySelector('[data-family-permissions]'));
});

test('emergency guidance proceeds while safety API is pending and failure remains honest', async()=>{
 await act(async()=>root.render(createElement(AuthenticatedPage)));
 const original=globalThis.fetch;let finish;
 globalThis.fetch=async(url,options)=>{if(url.endsWith('/check-ins')){calls.push({url,options});await new Promise(resolve=>finish=resolve);return Response.json({}, {status:503});}return original(url,options);};
 await click('我需要幫助');await click('跌倒或身體不舒服');
 assert.match(container.textContent,/是否撞到頭、胸痛、呼吸困難/);
 assert.ok(finish);
 await click('有，需要緊急協助');
 assert.ok(container.querySelector('[aria-label="關閉通話視窗"]'));
 assert.equal(calls.filter(c=>c.url.endsWith('/check-ins')&&c.options?.method==='POST').length,1);
 await act(async()=>finish());
 assert.match(container.textContent,/暫時無法確認求助是否已送出/);
});

test('invitation uses existing API, displays actual expiry, prevents duplicate requests and preserves settings on error',async()=>{
 await mount();await click('邀請家人');const original=globalThis.fetch;let finish,count=0,fail=false;
 globalThis.fetch=async(url,options)=>{if(url.endsWith('/family-invitations')&&options?.method==='POST'){count++;await new Promise(resolve=>finish=resolve);return Response.json(fail?{}:{invitation_code:'synthetic-code',expires_at:'2026-10-04T01:00:00Z'}, {status:fail?503:201});}return original(url,options);};
 await click('建立邀請碼');await click('建立邀請碼');assert.equal(count,1);
 await act(async()=>finish());assert.match(container.querySelector('.account-menu').textContent,/synthetic-code.*有效到 10\/4\s上午9:00（台北時間）/);
 fail=true;await click('建立邀請碼');await act(async()=>finish());
 assert.match(container.querySelector('.account-menu').textContent,/暫時無法完成操作/);
 assert.equal(switches().length,10);
});
