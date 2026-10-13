import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { MemoryMoments } = await import(await clientModuleUrl('../app/memory-moments.tsx'));
const { useMemoryMomentsSession } = await import(await clientModuleUrl('../app/memory-session.ts'));
const { default: AuthenticatedPage } = await import(await clientModuleUrl('../app/page.tsx'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));

const memories = Array.from({ length: 5 }, (_, index) => ({
  id: `memory-${index + 1}`, imageUrl: `/memories/test-${index + 1}.svg`, altText: `第 ${index + 1} 張測試回憶`,
  title: `測試回憶 ${index + 1}`, description: `第 ${index + 1} 張回憶描述`, memoryDate: `2026-0${index + 1}-0${index + 1}`,
  createdBy: '合成測試者', createdByRole: index % 2 ? 'family' : 'senior',
}));
let root, container, objectCounter, revoked, role;
const originalCreateObjectURL = URL.createObjectURL;
const originalRevokeObjectURL = URL.revokeObjectURL;
function MemoryHarness() { const memorySession = useMemoryMomentsSession(memories); return createElement(MemoryMoments, { seniorId: 3, viewerName: '合成測試者', viewerRole: 'senior', memorySession }); }
async function renderMemory() { await act(async () => root.render(createElement(MemoryHarness))); }
async function click(label) { const button = [...container.querySelectorAll('button')].find(item => item.getAttribute('aria-label') === label || item.textContent.includes(label)); assert.ok(button, label); await act(async () => button.click()); }
async function inputValue(element, value) { await act(async () => { const prototype = element.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype; Object.getOwnPropertyDescriptor(prototype, 'value').set.call(element, value); element.dispatchEvent(new window.Event('input', { bubbles: true })); }); }
function pointerEvent(type, clientX, pointerId = 1) { const event = new window.Event(type, { bubbles: true, cancelable: true }); Object.defineProperties(event, { clientX: { value: clientX }, pointerId: { value: pointerId }, button: { value: 0 } }); return event; }

async function addTemporaryMemory(title) {
  await click('新增回憶'); const fileInput = container.querySelector('input[type="file"]');
  Object.defineProperty(fileInput, 'files', { configurable: true, value: [new window.File(['image'], `${title}.png`, { type: 'image/png' })] });
  await act(async () => fileInput.dispatchEvent(new window.Event('change', { bubbles: true })));
  await inputValue(container.querySelector('input[type="date"]'), '2026-10-10'); await inputValue(container.querySelector('input[maxlength="80"]'), title); await inputValue(container.querySelector('textarea'), '這張照片只在目前登入頁保留。');
  await act(async () => container.querySelector('.memory-add form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })));
}

const permissions = { senior_id: 3, family_member_id: 8, can_view_schedule: true, can_view_health: true, can_view_life_status: true, can_view_safety_status: true, can_receive_alerts: true, can_view_daily_summary: true, can_use_messages: true, can_view_device: true, can_view_location: true };
function installPageFetch() {
  globalThis.fetch = async (input) => {
    const url = String(input);
    if (url.endsWith('/auth/config')) return Response.json({ demo_mode: false });
    if (/\/auth\/(login|refresh)$/.test(url)) return Response.json({ access_token: 'memory-test' });
    if (url.endsWith('/auth/me')) return Response.json({ account_id: role === 'senior' ? 3 : 8, profile_id: role === 'senior' ? 3 : 8, role, email: `${role}@example.com`, name: role === 'senior' ? '測試長者' : '測試家屬', email_verified: true, is_demo: false });
    if (url.endsWith('/seniors')) return Response.json([{ id: 3, name: '測試長者' }]);
    if (url.includes('/family-members?')) return Response.json([{ id: 8, name: '測試家屬', relationship_label: '家人' }]);
    if (url.includes('/family-links/')) return Response.json(permissions);
    if (/daily-summary|weekly-trend|device-status\/latest/.test(url)) return Response.json(null);
    if (url.endsWith('/settings')) return Response.json({ height_cm: null, weight_kg: null, water_cup_size_ml: 200, camera_enabled: false, microphone_enabled: false, updated_at: '2026-10-01T00:00:00Z' });
    return Response.json([]);
  };
}

test.beforeEach(() => {
  objectCounter = 0; revoked = []; role = 'senior';
  URL.createObjectURL = () => `blob:memory-preview-${++objectCounter}`; URL.revokeObjectURL = value => revoked.push(value);
  window.happyDOM.setURL('http://localhost:5173/'); container = document.createElement('div'); document.body.append(container); root = createRoot(container);
});
test.afterEach(async () => {
  await act(async () => root.unmount()); container.remove(); auth.expireSession(); await window.happyDOM.abort();
  URL.createObjectURL = originalCreateObjectURL; URL.revokeObjectURL = originalRevokeObjectURL;
});

test('defaults to browsing and updates the central card with arrows and keyboard', async () => {
  await renderMemory(); assert.equal(container.querySelector('[aria-pressed="true"]').textContent, '瀏覽回憶');
  assert.equal(container.querySelector('.memory-note'), null); assert.equal(container.querySelectorAll('.memory-card-note').length, 1); assert.match(container.querySelector('.memory-carousel-card.is-current .memory-card-note').textContent, /2026 \/ 03 \/ 03.*測試回憶 3.*第 3 張回憶描述/s);
  await click('下一張回憶'); assert.match(container.querySelector('.memory-card-note').textContent, /測試回憶 4/);
  const stage = container.querySelector('[aria-label="回憶照片輪播"]');
  await act(async () => stage.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true })));
  assert.match(container.querySelector('.memory-card-note').textContent, /測試回憶 3/);
  for (let index = 0; index < 8; index++) await click('下一張回憶');
  assert.match(container.querySelector('.memory-card-note').textContent, /測試回憶 5/); assert.equal(container.querySelector('[aria-label="下一張回憶"]').disabled, true);
});

test('pointer cancel resets drag without changing index and the next swipe still works', async () => {
  await renderMemory(); const stage = container.querySelector('[aria-label="回憶照片輪播"]');
  const currentCard = () => container.querySelector('.memory-carousel-card.is-current');
  const originalNow = Date.now; let now = 1000; Date.now = () => now;
  try {
    await act(async () => { stage.dispatchEvent(pointerEvent('pointerdown', 260)); stage.dispatchEvent(pointerEvent('pointermove', 145)); });
    assert.equal(stage.classList.contains('is-dragging'), true); assert.equal(currentCard().style.getPropertyValue('--memory-drag'), '-115px');
    await act(async () => stage.dispatchEvent(pointerEvent('pointercancel', 145, 99)));
    assert.equal(stage.classList.contains('is-dragging'), true, 'a different pointer must not cancel the active drag');
    await act(async () => stage.dispatchEvent(pointerEvent('pointercancel', 145)));
    assert.equal(stage.classList.contains('is-dragging'), false); assert.equal(currentCard().style.getPropertyValue('--memory-drag'), '0px'); assert.match(container.querySelector('.memory-card-note').textContent, /測試回憶 3/);
    await act(async () => { stage.dispatchEvent(pointerEvent('pointerdown', 260, 2)); now += 200; stage.dispatchEvent(pointerEvent('pointermove', 145, 2)); stage.dispatchEvent(pointerEvent('pointerup', 145, 2)); });
    assert.match(container.querySelector('.memory-card-note').textContent, /測試回憶 4/);
    await act(async () => { stage.dispatchEvent(pointerEvent('pointerdown', 200, 3)); now += 200; stage.dispatchEvent(pointerEvent('pointermove', 191, 3)); stage.dispatchEvent(pointerEvent('pointerup', 191, 3)); });
    assert.match(container.querySelector('.memory-card-note').textContent, /測試回憶 4/);
  } finally { Date.now = originalNow; }
});

test('add preview rejects non-images and adds a temporary image without persistence claims', async () => {
  await renderMemory(); await click('新增回憶'); const fileInput = container.querySelector('input[type="file"]');
  Object.defineProperty(fileInput, 'files', { configurable: true, value: [new window.File(['text'], 'notes.txt', { type: 'text/plain' })] });
  await act(async () => fileInput.dispatchEvent(new window.Event('change', { bubbles: true })));
  assert.match(container.querySelector('[role="alert"]').textContent, /請選擇照片檔案/);
  Object.defineProperty(fileInput, 'files', { configurable: true, value: [new window.File(['image'], 'family.png', { type: 'image/png' })] });
  await act(async () => fileInput.dispatchEvent(new window.Event('change', { bubbles: true })));
  await inputValue(container.querySelector('input[type="date"]'), '2026-10-10'); await inputValue(container.querySelector('input[maxlength="80"]'), '新增的合成回憶'); await inputValue(container.querySelector('textarea'), '這張照片只在目前頁面預覽。');
  await act(async () => container.querySelector('.memory-add form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })));
  assert.match(container.textContent, /已加入介面預覽；重新載入後不會保留/); assert.match(container.querySelector('.memory-card-note').textContent, /新增的合成回憶/); assert.match(container.querySelector('.memory-position').textContent, /6 \/ 6/);
});

test('manager exposes thumbnails and requires confirmation before runtime deletion', async () => {
  await renderMemory(); await click('管理模式'); assert.equal(container.querySelectorAll('.memory-thumbnail-grid article').length, 5);
  await click('刪除回憶：測試回憶 1'); assert.ok(container.querySelector('[role="alertdialog"]')); assert.equal(container.querySelectorAll('.memory-thumbnail-grid article').length, 5);
  await click('確認刪除'); assert.equal(container.querySelectorAll('.memory-thumbnail-grid article').length, 4);
});

test('reduced-motion stylesheet removes 3D rotation while controls remain functional', async () => {
  const css = await readFile(new URL('../app/memory-moments.css', import.meta.url), 'utf8'); assert.match(css, /prefers-reduced-motion:\s*reduce/); assert.match(css, /\.memory-carousel-card[^}]*translateX[^}]*scale/s);
  await renderMemory(); await click('上一張回憶'); assert.match(container.querySelector('.memory-card-note').textContent, /測試回憶 2/);
});

test('senior and family navigation each open the shared memory experience', async () => {
  installPageFetch(); await auth.loginAccount('senior@example.com', 'password'); await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能'); await click('回憶時光'); assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'), '回憶時光'); assert.equal(container.querySelector('.memory-moments h1').textContent, '回憶時光');
  await act(async () => root.unmount()); root = createRoot(container); auth.expireSession();
  role = 'family'; installPageFetch(); await auth.loginAccount('family@example.com', 'password'); await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('回憶時光'); assert.equal(container.querySelector('.family-sidebar nav .active').getAttribute('aria-label'), '回憶時光'); assert.equal(container.querySelector('.memory-moments h1').textContent, '回憶時光');
});


test('senior temporary memory survives section changes and deletion revokes its URL', async () => {
  installPageFetch(); await auth.loginAccount('senior@example.com', 'password'); await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能'); await click('回憶時光'); await addTemporaryMemory('長者登入期間回憶');
  assert.deepEqual(revoked, []); await click('今日總覽'); await click('回憶時光');
  assert.match(container.querySelector('.memory-card-note').textContent, /長者登入期間回憶/); assert.deepEqual(revoked, []);
  await click('管理模式'); await click('刪除回憶：長者登入期間回憶'); await click('確認刪除');
  assert.deepEqual(revoked, ['blob:memory-preview-1']); assert.equal(container.textContent.includes('長者登入期間回憶'), false);
});

test('family temporary memory survives leaving and returning to memories', async () => {
  role = 'family'; installPageFetch(); await auth.loginAccount('family@example.com', 'password'); await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('回憶時光'); await addTemporaryMemory('家屬登入期間回憶');
  assert.deepEqual(revoked, []); await click('照護總覽'); await click('回憶時光');
  assert.match(container.querySelector('.memory-card-note').textContent, /家屬登入期間回憶/); assert.deepEqual(revoked, []);
});

test('unmount revokes owned object URLs and a new HomePage starts from demo memories', async () => {
  installPageFetch(); await auth.loginAccount('senior@example.com', 'password'); await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能'); await click('回憶時光'); await addTemporaryMemory('只屬於舊登入頁的回憶');
  assert.deepEqual(revoked, []);
  await act(async () => root.unmount()); assert.deepEqual(revoked, ['blob:memory-preview-1']);
  root = createRoot(container); await act(async () => root.render(createElement(AuthenticatedPage))); await click('更多功能'); await click('回憶時光');
  assert.equal(container.textContent.includes('只屬於舊登入頁的回憶'), false); assert.match(container.querySelector('.memory-position').textContent, /3 \/ 5/);
});
