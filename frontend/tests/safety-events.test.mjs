import assert from 'node:assert/strict';
import test from 'node:test';
import { clientModuleUrl } from './client-modules.mjs';

const {
  filterSafetyAlerts,
  formatSafetyEventDateTime,
  paginateSafetyAlerts,
  prioritizeSafetyAlerts,
  searchSafetyAlerts,
  sortSafetyAlerts,
  SAFETY_EVENT_PAGE_SIZE,
  SAFETY_EVENT_PREVIEW_SIZE,
} = await import(await clientModuleUrl('../app/safety-events.ts'));

const alert = (id, overrides = {}) => ({
  id,
  senior_id: 3,
  alert_type: 'medication',
  severity: 'warning',
  title: `事件 ${id}`,
  message: `事件說明 ${id}`,
  status: 'open',
  handled_by_family_member_id: null,
  handled_at: null,
  created_at: `2026-10-${String(id).padStart(2, '0')}T00:00:00Z`,
  ...overrides,
});

test('safety-event preview prioritizes unresolved severity before recency without mutating API data', () => {
  const source = [
    alert(1, { severity: 'warning', created_at: '2026-10-25T04:00:00Z' }),
    alert(2, { severity: 'critical', created_at: '2026-10-24T04:00:00Z' }),
    alert(3, { severity: 'info', status: 'acknowledged', created_at: '2026-10-26T04:00:00Z' }),
    alert(4, { severity: 'critical', status: 'resolved', created_at: '2026-10-26T05:00:00Z' }),
    alert(5, { severity: 'warning', created_at: '2026-10-26T03:00:00Z' }),
  ];

  assert.deepEqual(prioritizeSafetyAlerts(source).map(item => item.id), [2, 5, 1, 3, 4]);
  assert.deepEqual(source.map(item => item.id), [1, 2, 3, 4, 5]);
  assert.equal(SAFETY_EVENT_PREVIEW_SIZE, 3);
});

test('pending includes open and acknowledged while resolved stays separate', () => {
  const alerts = [
    alert(1),
    alert(2, { status: 'acknowledged', alert_type: 'fall' }),
    alert(3, { status: 'resolved', alert_type: 'fall' }),
  ];

  assert.deepEqual(filterSafetyAlerts(alerts, 'pending', 'all').map(item => item.id), [1, 2]);
  assert.deepEqual(filterSafetyAlerts(alerts, 'resolved', 'all').map(item => item.id), [3]);
  assert.deepEqual(filterSafetyAlerts(alerts, 'all', 'fall').map(item => item.id), [2, 3]);
});

test('safety-event pagination renders one bounded page at a time for 158 records', () => {
  const alerts = Array.from({ length: 158 }, (_, index) => alert(index + 1));
  assert.equal(SAFETY_EVENT_PAGE_SIZE, 10);
  assert.deepEqual(paginateSafetyAlerts(alerts, 1), { page: 1, pageCount: 16, items: alerts.slice(0, 10) });
  assert.deepEqual(paginateSafetyAlerts(alerts, 16), { page: 16, pageCount: 16, items: alerts.slice(150, 158) });
  assert.equal(paginateSafetyAlerts(alerts, 99).page, 16);
  assert.deepEqual(paginateSafetyAlerts([], 1), { page: 1, pageCount: 1, items: [] });
});


test('family alert sorting and search operate on the full loaded collection without mutation', () => {
  const source = [
    alert(1, { title: '較舊的裝置事件', message: '網路回報', created_at: '2026-10-20T01:00:00Z', severity: 'info' }),
    alert(2, { title: '需要優先查看', message: '長者求助內容', created_at: '2026-10-22T01:00:00Z', severity: 'critical' }),
    alert(3, { title: '最新用藥提醒', message: '服藥紀錄', created_at: '2026-10-23T01:00:00Z', severity: 'warning', status: 'resolved' }),
  ];
  assert.deepEqual(sortSafetyAlerts(source, 'newest').map(item => item.id), [3, 2, 1]);
  assert.deepEqual(sortSafetyAlerts(source, 'oldest').map(item => item.id), [1, 2, 3]);
  assert.deepEqual(sortSafetyAlerts(source, 'priority').map(item => item.id), [2, 1, 3]);
  assert.deepEqual(searchSafetyAlerts(source, '求助').map(item => item.id), [2]);
  assert.deepEqual(searchSafetyAlerts(source, '用藥').map(item => item.id), [3]);
  assert.deepEqual(source.map(item => item.id), [1, 2, 3]);
});

test('safety-event dates use Asia/Taipei for today, yesterday and full older dates', () => {
  const now = new Date('2026-01-01T01:00:00Z');
  assert.equal(formatSafetyEventDateTime('2026-01-01T00:05:00Z', now), '今天 08:05');
  assert.equal(formatSafetyEventDateTime('2025-12-31T00:05:00Z', now), '昨天 08:05');
  assert.equal(formatSafetyEventDateTime('2025-12-29T16:30:00Z', now), '2025/12/30 00:30');
  assert.equal(formatSafetyEventDateTime('not-a-date', now), '時間無法顯示');
});
