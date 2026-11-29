import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window({ url: 'http://localhost:5173/' });
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: window.navigator });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { FamilySnapshotCamera } = await import(await clientModuleUrl('../app/family-snapshot-camera.tsx'));
const originalCreate = URL.createObjectURL;
const originalRevoke = URL.revokeObjectURL;
const session = { role: 'family', profileId: 9, accessToken: 'family-camera-token' };
let host, root, requests, cameraRequests, stops, revoked, urlIndex, failUpload, denyCamera, heldCamera;
const findButton = label => [...(document.querySelector('[role="dialog"]') ?? document).querySelectorAll('button')].find(button => button.getAttribute('aria-label') === label || button.textContent.trim() === label);
async function click(label) { const button = findButton(label); assert.ok(button, label); await act(async () => button.click()); }
async function render() { await act(async () => root.render(createElement(FamilySnapshotCamera, { session, seniorId: 4 }))); }
const stream = () => {
  const result = new window.MediaStream();
  result.getTracks = () => [{ stop() { stops++; } }];
  return result;
};

test.beforeEach(() => {
  requests = []; cameraRequests = []; stops = 0; revoked = []; urlIndex = 0; failUpload = false; denyCamera = false; heldCamera = null;
  URL.createObjectURL = () => `blob:camera-${++urlIndex}`;
  URL.revokeObjectURL = url => revoked.push(url);
  Object.defineProperty(window.navigator, 'mediaDevices', { configurable: true, value: { getUserMedia: async options => {
    cameraRequests.push(options);
    if (denyCamera) throw Object.assign(new Error('denied'), { name: 'NotAllowedError' });
    if (heldCamera) return heldCamera;
    return stream();
  } } });
  window.HTMLVideoElement.prototype.play = async () => {};
  window.HTMLCanvasElement.prototype.getContext = () => ({ drawImage() {}, translate() {}, scale() {} });
  window.HTMLCanvasElement.prototype.toBlob = callback => callback(new Blob(['captured-jpeg'], { type: 'image/jpeg' }));
  globalThis.fetch = async (url, options = {}) => {
    requests.push({ url, options });
    if (url.endsWith('/seniors/4/memory-moments') && options.method === 'POST') return Response.json({ id: 22, ...JSON.parse(options.body) }, { status: 201 });
    if (url.endsWith('/memory-moments/22/image') && options.method === 'PUT') return failUpload ? Response.json({}, { status: 503 }) : Response.json({ id: 22, image_status: 'ready' });
    if (url.endsWith('/memory-moments/22') && options.method === 'DELETE') return new Response(null, { status: 204 });
    if (url.endsWith('/seniors/4/memory-moments?limit=50')) return Response.json([]);
    throw new Error(`Unexpected request: ${options.method ?? 'GET'} ${url}`);
  };
  host = document.createElement('div'); document.body.append(host); root = createRoot(host);
});
test.afterEach(async () => { await act(async () => root.unmount()); host.remove(); await window.happyDOM.abort(); URL.createObjectURL = originalCreate; URL.revokeObjectURL = originalRevoke; });

test('floating trigger uses a body portal, opens without starting the camera and closes with focus restored', async () => {
  await render();
  const trigger = findButton('拍快照');
  assert.ok(trigger);
  assert.equal(host.contains(trigger), false);
  trigger.focus();
  await click('拍快照');
  assert.ok(document.querySelector('[role="dialog"]'));
  assert.equal(cameraRequests.length, 0);
  assert.equal(requests.length, 0);
  await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.equal(document.activeElement, trigger);
});

test('camera capture previews locally, stops the camera and uploads only after explicit sharing', async () => {
  await render(); await click('拍快照'); await click('開啟相機');
  assert.equal(cameraRequests.length, 1);
  assert.equal(cameraRequests[0].audio, false);
  assert.equal(findButton('拍照').disabled, true);
  const video = document.querySelector('video');
  Object.defineProperties(video, { videoWidth: { configurable: true, value: 1280 }, videoHeight: { configurable: true, value: 720 } });
  await act(async () => video.dispatchEvent(new window.Event('loadeddata', { bubbles: true })));
  await click('拍照');
  assert.ok(document.querySelector('img[alt="準備分享的快照預覽"]'));
  assert.equal(document.querySelector('video'), null);
  assert.equal(stops, 1);
  assert.equal(requests.length, 0);
  await click('分享給家人');
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.match(document.querySelector('.snapshot-camera-toast').textContent, /快照已分享給家人/);
  assert.equal(requests.length, 2);
  assert.equal(requests[0].options.headers.Authorization, 'Bearer family-camera-token');
  assert.equal(JSON.parse(requests[0].options.body).title, '生活快照');
  assert.equal(requests[1].options.body.type, 'image/jpeg');
  assert.ok(revoked.includes('blob:camera-1'));
});

test('permission denial allows album selection, and a failed upload preserves the photo for retry', async () => {
  denyCamera = true;
  await render(); await click('拍快照'); await click('開啟相機');
  assert.match(document.querySelector('[role="alert"]').textContent, /尚未允許使用相機/);
  const input = document.querySelector('input[type="file"]');
  Object.defineProperty(input, 'files', { configurable: true, value: [new window.File(['photo'], 'family.png', { type: 'image/png' })] });
  await act(async () => input.dispatchEvent(new window.Event('change', { bubbles: true })));
  const preview = document.querySelector('img').src;
  assert.equal(requests.length, 0);
  failUpload = true; await click('分享給家人');
  assert.match(document.querySelector('[role="alert"]').textContent, /照片已保留/);
  assert.equal(document.querySelector('img').src, preview);
  assert.equal(requests.filter(request => request.options.method === 'DELETE').length, 1);
  assert.equal(document.querySelector('.snapshot-camera-toast'), null);
  failUpload = false; await click('分享給家人');
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.match(document.querySelector('.snapshot-camera-toast').textContent, /快照已分享/);
});

test('closing during a pending camera request stops the late stream without restoring the dialog', async () => {
  let release;
  heldCamera = new Promise(resolve => { release = resolve; });
  await render(); await click('拍快照'); await click('開啟相機');
  await click('關閉快照相機');
  await act(async () => release(stream()));
  assert.equal(stops, 1);
  assert.equal(document.querySelector('[role="dialog"]'), null);
  assert.equal(requests.length, 0);
});

test('switching cameras releases the old stream and requests the opposite facing mode without audio', async () => {
  await render(); await click('拍快照'); await click('開啟相機');
  assert.equal(cameraRequests[0].video.facingMode.ideal, 'environment');
  await click('切換前後鏡頭');
  assert.equal(cameraRequests.length, 2);
  assert.equal(cameraRequests[1].video.facingMode.ideal, 'user');
  assert.equal(cameraRequests[1].audio, false);
  assert.equal(stops, 1);
  assert.ok(document.querySelector('.snapshot-camera-frame.is-selfie video'));
  await click('關閉快照相機');
  assert.equal(stops, 2);
});

test('the archive is loaded on demand and opening it stops the camera', async () => {
  await render(); await click('拍快照'); await click('開啟相機');
  assert.equal(requests.length, 0);
  await click('開啟快照相簿');
  assert.equal(stops, 1);
  assert.equal(document.querySelector('video'), null);
  assert.match(document.querySelector('[role="dialog"]').textContent, /還沒有快照/);
  assert.equal(requests[0].options.headers.Authorization, 'Bearer family-camera-token');
  await click('返回拍照');
  assert.ok(findButton('開啟相機'));
  assert.equal(cameraRequests.length, 1);
});
