import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window({ url: 'http://localhost:5173' });
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { createMapTransform, occupancyPixels, scanPoints } = await import(await clientModuleUrl('../app/robot/geometry.ts'));
const { parseRobotResponse, createRobotApi } = await import(await clientModuleUrl('../app/robot/client.ts'));
const { startRobotPolling } = await import(await clientModuleUrl('../app/robot/polling.ts'));
const { deriveRobotTelemetry } = await import(await clientModuleUrl('../app/robot/use-robot-telemetry.ts'));
const { RobotTelemetryProvider, RobotScanCard, RobotStatusDetails } = await import(await clientModuleUrl('../app/robot/device-telemetry.tsx'));
const session = { accessToken: 'robot-test-token', role: 'senior', profileId: 3 };
const map = { frame_id: 'map', width: 2, height: 2, resolution: .5, origin: { x: 10, y: -3, yaw: Math.PI / 2 }, data: [0, 100, -1, 50] };
const status = { online: true, lidar: true, map_available: true, map_updated_recently: true, localization: true, motor: 'not_connected', battery: null };
const pose = { frame_id: 'map', x: 9.5, y: -2.5, z: 0, yaw: Math.PI, yaw_degree: 180 };
const scan = { frame_id: 'laser', angle_min: 0, angle_max: 2 * Math.PI, angle_increment: Math.PI / 2, range_min: .1, range_max: 8, ranges: [1, 2, 3, 4] };
const close = (actual, expected) => assert.ok(Math.abs(actual - expected) < 1e-8, `${actual} != ${expected}`);
const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };

test('grid raster and world pose share origin, yaw, resolution, Y flip, aspect, zoom and pan', () => {
  for (const zoom of [1, 2.5]) {
    const transform = createMapTransform(map, { x: 600, y: 300 }, zoom, { x: 17, y: -12 });
    const world = transform.worldToCanvas(9.5, -2.5), grid = transform.gridToCanvas(1, 1);
    close(world.x, grid.x); close(world.y, grid.y);
    const restored = transform.canvasToWorld(world.x, world.y);
    close(restored.x, 9.5); close(restored.y, -2.5);
    close(transform.heading(Math.PI), -Math.PI / 2);
    close(transform.gridToCanvas(1, 0).x - transform.gridToCanvas(0, 0).x, transform.scale);
    close(transform.gridToCanvas(0, 0).y - transform.gridToCanvas(0, 1).y, transform.scale);
  }
  // Top canvas row is the last ROS row; free white, occupied dark, unknown light gray.
  assert.deepEqual([...occupancyPixels(map)], [211,211,211,255,152,152,152,255,255,255,255,255,48,48,48,255]);
  const nonSquare = createMapTransform({ ...map, width: 8, height: 2 }, { x: 500, y: 300 });
  close(nonSquare.scale * 8 / (nonSquare.scale * 2), 4);
});

test('radar skips invalid ranges while preserving original indices and forward/left orientation', () => {
  const points = scanPoints({ ...scan, ranges: [null, 2, NaN, Infinity, -1, .05, 9, 4] }, { x: 400, y: 400 });
  assert.deepEqual(points.map(p => p.index), [1, 7]);
  close(points[0].x, 156); close(points[0].y, 200);
  close(points[1].x, 288); close(points[1].y, 200);
  const forward = scanPoints(scan, { x: 400, y: 400 })[0];
  close(forward.x, 200); close(forward.y, 178);
  assert.equal(scanPoints({ ...scan, ranges: [null, null] }, { x: 400, y: 400 }).length, 0);
});

test('API validates ready payloads, map dimensions and finite pose, without inventing unavailable data', () => {
  assert.deepEqual(parseRobotResponse('status', status), status);
  assert.deepEqual(parseRobotResponse('map', { ready: false }), { ready: false, map: null, age_seconds: null });
  for (const broken of [{ ...map, data: [0] }, { ...map, resolution: 0 }, { ...map, width: 0 }, { ...map, origin: { x: 0, y: 0, yaw: NaN } }]) {
    assert.throws(() => parseRobotResponse('map', { ready: true, map: broken }));
  }
  assert.throws(() => parseRobotResponse('pose', { ready: true, pose: { ...pose, x: Infinity } }));
  assert.throws(() => parseRobotResponse('status', { ...status, battery: 101 }));
  assert.throws(() => parseRobotResponse('scan', { ready: true, scan: { ...scan, angle_increment: 0 } }));
});

test('API uses the same-origin gateway, credentials, session token, cancellation and safe errors', async () => {
  const original = globalThis.fetch;
  try {
    let captured;
    globalThis.fetch = async (url, options) => { captured = { url, options }; return Response.json(status); };
    const controller = new AbortController();
    assert.deepEqual(await createRobotApi(session, 3).status(controller.signal), status);
    assert.equal(captured.url, '/robot-api/api/status');
    assert.equal(captured.options.credentials, 'include');
    assert.equal(captured.options.cache, 'no-store');
    assert.equal(captured.options.headers.Authorization, 'Bearer robot-test-token');
    assert.equal(captured.options.headers['X-VoCare-Senior-Id'], '3');
    assert.equal(captured.options.signal, controller.signal);
    globalThis.fetch = async () => new Response('private upstream details', { status: 503 });
    await assert.rejects(createRobotApi(session, 3).status(controller.signal), error => error.status === 503 && !error.message.includes('private'));
    globalThis.fetch = async () => { throw new TypeError('offline'); };
    await assert.rejects(createRobotApi(session, 3).pose(controller.signal));
  } finally { globalThis.fetch = original; }
});

test('polling never overlaps, aborts deadlines, retries and ignores late replies after cleanup', async t => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'], now: 10000 });
  let calls = 0, resolve, activeSignal, values = [], errors = [];
  const stop = startRobotPolling({ interval: 200, timeout: 1000,
    request: signal => { calls++; activeSignal = signal; return new Promise(done => { resolve = done; }); },
    onData: value => values.push(value), onError: error => errors.push(error),
  });
  t.mock.timers.tick(900); await flush(); assert.equal(calls, 1);
  t.mock.timers.tick(100); assert.equal(activeSignal.aborted, true);
  resolve('late timed-out value'); await flush();
  assert.deepEqual(values, []); assert.equal(errors.length, 1);
  t.mock.timers.tick(1); await flush(); assert.equal(calls, 2);
  stop(); assert.equal(activeSignal.aborted, true);
  resolve('after-unmount'); await flush(); t.mock.timers.tick(5000); await flush();
  assert.equal(calls, 2); assert.deepEqual(values, []);
});

test('stale status/pose, mismatched frames and localization failure cannot yield live location', () => {
  const resource = data => ({ data, at: 10000, ok: true, invalidatedAt: 0, deniedAt: 0 });
  const resources = { status: resource(status), map: resource({ ready: true, map, age_seconds: 1 }), pose: resource({ ready: true, pose }), scan: resource({ ready: true, scan }) };
  assert.equal(deriveRobotTelemetry(resources, 10000, true, true).pose, pose);
  assert.equal(deriveRobotTelemetry(resources, 11501, true, true).pose, null);
  assert.equal(deriveRobotTelemetry(resources, 15001, true, true).online, false);
  for (const patch of [{ data: { ...status, localization: false } }, { ok: false }, { data: { ...status, online: false } }]) {
    assert.equal(deriveRobotTelemetry({ ...resources, status: { ...resources.status, ...patch } }, 10000, true, true).pose, null);
  }
  assert.equal(deriveRobotTelemetry({ ...resources, pose: resource({ ready: false, pose: null }) }, 10000, true, true).pose, null);
  assert.equal(deriveRobotTelemetry({ ...resources, pose: resource({ ready: true, pose: { ...pose, frame_id: 'odom' } }) }, 10000, true, true).pose, null);
  const offline = deriveRobotTelemetry({ ...resources, status: { ...resources.status, ok: false } }, 10000, true, true);
  assert.equal(offline.map, map); assert.equal(offline.mapStale, true); assert.equal(offline.scan, null);
  const revoked = { ...resources, scan: { ...resources.scan, deniedAt: 10001 } };
  assert.equal(deriveRobotTelemetry(revoked, 10001, true, true).map, null);
  assert.equal(deriveRobotTelemetry(revoked, 10001, false, false).map, null);
  const reauthorized = { ...revoked, status: { ...resources.status, at: 10002 } };
  assert.equal(deriveRobotTelemetry(reauthorized, 10002, true, false).map, null);
  assert.equal(deriveRobotTelemetry({ ...reauthorized, map: { ...resources.map, at: 10003 } }, 10003, true, false).map, map);
});

test('robot card polls at the requested rates, changes modes, clears failed location and cancels on exit', async t => {
  t.mock.timers.enable({ apis: ['setTimeout', 'setInterval', 'Date'], now: 100000 });
  const original = globalThis.fetch;
  const host = document.createElement('div'); document.body.append(host); const root = createRoot(host);
  let offline = false, localized = true, poseReady = true, missingMap = false, pendingScan = false, scanSignal, resolveScan;
  const calls = [];
  globalThis.fetch = async (url, options) => {
    const path = String(url).split('/').at(-1); calls.push({ path, options });
    if (offline) throw new TypeError('offline');
    if (path === 'status') return Response.json({ ...status, localization: localized });
    if (path === 'map') return Response.json({ ready: !missingMap, map, age_seconds: .2 });
    if (path === 'pose') return Response.json({ ready: poseReady, pose });
    if (pendingScan) { scanSignal = options.signal; await new Promise(resolve => { resolveScan = resolve; }); }
    return Response.json({ ready: true, scan });
  };
  const click = async name => act(async () => [...host.querySelectorAll('button')].find(button => button.textContent === name).click());
  const advance = async ms => act(async () => { t.mock.timers.tick(ms); await flush(); });
  try {
    await act(async () => root.render(createElement(RobotTelemetryProvider, { session, seniorId: 3 }, createElement(RobotScanCard), createElement(RobotStatusDetails))));
    assert.deepEqual(calls.map(c => c.path).sort(), ['map', 'pose', 'status']);
    assert.match(host.textContent, /即時位置與朝向/); assert.match(host.textContent, /馬達連線尚未串接電池電量尚未串接/);
    assert.ok(host.querySelector('canvas[aria-label*="箭頭顯示機器人位置"]'));
    await advance(500); assert.equal(calls.filter(c => c.path === 'pose').length, 2);
    await click('即時雷達'); assert.equal(calls.filter(c => c.path === 'scan').length, 1);
    await advance(200); assert.equal(calls.filter(c => c.path === 'scan').length, 2);
    pendingScan = true; await advance(200); assert.ok(scanSignal);
    await click('室內地圖'); assert.equal(scanSignal.aborted, true);
    await act(async () => { resolveScan(); await flush(); });
    poseReady = false; await advance(500);
    assert.equal(host.querySelector('canvas[aria-label*="箭頭顯示機器人位置"]'), null);
    assert.match(host.textContent, /目前無有效即時位置/);
    poseReady = true; localized = false; await advance(2000);
    assert.match(host.textContent, /室內定位定位失效/);
    offline = true; await advance(2000);
    assert.match(host.textContent, /裝置未連線/); assert.match(host.textContent, /上次取得的資料・非即時地圖/);
    offline = false; localized = true; missingMap = true; await advance(5000);
    assert.match(host.textContent, /上次取得的資料・非即時地圖/);
    missingMap = false; await advance(5000); await advance(500);
    assert.match(host.textContent, /即時位置與朝向/);
    await act(async () => root.unmount()); const count = calls.length;
    await advance(10000); assert.equal(calls.length, count);
  } finally { await act(async () => root.unmount()); host.remove(); globalThis.fetch = original; }
});

test('family and demo identities cannot start robot polling', async () => {
  const original = globalThis.fetch; let calls = 0;
  globalThis.fetch = async () => { calls++; return Response.json(status); };
  const host = document.createElement('div'), root = createRoot(host);
  try {
    await act(async () => root.render(createElement(RobotTelemetryProvider, { session: { ...session, role: 'family' }, seniorId: 3 }, createElement(RobotScanCard))));
    assert.equal(calls, 0); assert.match(host.textContent, /等待建圖資料/);
    await act(async () => root.render(createElement(RobotTelemetryProvider, { session: { ...session, isDemo: true }, seniorId: 3 }, createElement(RobotScanCard))));
    assert.equal(calls, 0);
  } finally { await act(async () => root.unmount()); globalThis.fetch = original; }
});
