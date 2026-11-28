// Isolated browser verification: synthetic VoCare identity, no application database.
// --live uses only GETs against the explicitly supplied Pi; no live map screenshots are saved.
import assert from 'node:assert/strict';
import { createServer as createHttpServer } from 'node:http';
import { mkdir } from 'node:fs/promises';
import { existsSync } from 'node:fs';
import { chromium, expect } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';
import { createServer } from 'vite';

const live = process.argv.includes('--live');
if (live && !process.env.ROBOT_API_BASE_URL) throw new Error('--live requires ROBOT_API_BASE_URL');
let offline = false, localized = true;
const map = { frame_id: 'map', width: 80, height: 60, resolution: .1, origin: { x: -4, y: -3, yaw: Math.PI / 6 },
  data: Array.from({ length: 4800 }, (_, i) => { const x = i % 80, y = Math.floor(i / 80); return x < 5 || x > 74 || y < 5 || y > 54 ? -1 : x === 5 || x === 74 || y === 5 || y === 54 || (x === 40 && y < 35) ? 100 : 0; }) };
const fixture = {
  status: () => ({ online: true, lidar: true, map_available: true, map_updated_recently: true, localization: localized, motor: 'not_connected', battery: null }),
  map: () => ({ ready: true, age_seconds: .1, map }),
  pose: () => ({ ready: localized, pose: { frame_id: 'map', x: -4 + Math.cos(Math.PI / 6) * 2 - Math.sin(Math.PI / 6) * 3, y: -3 + Math.sin(Math.PI / 6) * 2 + Math.cos(Math.PI / 6) * 3, z: 0, yaw: Math.PI / 2, yaw_degree: 90 } }),
  scan: () => ({ ready: true, scan: { frame_id: 'laser', angle_min: -Math.PI, angle_max: Math.PI, angle_increment: Math.PI / 180, range_min: .05, range_max: 12,
    ranges: Array.from({ length: 360 }, (_, i) => i % 10 === 0 ? null : 3 / Math.max(Math.abs(Math.cos(i * Math.PI / 180)), .5)) } }),
};
const calls = [];
const backend = createHttpServer((req, res) => {
  const path = req.url.split('?')[0];
  let value = [];
  if (path === '/api/v1/auth/config') value = { demo_mode: false };
  else if (path === '/api/v1/auth/refresh') value = { access_token: 'isolated-robot-verification' };
  else if (path === '/api/v1/auth/me') value = { account_id: 1, profile_id: 3, role: 'senior', email: 'robot-verification@example.test', name: '測試長者', email_verified: true, is_demo: false };
  else if (path === '/api/v1/seniors') value = [{ id: 3, name: '測試長者' }];
  else if (path.endsWith('/settings')) value = { height_cm: null, weight_kg: null, camera_enabled: false, microphone_enabled: false, updated_at: new Date().toISOString() };
  else if (path.endsWith('/avatar')) value = { has_avatar: false, updated_at: null };
  else if (/daily-summary|weekly-trend|device-status/.test(path)) value = null;
  else if (path.endsWith('/daily-self-report')) value = { senior_id: 3, sleep_status: null, physical_status: null, has_eaten: null, day_ends_at: new Date(Date.now() + 3600000).toISOString() };
  else if (path.endsWith('/water-intake')) value = { senior_id: 3, total_ml: 0, undo_id: null, day_ends_at: new Date(Date.now() + 3600000).toISOString() };
  res.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'no-store' }); res.end(JSON.stringify(value));
});
const robotFixture = createHttpServer((req, res) => {
  calls.push(req.url);
  res.writeHead(offline ? 503 : 200, { 'Content-Type': 'application/json' });
  res.end(JSON.stringify(offline ? {} : fixture[req.url.split('/').at(-1)]?.() ?? {}));
});
const listen = server => new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const origin = server => `http://127.0.0.1:${server.address().port}`;
let vite, browser;
try {
  await listen(backend); await listen(robotFixture);
  process.env.VOCARE_BACKEND_PROXY_TARGET = origin(backend);
  process.env.ROBOT_API_BASE_URL = live ? process.env.ROBOT_API_BASE_URL : origin(robotFixture);
  process.env.ROBOT_API_SENIOR_ID = '3';
  delete process.env.VITE_API_BASE_URL;
  vite = await createServer({ server: { host: '127.0.0.1', port: 0, open: false }, logLevel: 'error' });
  await vite.listen();
  browser = await chromium.launch({ headless: true, channel: existsSync(chromium.executablePath()) ? 'chromium' : 'chrome' });
  const context = await browser.newContext({ viewport: { width: 1440, height: 1100 }, locale: 'zh-TW', timezoneId: 'Asia/Taipei' });
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(origin(vite.httpServer));
  await page.getByRole('button', { name: '更多功能', exact: true }).click();
  await page.getByRole('button', { name: '機器人與裝置', exact: true }).click();
  const center = page.locator('[aria-label="裝置管理中心"]');
  const card = center.locator('.device-scan-card');
  await expect(card.getByText('裝置已連線', { exact: true })).toBeVisible({ timeout: 20000 });
  await expect(card.locator('canvas')).toHaveAttribute('aria-label', /室內地圖/);
  await expect(card.getByText('即時位置與朝向', { exact: true })).toBeVisible({ timeout: 12000 });
  const colored = await card.locator('canvas').evaluate(canvas => {
    const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
    let nonTransparent = 0, blue = 0;
    for (let i = 0; i < pixels.length; i += 4) { if (pixels[i + 3]) nonTransparent++; if (pixels[i + 2] > pixels[i] + 50 && pixels[i + 1] > pixels[i] + 30) blue++; }
    return { nonTransparent, blue };
  });
  assert.ok(colored.nonTransparent > 1000, 'occupancy raster rendered'); assert.ok(colored.blue > 10, 'pose arrow rendered');
  await card.getByRole('button', { name: '放大地圖', exact: true }).click();
  await card.getByRole('button', { name: '重新置中', exact: true }).click();
  assert.equal(calls.filter(path => path.endsWith('/scan')).length, 0);
  await card.getByRole('button', { name: '即時雷達', exact: true }).click();
  await expect(card.locator('canvas')).toHaveAttribute('aria-label', /即時雷達掃描/);
  const radarPixels = await card.locator('canvas').evaluate(canvas => {
    const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
    let red = 0; for (let i = 0; i < pixels.length; i += 4) if (pixels[i] > pixels[i + 1] + 50 && pixels[i + 3]) red++;
    return red;
  });
  assert.ok(radarPixels > 100, 'real/fixture scan points rendered');
  await card.getByRole('button', { name: '室內地圖', exact: true }).click();
  await context.setOffline(true);
  await expect(card.getByText('裝置未連線・尚未連線', { exact: true })).toBeVisible();
  await expect(card.getByText('目前無有效即時位置', { exact: true })).toBeVisible();
  await context.setOffline(false);
  await expect(card.getByText('即時位置與朝向', { exact: true })).toBeVisible({ timeout: 12000 });
  if (!live) {
    localized = false;
    await expect(card.getByText('目前無有效即時位置', { exact: true })).toBeVisible();
    await expect(card.locator('canvas')).toHaveAttribute('aria-label', /目前無有效定位/);
    offline = true;
    await expect(card.getByText('上次取得的資料・非即時地圖', { exact: true })).toBeVisible();
    offline = false; localized = true;
    await expect(card.getByText('即時位置與朝向', { exact: true })).toBeVisible();
  }
  for (const [width, scale] of [[1440, 1], [390, 2]]) {
    await page.setViewportSize({ width, height: 1100 });
    await page.evaluate(value => { document.documentElement.style.fontSize = `${value * 100}%`; }, scale);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, `no overflow at ${width}px / font ${scale}x`);
    const violations = (await new AxeBuilder({ page }).include('[aria-label="裝置管理中心"]').analyze()).violations.filter(v => ['critical', 'serious'].includes(v.impact));
    assert.deepEqual(violations.map(v => ({ id: v.id, elements: v.nodes.map(n => n.target) })), []);
    if (!live) {
      await mkdir('outputs/robot-verification', { recursive: true });
      await card.screenshot({ path: `outputs/robot-verification/map-${width}.png` });
    }
  }
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.evaluate(() => { document.documentElement.style.fontSize = '100%'; });
  await page.getByRole('button', { name: '設定與隱私', exact: true }).click();
  await expect(page.locator('.settings-summary-card')).toHaveCount(3);
  await expect(page.locator('.settings-page-panel')).toHaveCount(3);
  await expect(page.getByRole('dialog')).toHaveCount(0);
  assert.deepEqual(errors, []);
  console.log(`Robot browser verification passed (${live ? 'live GET-only Pi telemetry' : 'isolated fixtures'}): map/pose pixels, radar pixels, controls, 390px/200% text, accessibility, existing settings navigation.`);
} finally {
  await browser?.close(); await vite?.close();
  backend.closeAllConnections(); robotFixture.closeAllConnections();
  await Promise.all([new Promise(resolve => backend.close(resolve)), new Promise(resolve => robotFixture.close(resolve))]);
}
