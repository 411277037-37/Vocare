import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { default: AuthenticatedPage } = await import(await clientModuleUrl('../app/page.tsx'));
const { FamilyTelemetry } = await import(await clientModuleUrl('../app/family-telemetry.tsx'));
const { vocareApi } = await import(await clientModuleUrl('../app/vocare-api.ts'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));
const session = { accessToken: 'test', accountId: 7, profileId: 8, role: 'family', email: 'test@example.com', emailVerified: true, isDemo: false };
const location = { id: 1, senior_id: 3, latitude: 23.45678, longitude: 121.23456, accuracy_m: 18, captured_at: '2026-09-16T01:02:03Z', received_at: '2026-09-16T01:03:00Z', source: 'network', client_event_id: 'test-location' };
const device = { id: 2, senior_id: 3, battery_percent: 37, is_charging: true, network_type: 'cellular', app_version: '2.3.4', captured_at: location.captured_at, received_at: location.received_at, client_event_id: 'test-device' };
let root, container, permissions, calls, empty, forbidden, locationFailure, deviceFailure, held, release, accountId;
function installFetch() {
  globalThis.fetch = async (url, options) => {
    calls.push({ url: String(url), options });
    if (url.endsWith('/auth/config')) return Response.json({ demo_mode: false });
    if (url.endsWith('/auth/me')) return Response.json({ account_id: accountId, profile_id: 8, role: 'family', email: 'test@example.com', name: '測試家屬', email_verified: true, is_demo: false });
    if (url.endsWith('/auth/logout')) return new Response(null, { status: 204 });
    if (url.endsWith('/auth/refresh') || url.endsWith('/auth/login')) return Response.json({ access_token: 'test' });
    if (url.endsWith('/seniors')) return Response.json([{ id: 3, name: '測試長者' }]);
    if (url.includes('/family-links/')) return Response.json(permissions);
    if (/locations\?|device-status/.test(url)) {
      if (held) await new Promise(resolve => release.push(resolve));
      if (forbidden) return Response.json({ error: { message: '長者尚未授權' } }, { status: 403 });
      if (url.includes('/locations?') && locationFailure) return Response.json({ error: { message: '位置服務暫時無法使用' } }, { status: 503 });
      if (url.includes('/device-status') && deviceFailure) return Response.json({ error: { message: '裝置服務暫時無法使用' } }, { status: 503 });
      return Response.json(url.includes('/locations?') ? (empty ? [] : [location]) : (empty ? null : device));
    }
    throw new Error(`Unexpected API ${url}`);
  };
}
async function mount() {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await act(async () => container.querySelector('[aria-label="位置與裝置"]').click());
}
async function refresh() { await act(async () => window.dispatchEvent(new window.Event('focus'))); }
const telemetryCalls = () => calls.filter(c => /locations\?|device-status/.test(c.url));
test.beforeEach(async () => {
  accountId = 7;
  window.happyDOM.setURL('http://localhost:5173/');
  permissions = { can_view_location: true, can_view_device: true };
  calls = []; empty = false; forbidden = false; locationFailure = false; deviceFailure = false; held = false; release = [];
  installFetch(); await auth.loginAccount('test@example.com', 'test-password'); calls = []; container = document.createElement('div'); document.body.append(container); root = createRoot(container);
});
test.afterEach(async () => { await act(async () => root.unmount()); container.remove(); await window.happyDOM.abort(); });
test('API paths, authentication and records', async () => {
  assert.deepEqual(await vocareApi.locations(session, 3, 7), [location]);
  assert.deepEqual(await vocareApi.latestDeviceStatus(session, 3), device);
  assert.deepEqual(calls.map(c => c.url), ['/api/v1/seniors/3/locations?limit=7', '/api/v1/seniors/3/device-status/latest']);
  assert.equal(calls[0].options.headers.Authorization, 'Bearer test');
});
test('real supplied values and Taipei time without fabricated online status', async () => {
  await mount();
  for (const value of ['23.45678', '121.23456', '18 公尺', '09:02:03', '網路定位', '37%', '充電中', '行動網路', '2.3.4']) assert.ok(container.textContent.includes(value), value);
  assert.doesNotMatch(container.querySelector('.family-location-device').textContent, /目前位置為|目前位置：|一切正常|Demo|台北市/);
  assert.equal(window.localStorage.length, 0); assert.equal(window.sessionStorage.length, 0);
});
test('empty responses', async () => {
  empty = true; await mount(); assert.match(container.textContent, /尚無位置回報/); assert.match(container.textContent, /尚無裝置回報/);
});

test('loading, empty and failure states are explicit and independent', async () => {
  await act(async () => root.render(createElement(FamilyTelemetry, {
    permissions,
    location: null,
    device: null,
    locationLoadState: 'loading',
    deviceLoadState: 'loading',
  })));
  assert.match(container.textContent, /正在取得位置資料/);
  assert.match(container.textContent, /正在取得裝置資料/);

  locationFailure = true;
  await mount();
  const locationRegion = container.querySelector('[aria-labelledby="location-heading"]');
  const deviceRegion = container.querySelector('[aria-labelledby="device-heading"]');
  assert.match(locationRegion.textContent, /位置讀取失敗/);
  assert.doesNotMatch(locationRegion.textContent, /尚無位置回報/);
  assert.match(deviceRegion.textContent, /37%/);

  locationFailure = false;
  deviceFailure = true;
  await refresh();
  assert.match(container.querySelector('[aria-labelledby="location-heading"]').textContent, /23\.45678/);
  assert.match(container.querySelector('[aria-labelledby="device-heading"]').textContent, /裝置讀取失敗/);
  assert.doesNotMatch(container.querySelector('[aria-labelledby="device-heading"]').textContent, /尚無裝置回報/);
});

test('invalid coordinates are not presented as a usable last location', async () => {
  await act(async () => root.render(createElement(FamilyTelemetry, {
    permissions,
    location: { ...location, latitude: 91 },
    device,
    locationLoadState: 'success',
    deviceLoadState: 'success',
  })));
  const locationRegion = container.querySelector('[aria-labelledby="location-heading"]');
  assert.match(locationRegion.textContent, /沒有有效座標/);
  assert.doesNotMatch(locationRegion.textContent, /最後回報座標/);
  assert.match(container.textContent, /最近一次裝置快照，不代表即時在線/);
});
test('independent permission gates and revocation clearing', async () => {
  permissions.can_view_device = false; await mount();
  assert.equal(telemetryCalls().length, 1); assert.match(container.textContent, /長者尚未授權/);
  permissions = { can_view_location: false, can_view_device: true }; calls = []; await refresh();
  assert.equal(telemetryCalls().length, 1); assert.ok(telemetryCalls()[0].url.endsWith('/device-status/latest'));
  assert.doesNotMatch(container.textContent, /23\.45678/); assert.match(container.textContent, /37%/);
  permissions.can_view_device = false; calls = []; await refresh();
  assert.equal(telemetryCalls().length, 0); assert.doesNotMatch(container.textContent, /37%|23\.45678/);
});
test('403 clears previously loaded data', async () => {
  await mount(); forbidden = true; await refresh(); assert.doesNotMatch(container.textContent, /37%|23\.45678/); assert.match(container.textContent, /讀取失敗/);
});
test('slow response cannot restore revoked data', async () => {
  await mount(); held = true; await refresh(); assert.equal(release.length, 2);
  permissions = {}; await refresh();
  assert.doesNotMatch(container.textContent, /37%|23\.45678/);
  await act(async () => release.forEach(resolve => resolve()));
  assert.doesNotMatch(container.textContent, /37%|23\.45678/);
});
test('actual account switch and logout clear telemetry and pending responses', async () => {
  await mount(); held = true; await refresh();
  permissions = {}; accountId = 9;
  await act(async () => { await auth.loginAccount('other@example.com', 'test-password'); });
  await act(async () => container.querySelector('[aria-label="位置與裝置"]').click());
  assert.doesNotMatch(container.textContent, /37%|23\.45678/);
  await act(async () => release.forEach(resolve => resolve()));
  assert.doesNotMatch(container.textContent, /37%|23\.45678/);
  held = false; permissions = { can_view_location: true, can_view_device: true }; await refresh();
  held = true; release = []; await refresh();
  await act(async () => { await auth.logoutAccount(); });
  await act(async () => release.forEach(resolve => resolve()));
  assert.match(container.textContent, /歡迎來到 VoCare/);
  assert.doesNotMatch(container.textContent, /37%|23\.45678/);
});
