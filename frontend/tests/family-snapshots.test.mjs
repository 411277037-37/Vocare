import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window({ url: 'http://localhost:5173/' });
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { FamilySnapshots } = await import(await clientModuleUrl('../app/family-snapshots.tsx'));
const session = { role: 'senior', profileId: 3, accessToken: 'snapshot-test' };
let root, host, calls, record, failUpload, objectCounter, album;
const originalCreate = URL.createObjectURL;
const originalRevoke = URL.revokeObjectURL;
const button = label => [...(document.querySelector('[role="dialog"]') ?? document).querySelectorAll('button')].find(element => element.getAttribute('aria-label') === label || element.textContent.trim() === label);
async function click(label) { assert.ok(button(label), label); await act(async () => button(label).click()); }
async function fill(element, value) { await act(async () => { Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(element, value); element.dispatchEvent(new window.Event('input', { bubbles: true })); }); }
async function render() { await act(async () => root.render(createElement(FamilySnapshots, { session, seniorId: 3 }))); }
const writes = () => calls.filter(call => !['GET', undefined].includes(call.options.method));

test.beforeEach(() => {
  calls = []; record = null; failUpload = false; objectCounter = 0; album = [];
  URL.createObjectURL = () => `blob:snapshot-${++objectCounter}`;
  URL.revokeObjectURL = () => {};
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, options });
    if (url.endsWith('/seniors/3/memory-moments?limit=50')) return Response.json(album);
    if (url.endsWith('/memory-moments/31/image')) return new Response(new Blob(['family-photo'], { type: 'image/jpeg' }));
    if (url.endsWith('/seniors/3/memory-moments') && options.method === 'POST') {
      record = { ...JSON.parse(options.body), id: 21, senior_id: 3, created_by_role: 'senior', created_by_name: '測試長者', created_by_account_id: 3, image_status: 'pending', created_at: '2026-11-29T01:00:00Z', updated_at: '2026-11-29T01:00:00Z' };
      return Response.json(record, { status: 201 });
    }
    if (url.endsWith('/memory-moments/21/image') && options.method === 'PUT') return failUpload ? Response.json({}, { status: 503 }) : Response.json({ ...record, image_status: 'ready' });
    if (url.endsWith('/memory-moments/21/image')) return new Response(new Blob(['test-photo'], { type: 'image/png' }));
    if (url.endsWith('/memory-moments/21') && options.method === 'DELETE') return new Response(null, { status: 204 });
    throw new Error(`Unexpected request: ${options.method || 'GET'} ${url}`);
  };
  host = document.createElement('div'); document.body.append(host); root = createRoot(host);
});
test.afterEach(async () => { await act(async () => root.unmount()); host.remove(); await window.happyDOM.abort(); URL.createObjectURL = originalCreate; URL.revokeObjectURL = originalRevoke; });

test('one example photo, gallery and photo details stay labelled and never publish examples', async () => {
  await render();
  assert.equal(host.contains(button('分享我的生活')), false);
  assert.equal(button('分享我的生活').parentElement, document.body);
  assert.equal(host.querySelectorAll('.family-snapshot-tile img').length, 1);
  assert.match(host.textContent, /家人快照.*生活分享示意/s);
  assert.doesNotMatch(host.textContent, /今天 10:15|昨天 21:40/);
  await click('查看全部家人快照');
  assert.equal(document.querySelectorAll('.family-snapshots-gallery > button').length, 3);
  await click('查看示意照片：公園散步');
  assert.match(document.querySelector('.family-snapshot-detail').textContent, /這是生活分享示意照片/);
  await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.equal(writes().length, 0);
});

const currentPhoto = () => host.querySelector('.family-snapshot-tile img')?.alt;
test('arrows and keyboard move one photo at a time and respect the first and last photos', async () => {
  await render();
  assert.equal(currentPhoto(), '公園散步');
  assert.equal(button('上一張照片').disabled, true);
  assert.equal(button('下一張照片').disabled, false);
  await click('下一張照片');
  assert.equal(currentPhoto(), '午後咖啡時光');
  assert.equal(host.querySelectorAll('.family-snapshot-tile img').length, 1);
  assert.equal(host.querySelector('.family-snapshots-controls [role="status"]').getAttribute('aria-label'), '第 2 張，共 3 張');
  await click('下一張照片');
  assert.equal(currentPhoto(), '花開的日子');
  assert.equal(button('下一張照片').disabled, true);
  await act(async () => host.querySelector('.family-snapshot-tile').dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true, cancelable: true })));
  assert.equal(currentPhoto(), '午後咖啡時光');
  await click('上一張照片');
  assert.equal(currentPhoto(), '公園散步');
  assert.equal(button('上一張照片').disabled, true);
  assert.equal(writes().length, 0);
});

function pointerEvent(type, x, y = 50) {
  const event = new window.Event(type, { bubbles: true });
  Object.defineProperties(event, { clientX: { value: x }, clientY: { value: y }, pointerId: { value: 1 }, button: { value: 0 }, isPrimary: { value: true } });
  return event;
}
test('horizontal swipes advance once without opening details; vertical scroll and cancellation do not advance', async () => {
  await render();
  const tile = host.querySelector('.family-snapshot-tile');
  await act(async () => {
    tile.dispatchEvent(pointerEvent('pointerdown', 240));
    tile.dispatchEvent(pointerEvent('pointerup', 100));
    tile.click();
  });
  assert.equal(currentPhoto(), '午後咖啡時光');
  assert.equal(document.querySelector('[role="dialog"]'), null);
  await act(async () => {
    tile.dispatchEvent(pointerEvent('pointerdown', 240, 50));
    tile.dispatchEvent(pointerEvent('pointerup', 160, 250));
    tile.click();
  });
  assert.equal(currentPhoto(), '午後咖啡時光');
  assert.equal(document.querySelector('[role="dialog"]'), null);
  await act(async () => {
    tile.dispatchEvent(pointerEvent('pointerdown', 240));
    tile.dispatchEvent(pointerEvent('pointercancel', 200));
    tile.dispatchEvent(pointerEvent('pointerup', 100));
  });
  assert.equal(currentPhoto(), '午後咖啡時光');
  await act(async () => {
    tile.dispatchEvent(pointerEvent('pointerdown', 100));
    tile.dispatchEvent(pointerEvent('pointerup', 240));
    tile.click();
  });
  assert.equal(currentPhoto(), '公園散步');
  assert.equal(host.querySelectorAll('.family-snapshot-tile img').length, 1);
  assert.equal(writes().length, 0);
});

async function submitPhoto() {
  await click('分享我的生活');
  const input = document.querySelector('input[type="file"]');
  const file = new window.File(['photo'], 'life.png', { type: 'image/png' });
  Object.defineProperty(input, 'files', { configurable: true, value: [file] });
  await act(async () => input.dispatchEvent(new window.Event('change', { bubbles: true })));
  await fill(document.querySelector('input[type="date"]'), '2026-11-29');
  await fill(document.querySelector('input[maxlength="120"]'), '今天的生活照片');
  await act(async () => document.querySelector('.memory-add form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })));
  return file;
}

test('sharing uses the bound album and replaces the example carousel only after upload succeeds', async () => {
  await render(); const file = await submitPhoto();
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.match(host.textContent, /生活照片已儲存/);
  assert.equal(host.querySelectorAll('.family-snapshot-tile').length, 1);
  assert.doesNotMatch(host.textContent, /示意照片/);
  assert.equal(button('上一張照片').disabled, true);
  assert.equal(button('下一張照片').disabled, true);
  const post = writes().find(call => call.options.method === 'POST');
  assert.equal(post.options.headers.Authorization, 'Bearer snapshot-test');
  assert.equal(JSON.parse(post.options.body).title, '今天的生活照片');
  assert.equal(writes().find(call => call.options.method === 'PUT').options.body, file);
});

test('a failed upload keeps the preview for retry and compensates pending metadata', async () => {
  await render(); failUpload = true; await submitPhoto();
  assert.match(document.querySelector('[role="dialog"]').textContent, /儲存服務目前尚未啟用/);
  assert.ok(document.querySelector('.memory-add figure img'));
  assert.equal(writes().filter(call => call.options.method === 'DELETE').length, 1);
  assert.match(host.textContent, /生活分享示意/);
  assert.doesNotMatch(host.textContent, /生活照片已儲存/);
});

test('a snapshot a family member shared shows on the senior page instead of the examples', async () => {
  album = [{ id: 31, senior_id: 3, title: '生活快照', description: '今天的晚餐', memory_date: '2026-11-29', visual_description: '', image_width: 800, image_height: 600,
    created_by_role: 'family', created_by_name: '小美', created_by_account_id: 9, image_status: 'ready', created_at: '2026-11-29T02:00:00Z', updated_at: '2026-11-29T02:00:00Z' }];
  await render();
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });
  assert.doesNotMatch(host.textContent, /示意照片/);
  assert.match(host.textContent, /小美.*今天的晚餐/s);
  assert.equal(currentPhoto(), '生活快照');
  assert.ok(calls.some(call => call.url.endsWith('/memory-moments/31/image')));
  assert.equal(writes().length, 0);
});
