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
const { MemoryCarousel, getMemoryImageLayout } = await import(await clientModuleUrl('../app/memory-carousel.tsx'));
const { useMemoryMomentsSession } = await import(await clientModuleUrl('../app/memory-session.ts'));
const { vocareApi } = await import(await clientModuleUrl('../app/vocare-api.ts'));
const { default: AuthenticatedPage } = await import(await clientModuleUrl('../app/page.tsx'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));

const originalCreateObjectURL = URL.createObjectURL;
const originalRevokeObjectURL = URL.revokeObjectURL;
let companionConfigured = true;
let root, container, requests, serverMemories, pendingMemories, imageBlobs, nextId, objectCounter, revoked, failures, session, role;

function apiMemory(overrides = {}) {
  const id = overrides.id ?? 1;
  return {
    id, senior_id: overrides.senior_id ?? 3, title: overrides.title ?? `後端回憶 ${id}`,
    description: overrides.description ?? `第 ${id} 張持久化回憶`, memory_date: overrides.memory_date ?? `2026-0${id}-0${id}`,
    created_by_account_id: overrides.created_by_account_id ?? 3, created_by_role: overrides.created_by_role ?? 'senior',
    created_by_name: overrides.created_by_name ?? '測試長者', image_status: overrides.image_status ?? 'ready',
    image_mime_type: 'image/png', image_size_bytes: 12, image_width: 1600, image_height: 1200,
    created_at: overrides.created_at ?? `2026-0${id}-01T00:00:00Z`, updated_at: overrides.updated_at ?? `2026-0${id}-01T00:00:00Z`,
    image_url: `/api/v1/memory-moments/${id}/image`, ...overrides,
  };
}

function errorResponse(status, detail) { return Response.json({ detail }, { status }); }
function installFetch() {
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input); const method = options.method ?? 'GET';
    requests.push({ url, method, options });
    if (url.endsWith('/auth/config')) return Response.json({ demo_mode: false });
    if (/\/auth\/(login|refresh)$/.test(url)) return Response.json({ access_token: `${role}-memory-token` });
    if (url.endsWith('/auth/me')) return Response.json({ account_id: role === 'senior' ? 3 : 8, profile_id: role === 'senior' ? 3 : 8, role, email: `${role}@example.com`, name: role === 'senior' ? '測試長者' : '測試家屬', email_verified: true, is_demo: false });
    if (url.endsWith('/seniors')) return Response.json([{ id: 3, name: '測試長者' }]);
    if (url.includes('/family-members?')) return Response.json([{ id: 8, name: '測試家屬', relationship_label: '家人' }]);
    if (url.includes('/family-links/')) return Response.json({ senior_id: 3, family_member_id: 8, can_view_schedule: true, can_view_health: true, can_view_life_status: true, can_view_safety_status: true, can_receive_alerts: true, can_view_daily_summary: true, can_use_messages: true, can_view_device: true, can_view_location: true });
    if (/daily-summary|weekly-trend|device-status\/latest/.test(url)) return Response.json(null);
    if (url.endsWith('/settings')) return Response.json({ height_cm: null, weight_kg: null, water_cup_size_ml: 200, camera_enabled: false, microphone_enabled: false, updated_at: '2026-10-01T00:00:00Z' });

    if (url.endsWith('/assistant/companion')) return Response.json(companionConfigured ? { configured: true, default: 'hana', avatars: [{ key: 'hana', label: '女生・橘色毛衣' }, { key: 'mei', label: '女生・條紋襯衫' }] } : { configured: false, default: 'hana', avatars: [] });
    if (url.includes('/assistant/companion/poster/')) return new Response(new Blob(['poster'], { type: 'image/jpeg' }), { headers: { 'Content-Type': 'image/jpeg' } });
    if (url.endsWith('/assistant/companion/session')) return Response.json({ detail: 'offline in tests' }, { status: 503 });
    if (/\/seniors\/\d+\/memory-moments\?limit=/.test(url) && method === 'GET') {
      if (failures.list) return errorResponse(failures.list, 'list failed');
      return Response.json(serverMemories);
    }
    if (/\/seniors\/\d+\/memory-moments$/.test(url) && method === 'POST') {
      if (failures.create401Once > 0) { failures.create401Once -= 1; return errorResponse(401, 'expired'); }
      if (failures.create) return errorResponse(failures.create, 'storage unavailable');
      const payload = JSON.parse(options.body); const created = apiMemory({ id: nextId++, ...payload, image_status: 'pending', image_mime_type: null, image_size_bytes: null, image_width: null, image_height: null, created_by_account_id: session.accountId, created_by_role: session.role, created_by_name: session.name, created_at: '2026-10-14T00:00:00Z', updated_at: '2026-10-14T00:00:00Z' });
      pendingMemories.set(created.id, created); return Response.json(created, { status: 201 });
    }
    const imageMatch = url.match(/\/memory-moments\/(\d+)\/image$/);
    if (imageMatch && method === 'PUT') {
      const id = Number(imageMatch[1]);
      if (failures.upload) return errorResponse(failures.upload, 'upload failed');
      const created = pendingMemories.get(id); const ready = { ...created, image_status: 'ready', image_mime_type: options.headers['Content-Type'], image_size_bytes: options.body.size, image_width: 1600, image_height: 1200 };
      pendingMemories.delete(id); serverMemories = [ready, ...serverMemories]; imageBlobs.set(id, options.body); return Response.json(ready);
    }
    if (imageMatch && method === 'GET') {
      const id = Number(imageMatch[1]);
      const remainingFailures = failures.imageAttempts.get(id) ?? 0;
      if (remainingFailures > 0) { failures.imageAttempts.set(id, remainingFailures - 1); return errorResponse(503, 'image unavailable'); }
      if (failures.images.has(id)) return errorResponse(503, 'image unavailable');
      return new Response(imageBlobs.get(id) ?? new Blob([`image-${id}`], { type: 'image/png' }), { headers: { 'Content-Type': 'image/png' } });
    }
    const visionMatch = url.match(/\/memory-moments\/(\d+)\/visual-description$/);
    if (visionMatch && method === 'POST') {
      if (failures.describe) return errorResponse(failures.describe, failures.describeMessage ?? 'describe failed');
      return Response.json({ description: '白色建築前有寬廣的廣場和階梯。' });
    }
    const itemMatch = url.match(/\/memory-moments\/(\d+)$/);
    if (itemMatch && method === 'PATCH') {
      if (failures.patch) return errorResponse(failures.patch, 'update failed');
      const id = Number(itemMatch[1]); const payload = JSON.parse(options.body); const index = serverMemories.findIndex(item => item.id === id);
      serverMemories[index] = { ...serverMemories[index], ...payload, updated_at: '2026-10-14T01:00:00Z' }; return Response.json(serverMemories[index]);
    }
    if (itemMatch && method === 'DELETE') {
      if (failures.delete) return errorResponse(failures.delete, 'delete failed');
      const id = Number(itemMatch[1]); pendingMemories.delete(id); serverMemories = serverMemories.filter(item => item.id !== id); imageBlobs.delete(id); return new Response(null, { status: 204 });
    }
    return Response.json([]);
  };
}

function MemoryHarness({ activeSession = session, seniorId = 3, onChat } = {}) {
  const memorySession = useMemoryMomentsSession(activeSession, seniorId);
  return createElement(MemoryMoments, { seniorId, viewerName: activeSession.name, viewerRole: activeSession.role, viewerAccountId: activeSession.accountId, memorySession, onChat });
}
async function flush() { await act(async () => { await new Promise(resolve => setImmediate(resolve)); }); }
async function renderMemory(props) { await act(async () => root.render(createElement(MemoryHarness, props))); await flush(); }
async function click(label) { const button = [...container.querySelectorAll('button')].find(item => item.getAttribute('aria-label') === label || item.textContent.includes(label)); assert.ok(button, label); await act(async () => button.click()); await flush(); return button; }
async function inputValue(element, value) { await act(async () => { const prototype = element.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype; Object.getOwnPropertyDescriptor(prototype, 'value').set.call(element, value); element.dispatchEvent(new window.Event('input', { bubbles: true })); }); }
function pointerEvent(type, clientX, pointerId = 1) { const event = new window.Event(type, { bubbles: true, cancelable: true }); Object.defineProperties(event, { clientX: { value: clientX }, pointerId: { value: pointerId }, button: { value: 0 } }); return event; }
function installFakeTimeouts() {
  const originalSetTimeout = globalThis.setTimeout;
  const originalClearTimeout = globalThis.clearTimeout;
  let clock = 0;
  let nextId = 1;
  const timers = new Map();
  globalThis.setTimeout = (callback, delay = 0, ...args) => {
    const id = nextId++;
    timers.set(id, { callback, args, dueAt: clock + Number(delay) });
    return id;
  };
  globalThis.clearTimeout = id => { timers.delete(Number(id)); };
  return {
    advance(milliseconds) {
      clock += milliseconds;
      for (;;) {
        const due = [...timers.entries()].filter(([, timer]) => timer.dueAt <= clock).sort((left, right) => left[1].dueAt - right[1].dueAt)[0];
        if (!due) break;
        timers.delete(due[0]);
        due[1].callback(...due[1].args);
      }
    },
    pending() { return timers.size; },
    restore() { globalThis.setTimeout = originalSetTimeout; globalThis.clearTimeout = originalClearTimeout; },
  };
}
async function chooseAndSubmit({ title = '新增的持久回憶', description = '已寫入後端。', type = 'image/png' } = {}) {
  await click('新增回憶'); const fileInput = container.querySelector('input[type="file"]'); const file = new window.File(['image-body'], 'family.png', { type });
  Object.defineProperty(fileInput, 'files', { configurable: true, value: [file] });
  await act(async () => fileInput.dispatchEvent(new window.Event('change', { bubbles: true })));
  await inputValue(container.querySelector('input[type="date"]'), '2026-10-10'); await inputValue(container.querySelector('input[maxlength="120"]'), title); await inputValue(container.querySelector('textarea'), description);
  await act(async () => container.querySelector('.memory-add form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })));
  await flush(); return file;
}

const staticMemories = Array.from({ length: 5 }, (_, index) => ({ id: index + 1, imageUrl: `/memories/test-${index + 1}.svg`, imageStatus: 'loaded', imageWidth: 1600, imageHeight: 1200, altText: `第 ${index + 1} 張測試回憶`, title: `測試回憶 ${index + 1}`, description: `第 ${index + 1} 張回憶描述`, memoryDate: `2026-0${index + 1}-0${index + 1}`, createdBy: '合成測試者', createdByRole: index % 2 ? 'family' : 'senior', createdByAccountId: index % 2 ? 8 : 3, createdAt: `2026-0${index + 1}-01T00:00:00Z`, updatedAt: `2026-0${index + 1}-01T00:00:00Z` }));

test.beforeEach(async () => {
  requests = []; serverMemories = [apiMemory({ id: 2, memory_date: '2026-09-02', created_by_account_id: 8, created_by_role: 'family', created_by_name: '測試家屬' }), apiMemory({ id: 1, memory_date: '2026-08-01' })]; pendingMemories = new Map(); imageBlobs = new Map([[1, new Blob(['one'], { type: 'image/png' })], [2, new Blob(['two'], { type: 'image/png' })]]); nextId = 10; objectCounter = 0; revoked = []; failures = { list: 0, create: 0, create401Once: 0, upload: 0, patch: 0, delete: 0, images: new Set(), imageAttempts: new Map() }; role = 'senior';
  URL.createObjectURL = () => `blob:memory-${++objectCounter}`; URL.revokeObjectURL = value => revoked.push(value);
  window.happyDOM.setURL('http://localhost:5173/'); container = document.createElement('div'); document.body.append(container); root = createRoot(container); auth.expireSession(); installFetch(); session = await auth.loginAccount('senior@example.com', 'password');
});
test.afterEach(async () => { await act(async () => root.unmount()); container.remove(); auth.expireSession(); await window.happyDOM.abort(); URL.createObjectURL = originalCreateObjectURL; URL.revokeObjectURL = originalRevokeObjectURL; });

test('the senior can open a VoCare chat about the photo shown in the carousel', async () => {
  const chats = [];
  await renderMemory({ onChat: memory => chats.push(memory) });
  await click('和 VoCare 聊這張照片');
  assert.equal(chats.length, 1); assert.equal(chats[0].id, 2); assert.equal(chats[0].title, '後端回憶 2');
  await click('下一張回憶'); await click('和 VoCare 聊這張照片');
  assert.equal(chats[1].id, 1);
});

test('the chat entry is not offered without a handler or to a family viewer', async () => {
  await renderMemory();
  assert.equal([...container.querySelectorAll('button')].some(item => item.textContent.includes('和 VoCare 聊這張照片')), false);
  await act(async () => root.render(null));
  await renderMemory({ activeSession: { ...session, role: 'family', accountId: 8 }, onChat: () => assert.fail('family chat') });
  assert.equal([...container.querySelectorAll('button')].some(item => item.textContent.includes('和 VoCare 聊這張照片')), false);
});

test('carousel retains arrows, keyboard, pointer cancel, and swipe behavior', async () => {
  let index = 2; const render = async () => act(async () => root.render(createElement(MemoryCarousel, { memories: staticMemories, currentIndex: index, onIndexChange: value => { index = value; void render(); } })));
  await render();
  const metadata = container.querySelector('.memory-card-meta');
  const caption = container.querySelector('.memory-card-caption');
  assert.match(metadata.textContent, /2026 \/ 03 \/ 03/);
  assert.match(caption.textContent, /測試回憶 3/);
  assert.match(caption.textContent, /第 3 張回憶描述/);
  assert.equal(container.querySelectorAll('.memory-card-meta').length, 1);
  assert.equal(container.querySelectorAll('.memory-card-caption').length, 1);
  assert.equal(container.querySelector('.memory-card-info'), null);
  assert.equal(container.querySelector('.memory-photo-overlay'), null);
  assert.ok([...container.querySelectorAll('.memory-carousel-card:not(.is-current)')].every(card => !card.querySelector('.memory-card-meta') && !card.querySelector('.memory-card-caption')));
  assert.equal(container.querySelectorAll('.memory-position').length, 1);
  assert.match(container.querySelector('.memory-carousel-card.is-current .memory-position').textContent, /3 \/ 5/);
  assert.ok([...container.querySelectorAll('.memory-carousel-card:not(.is-current)')].every(card => !card.querySelector('.memory-position')));
  await click('下一張回憶'); assert.equal(index, 3);
  assert.match(container.querySelector('.memory-carousel-card.is-current .memory-position').textContent, /4 \/ 5/);
  assert.equal(container.querySelectorAll('.memory-position').length, 1);
  const stage = container.querySelector('[aria-label="回憶照片輪播"]'); await act(async () => stage.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }))); assert.equal(index, 2);
  const originalNow = Date.now; let now = 1000; Date.now = () => now;
  try { await act(async () => { stage.dispatchEvent(pointerEvent('pointerdown', 260)); stage.dispatchEvent(pointerEvent('pointermove', 145)); stage.dispatchEvent(pointerEvent('pointercancel', 145)); }); assert.equal(index, 2); assert.equal(stage.classList.contains('is-dragging'), false); await act(async () => { stage.dispatchEvent(pointerEvent('pointerdown', 260, 2)); now += 200; stage.dispatchEvent(pointerEvent('pointerup', 145, 2)); }); assert.equal(index, 3); } finally { Date.now = originalNow; }
});

test('carousel preserves metadata aspect ratios for images and placeholders without crop styling', async () => {
  const ratioMemories = [
    { ...staticMemories[0], id: 101, imageWidth: 1600, imageHeight: 900 },
    { ...staticMemories[1], id: 102, imageUrl: null, imageStatus: 'idle', imageWidth: 900, imageHeight: 1600 },
    { ...staticMemories[2], id: 103, imageUrl: null, imageStatus: 'idle', imageWidth: 1080, imageHeight: 5000 },
    { ...staticMemories[3], id: 104, imageUrl: null, imageStatus: 'idle', imageWidth: null, imageHeight: null },
  ];
  const renderRatioCarousel = index => act(async () => root.render(createElement(MemoryCarousel, { memories: ratioMemories, currentIndex: index, onIndexChange() {} })));
  await renderRatioCarousel(0);
  const cards = [...container.querySelectorAll('.memory-carousel-card')];
  const frames = cards.map(card => card.querySelector('.memory-photo-frame'));
  const stage = container.querySelector('.memory-carousel-stage');
  assert.equal(stage.classList.contains('has-tall-memory'), false, 'a current landscape memory uses the normal stage');

  assert.ok(cards[0].classList.contains('memory-image-landscape'));
  assert.equal(frames[0].style.aspectRatio, '1600 / 900');
  assert.ok(cards[1].classList.contains('memory-image-portrait'));
  assert.equal(frames[1].style.aspectRatio, '900 / 1600');
  assert.ok(frames[1].querySelector('.memory-image-placeholder'), 'portrait placeholder uses the metadata-sized frame');
  assert.ok(cards[2].classList.contains('memory-image-tall'));
  assert.equal(frames[2].style.aspectRatio, '1080 / 5000');
  assert.equal(frames[3].style.aspectRatio, '4 / 3');
  assert.ok(cards.slice(1).every(card => card.getAttribute('aria-hidden') === 'true'), 'side cards retain their own ratio while remaining presentation-only');

  await renderRatioCarousel(1);
  assert.equal(stage.classList.contains('has-tall-memory'), true, 'a current portrait memory uses the tall stage');
  await renderRatioCarousel(0);
  assert.equal(stage.classList.contains('has-tall-memory'), false, 'returning to landscape restores the normal stage');

  const landscape = getMemoryImageLayout(1600, 900);
  const portrait = getMemoryImageLayout(900, 1600);
  const tall = getMemoryImageLayout(1080, 5000);
  assert.equal(landscape.photoWidth, 840);
  assert.ok(portrait.photoWidth < portrait.cardWidth + 1 && portrait.photoWidth / (900 / 1600) <= 690);
  assert.ok(tall.photoWidth / (1080 / 5000) <= 690);
  assert.equal(getMemoryImageLayout(null, null).aspectRatio, '4 / 3');

  const css = await readFile(new URL('../app/memory-moments.css', import.meta.url), 'utf8');
  assert.match(css, /\.memory-carousel-card img[^}]*object-fit:\s*contain/s);
  assert.match(css, /\.memory-thumbnail-image > img[^}]*object-fit:\s*cover/s);
});

test('memory stylesheet uses the scoped mist, blue and sage palette for every image state', async () => {
  const css = await readFile(new URL('../app/memory-moments.css', import.meta.url), 'utf8');
  assert.match(css, /--memory-paper:\s*#fffdf8/i);
  assert.match(css, /--memory-mist:\s*#f0f4f5/i);
  assert.match(css, /--memory-blue:\s*#427a99/i);
  assert.match(css, /--memory-sage:\s*#e5efe9/i);
  assert.match(css, /\.memory-photo-frame[^}]*background:\s*var\(--memory-mist\)/s);
  assert.match(css, /\.memory-image-placeholder[^}]*background:\s*var\(--memory-mist\)/s);
  assert.match(css, /\.memory-thumbnail-image[^}]*background:\s*var\(--memory-mist\)/s);
  assert.match(css, /\.memory-carousel-card img[^}]*object-fit:\s*contain[^}]*filter:\s*none/s);
  assert.match(css, /\.memory-thumbnail-image > img[^}]*object-fit:\s*cover[^}]*filter:\s*none/s);
  assert.doesNotMatch(css, /(?:--memory-(?:lilac|rose)|var\(--violet|#eee8f5|#f6e6e8|rgba\(92,\s*84,\s*133)/i);
});

test('initial GET loads backend records through authenticated image fetches and unmount revokes URLs', async () => {
  await renderMemory(); assert.equal(container.querySelectorAll('.memory-carousel-card').length, 2); assert.match(container.querySelector('.memory-card-caption').textContent, /後端回憶 2/);
  const imageGets = requests.filter(item => /memory-moments\/\d+\/image$/.test(item.url) && item.method === 'GET'); assert.equal(imageGets.length, 2); assert.ok(imageGets.every(item => item.options.headers.Authorization === 'Bearer senior-memory-token'));
  await act(async () => root.unmount()); assert.deepEqual(new Set(revoked), new Set(['blob:memory-1', 'blob:memory-2'])); root = createRoot(container);
});

test('HomePage does not initialize the album until its route mounts and cleans up when leaving', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage))); await flush();
  assert.equal(requests.filter(item => item.url.includes('/memory-moments')).length, 0);
  await click('更多功能');
  assert.equal(requests.filter(item => item.url.includes('/memory-moments')).length, 0);
  await click('回憶時光');
  assert.equal(requests.filter(item => item.url.includes('/memory-moments?')).length, 1);
  assert.match(container.querySelector('.memory-card-caption').textContent, /後端回憶 2/);
  const loadedUrls = [...container.querySelectorAll('.memory-carousel-card img')].map(image => image.getAttribute('src'));
  await click('今日總覽');
  assert.ok(loadedUrls.every(url => revoked.includes(url)), 'leaving the route revokes its object URLs');
  await click('回憶時光');
  assert.equal(requests.filter(item => item.url.includes('/memory-moments?')).length, 2);
  assert.match(container.querySelector('.memory-card-caption').textContent, /後端回憶 2/);
});


test('a photo chat opened from the album ends with its dialog; the next general chat has no photo', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage))); await flush();
  await click('更多功能'); await click('回憶時光');
  await click('和 VoCare 聊這張照片');
  assert.ok(document.querySelector('.agent-photo-context'), 'photo dialog');
  assert.match(document.querySelector('.agent-photo-context').textContent, /後端回憶 2/);
  await act(async () => document.querySelector('[aria-label="關閉"]').click()); await flush();
  assert.equal(document.querySelector('.agent-photo-context'), null);
  await click('返回陪伴畫面'); await click('隨時跟我說話');
  assert.ok(document.querySelector('[aria-label="語音陪伴"]'), 'general dialog');
  assert.equal(document.querySelector('.agent-photo-context'), null);
});

test('the home screen switches between the drawn face and the VoCare 陪伴員 after one explanation', async () => {
  window.localStorage.clear(); companionConfigured = true;
  await act(async () => root.render(createElement(AuthenticatedPage))); await flush();
  const drawn = () => container.querySelector('.face-preview-art')?.getAttribute('src') === '/vocare-first-screen-mouth.webp';
  const scene = () => container.querySelector('.avatar-scene');
  assert.ok(drawn()); assert.ok(container.querySelector('.blink-eyes')); assert.equal(scene(), null);
  await click('真人陪伴');
  assert.match(document.body.textContent, /要開啟真人陪伴嗎/);
  assert.match(document.body.textContent, /朗讀聲音會傳到 Anam/);
  assert.ok(drawn(), 'nothing changes before the person agrees');
  await act(async () => [...document.querySelectorAll('button')].find(item => item.textContent === '開啟真人陪伴').click()); await flush();
  assert.ok(scene()); assert.equal(container.querySelector('.face-preview-art'), null); assert.equal(container.querySelector('.blink-eyes'), null);
  assert.match(container.querySelector('.avatar-scene-person img').getAttribute('alt'), /VoCare AI 形象：女生・橘色毛衣/);
  assert.equal(container.querySelector('.avatar-greeting').textContent, '開始對話');
  assert.match(container.querySelector('#avatar-hello-title').textContent, /，.+！/);
  const assist = () => container.querySelector('.avatar-assist-toggle');
  assert.equal(assist().getAttribute('aria-expanded'), 'false');
  assert.ok(container.querySelector('#avatar-assist-list').hidden, '生活助手 starts folded');
  await click('生活助手');
  assert.equal(assist().getAttribute('aria-expanded'), 'true');
  assert.equal(container.querySelector('#avatar-assist-list').hidden, false);
  assert.deepEqual([...container.querySelectorAll('.avatar-shortcut strong')].map(item => item.textContent), ['提醒事項', '健康關懷', '回憶時光', '家人聯繫']);
  // The bell opens 通知中心 with real family messages; 全部標為已讀 marks them read on the server.
  const baseFetch = globalThis.fetch;
  const familyNote = { id: 41, senior_id: 3, family_member_id: 8, sender_role: 'family', content: '今天過得好嗎？晚點打電話給您。', read_at: null, created_at: new Date().toISOString() };
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input);
    if (/\/messages\?senior_id=3&family_member_id=8$/.test(url)) return Response.json([familyNote]);
    if (/\/messages\/41\/read$/.test(url)) { requests.push({ url, method: options.method, options }); return Response.json({ ...familyNote, read_at: new Date().toISOString() }); }
    return baseFetch(input, options);
  };
  await click('通知：沒有新的家人留言'); await flush(); await flush();
  const notices = () => container.querySelector('.notice-center');
  assert.equal(container.querySelector('#notice-center-title').textContent, '通知中心');
  assert.match(notices().textContent, /測試家屬/);
  assert.match(notices().textContent, /今天過得好嗎？晚點打電話給您。/);
  const unreadCount = () => notices().querySelector('[data-tab="unread"]').getAttribute('aria-label').match(/(\d+) 則/)[1];
  assert.equal(unreadCount(), '1');
  assert.ok(notices().querySelector('.notice-item-dot'), 'the unread message has a dot');
  await click('全部標為已讀'); await flush();
  assert.ok(requests.some(item => /\/messages\/41\/read$/.test(item.url) && item.method === 'PATCH'));
  assert.equal(unreadCount(), '0');
  assert.equal(notices().querySelector('.notice-item-dot'), null);
  await click('關閉通知中心');
  assert.equal(notices(), null);
  globalThis.fetch = baseFetch;
  assert.equal(container.querySelector('.face-help-button').getAttribute('aria-label'), '我需要幫助', 'the round help button is just the siren, named for screen readers');
  assert.equal(container.querySelector('.face-help-button').textContent, '');
  assert.ok(requests.some(item => item.url.endsWith('/assistant/companion/poster/hana')));
  assert.equal(JSON.parse(window.localStorage.getItem('vocare.face.v1')).mode, 'avatar');
  await act(async () => container.querySelector('.face-avatar-picker > summary').click()); await flush();
  await click('女生・條紋襯衫');
  assert.ok(requests.some(item => item.url.endsWith('/assistant/companion/poster/mei')));
  assert.equal(JSON.parse(window.localStorage.getItem('vocare.face.v1')).avatar, 'mei');
  await act(async () => container.querySelector('.avatar-greeting').click()); await flush();
  assert.ok(document.querySelector('.home-companion-dialog'), 'the greeting starts a chat with the face');
  assert.ok(container.querySelector('.companion-screen.is-talking'), 'cards and dock step aside while talking');
  await click('結束對話');
  assert.equal(document.querySelector('.home-companion-dialog'), null);
  await act(async () => container.querySelector('.avatar-greeting').click()); await flush();
  const callHelp = container.querySelector('.home-companion-dialog .avatar-help-button');
  assert.ok(callHelp, 'the help button is available inside the active dialog');
  assert.equal(container.querySelectorAll('.avatar-help-button').length, 1);
  await act(async () => callHelp.click()); await flush();
  const helpDialog = document.querySelector('[aria-label="求助確認"]');
  assert.ok(helpDialog, 'the call help button opens the same help menu as the home screen');
  assert.equal(document.querySelector('.home-companion-dialog'), null);
  await act(async () => helpDialog.querySelector('[aria-label="關閉"]').click()); await flush();
  await click('打電話');
  assert.ok(document.body.textContent.includes('打給誰') || document.querySelector('.overlay'), 'the round phone button opens calling');
  await act(async () => document.querySelector('[aria-label="關閉"]')?.click()); await flush();
  await click('卡通陪伴');
  assert.ok(drawn()); assert.equal(scene(), null);
  await click('真人陪伴');
  assert.ok(scene(), 'asked only once');
  await click('更多功能');
  assert.ok(container.querySelector('.senior-dashboard'), 'the more button in the dock opens the dashboard');
  await click('返回陪伴畫面'); await click('回憶時光');
  assert.ok(container.querySelector('.memory-carousel, .memory-moments-page, .senior-dashboard'), 'a shortcut card opens its page');
  window.localStorage.clear();
});

test('without the face service the drawn face stays and says why', async () => {
  window.localStorage.clear(); companionConfigured = false;
  await act(async () => root.render(createElement(AuthenticatedPage))); await flush();
  await click('真人陪伴');
  assert.equal(container.querySelector('.face-preview-art').getAttribute('src'), '/vocare-first-screen-mouth.webp');
  assert.equal(container.querySelector('.avatar-scene'), null);
  assert.doesNotMatch(document.body.textContent, /要開啟真人陪伴嗎/);
  assert.match(document.body.textContent, /沒有設定真人陪伴服務/);
  companionConfigured = true;
});

test('metadata renders immediately and browse fetches only the current image window', async () => {
  serverMemories = Array.from({ length: 10 }, (_, index) => apiMemory({
    id: index + 1,
    title: `十張相簿 ${index + 1}`,
    memory_date: `2026-10-${String(10 - index).padStart(2, '0')}`,
  }));
  await renderMemory();
  assert.equal(container.querySelectorAll('.memory-carousel-card').length, 10);
  assert.match(container.textContent, /1 \/ 10/);
  assert.equal(requests.filter(item => /memory-moments\/\d+\/image$/.test(item.url)).length, 2, 'index zero loads only itself and its next neighbor');

  await click('下一張回憶');
  assert.equal(requests.filter(item => /memory-moments\/\d+\/image$/.test(item.url)).length, 3, 'moving loads only the newly adjacent image');
  await click('上一張回憶');
  await click('下一張回憶');
  assert.equal(requests.filter(item => /memory-moments\/\d+\/image$/.test(item.url)).length, 3, 'loaded images are reused');
});

test('an in-flight image request is shared across repeated window requests', async () => {
  serverMemories = [apiMemory({ id: 1 }), apiMemory({ id: 2 }), apiMemory({ id: 3 })];
  let releaseImage;
  const waitingImage = new Promise(resolve => { releaseImage = resolve; });
  const baseFetch = globalThis.fetch;
  globalThis.fetch = (input, options = {}) => String(input).endsWith('/memory-moments/2/image')
    ? (requests.push({ url: String(input), method: options.method ?? 'GET', options }), waitingImage)
    : baseFetch(input, options);
  await renderMemory();
  await click('下一張回憶');
  await click('上一張回憶');
  assert.equal(requests.filter(item => item.url.endsWith('/memory-moments/2/image')).length, 1);
  releaseImage(new Response(new Blob(['two'], { type: 'image/png' })));
  await flush();
});

test('manage thumbnails load on intersection instead of bursting on mount', async () => {
  serverMemories = Array.from({ length: 10 }, (_, index) => apiMemory({ id: index + 1, title: `管理縮圖 ${index + 1}` }));
  const observers = [];
  const originalObserver = globalThis.IntersectionObserver;
  class TestIntersectionObserver {
    constructor(callback) { this.callback = callback; observers.push(this); }
    observe(element) { this.element = element; }
    disconnect() {}
  }
  globalThis.IntersectionObserver = TestIntersectionObserver;
  window.IntersectionObserver = TestIntersectionObserver;
  try {
    await renderMemory();
    const initialGets = requests.filter(item => /memory-moments\/\d+\/image$/.test(item.url)).length;
    assert.equal(initialGets, 2);
    await click('管理模式');
    assert.equal(container.querySelectorAll('.memory-thumbnail-grid article').length, 10);
    assert.equal(requests.filter(item => /memory-moments\/\d+\/image$/.test(item.url)).length, initialGets, 'mounting the grid does not fetch every thumbnail');
    const observer = observers.find(item => item.element?.closest('article')?.textContent.includes('管理縮圖 6'));
    assert.ok(observer);
    await act(async () => observer.callback([{ isIntersecting: true, target: observer.element }]));
    await flush();
    assert.equal(requests.filter(item => /memory-moments\/\d+\/image$/.test(item.url)).length, initialGets + 1);
  } finally {
    globalThis.IntersectionObserver = originalObserver;
    window.IntersectionObserver = originalObserver;
  }
});


test('a failed visible manage thumbnail waits for manual retry instead of observing again', async () => {
  serverMemories = [apiMemory({ id: 1 }), apiMemory({ id: 2 }), apiMemory({ id: 3, title: '觀察失敗縮圖' })];
  failures.images.add(3);
  const originalObserver = globalThis.IntersectionObserver;
  let automaticCallbacks = 0;
  let observerCount = 0;
  class TestIntersectionObserver {
    constructor(callback) { this.callback = callback; observerCount += 1; }
    observe(element) {
      this.element = element;
      if (automaticCallbacks < 2) {
        automaticCallbacks += 1;
        queueMicrotask(() => this.callback([{ isIntersecting: true, target: element }]));
      }
    }
    disconnect() {}
  }
  globalThis.IntersectionObserver = TestIntersectionObserver;
  window.IntersectionObserver = TestIntersectionObserver;
  try {
    await renderMemory();
    await click('管理模式');
    await flush();
    await flush();
    assert.equal(requests.filter(item => item.url.endsWith('/memory-moments/3/image')).length, 1);
    assert.equal(observerCount, 1, 'error state must not create another automatic observer');
    const failedCard = [...container.querySelectorAll('.memory-thumbnail-grid article')].find(item => item.textContent.includes('觀察失敗縮圖'));
    assert.ok(failedCard);
    const retry = [...failedCard.querySelectorAll('button')].find(item => item.textContent.includes('重新載入照片'));
    assert.ok(retry);
    await act(async () => retry.click());
    await flush();
    await flush();
    assert.equal(requests.filter(item => item.url.endsWith('/memory-moments/3/image')).length, 2, 'only the explicit retry starts the second request');
    assert.equal(observerCount, 1);
  } finally {
    globalThis.IntersectionObserver = originalObserver;
    window.IntersectionObserver = originalObserver;
  }
});


test('image scheduler limits simultaneous private blob requests to three', async () => {
  serverMemories = Array.from({ length: 10 }, (_, index) => apiMemory({ id: index + 1, title: `併發測試 ${index + 1}` }));
  const observers = [];
  const originalObserver = globalThis.IntersectionObserver;
  const baseFetch = globalThis.fetch;
  const releases = [];
  let active = 0;
  let maximumActive = 0;
  class TestIntersectionObserver {
    constructor(callback) { this.callback = callback; observers.push(this); }
    observe(element) { this.element = element; }
    disconnect() {}
  }
  globalThis.IntersectionObserver = TestIntersectionObserver;
  window.IntersectionObserver = TestIntersectionObserver;
  globalThis.fetch = (input, options = {}) => {
    const url = String(input);
    if (!/memory-moments\/\d+\/image$/.test(url)) return baseFetch(input, options);
    requests.push({ url, method: options.method ?? 'GET', options });
    active += 1;
    maximumActive = Math.max(maximumActive, active);
    return new Promise(resolve => releases.push(() => {
      active -= 1;
      resolve(new Response(new Blob(['image'], { type: 'image/png' })));
    }));
  };
  try {
    await renderMemory();
    await click('管理模式');
    await act(async () => observers.forEach(observer => observer.callback([{ isIntersecting: true, target: observer.element }])));
    await flush();
    assert.equal(maximumActive, 3);
    assert.equal(requests.filter(item => /memory-moments\/\d+\/image$/.test(item.url)).length, 3);
  } finally {
    releases.splice(0).forEach(release => release());
    await flush();
    globalThis.IntersectionObserver = originalObserver;
    window.IntersectionObserver = originalObserver;
  }
});

test('create performs metadata POST, raw image PUT, authenticated GET, and displays persisted result', async () => {
  await renderMemory(); const file = await chooseAndSubmit(); assert.match(container.textContent, /回憶已儲存/); assert.match(container.querySelector('.memory-card-caption').textContent, /新增的持久回憶/);
  const post = requests.find(item => item.method === 'POST' && item.url.endsWith('/memory-moments')); const put = requests.find(item => item.method === 'PUT'); assert.ok(post); assert.equal(put.options.body, file); assert.equal(put.options.headers['Content-Type'], 'image/png'); assert.equal(typeof put.options.body, 'object'); assert.equal(requests.filter(item => item.method === 'GET' && item.url.endsWith('/memory-moments/10/image')).length, 1); assert.ok(revoked.includes('blob:memory-3'), 'the local preview URL is revoked after switching back to browse');
});

test('success toast auto-dismisses without occupying the carousel layout', async () => {
  await renderMemory();
  const fakeTimeouts = installFakeTimeouts();
  try {
    await chooseAndSubmit({ title: 'Toast 計時回憶' });
    const toast = container.querySelector('.memory-success-toast');
    assert.ok(toast);
    assert.equal(toast.getAttribute('role'), 'status');
    assert.equal(toast.getAttribute('aria-live'), 'polite');
    assert.match(toast.textContent, /回憶已儲存/);
    assert.equal(container.querySelector('.memory-notice'), null);
    await act(async () => fakeTimeouts.advance(2799));
    assert.ok(container.querySelector('.memory-success-toast'));
    await act(async () => fakeTimeouts.advance(1));
    assert.equal(container.querySelector('.memory-success-toast'), null);
  } finally {
    fakeTimeouts.restore();
  }
});

test('a newer success toast resets dismissal timing and unmount clears its timer', async () => {
  await renderMemory();
  await click('管理模式');
  const fakeTimeouts = installFakeTimeouts();
  async function saveTitle(title) {
    const edit = container.querySelector('[aria-label^="編輯回憶："]');
    assert.ok(edit);
    await act(async () => edit.click());
    const input = container.querySelector('.memory-edit-form input[maxlength="120"]');
    await inputValue(input, title);
    await act(async () => container.querySelector('.memory-edit-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })));
    await flush();
  }
  try {
    await saveTitle('第一次成功更新');
    assert.match(container.querySelector('.memory-success-toast').textContent, /回憶已更新/);
    await act(async () => fakeTimeouts.advance(2000));
    await saveTitle('第二次成功更新');
    assert.equal(fakeTimeouts.pending(), 1);
    await act(async () => fakeTimeouts.advance(800));
    assert.ok(container.querySelector('.memory-success-toast'), 'the previous timer must not dismiss the newer toast');
    await act(async () => fakeTimeouts.advance(1999));
    assert.ok(container.querySelector('.memory-success-toast'));
    await act(async () => fakeTimeouts.advance(1));
    assert.equal(container.querySelector('.memory-success-toast'), null);

    await saveTitle('卸載前成功更新');
    assert.equal(fakeTimeouts.pending(), 1);
    await act(async () => root.unmount());
    assert.equal(fakeTimeouts.pending(), 0);
    root = createRoot(container);
  } finally {
    fakeTimeouts.restore();
  }
});

test('a token refresh during create keeps the same album identity and applies the successful retry', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage))); await flush(); await click('更多功能'); await click('回憶時光');
  const refreshCount = requests.filter(item => item.url.endsWith('/auth/refresh')).length;
  const listCount = requests.filter(item => item.url.includes('/memory-moments?')).length;
  failures.create401Once = 1;
  await chooseAndSubmit({ title: '更新權杖後仍顯示' });
  assert.match(container.querySelector('.memory-card-caption').textContent, /更新權杖後仍顯示/);
  assert.equal(requests.filter(item => item.method === 'POST' && item.url.endsWith('/memory-moments')).length, 2);
  assert.equal(requests.filter(item => item.url.endsWith('/auth/refresh')).length, refreshCount + 1);
  assert.equal(requests.filter(item => item.url.includes('/memory-moments?')).length, listCount, 'access-token refresh must not reload the album');
});

test('loading disables add and manage until the initial album refresh completes', async () => {
  let resolveList;
  const pendingList = new Promise(resolve => { resolveList = resolve; });
  const baseFetch = globalThis.fetch;
  globalThis.fetch = (input, options = {}) => String(input).includes('/memory-moments?') ? pendingList : baseFetch(input, options);
  await act(async () => root.render(createElement(MemoryHarness)));
  await act(async () => { await Promise.resolve(); });
  const addButton = [...container.querySelectorAll('button')].find(item => item.textContent.includes('新增回憶'));
  const manageButton = [...container.querySelectorAll('button')].find(item => item.textContent.includes('管理模式'));
  assert.equal(addButton.disabled, true);
  assert.equal(manageButton.disabled, true);
  await act(async () => addButton.click());
  assert.equal(container.querySelector('.memory-add'), null);
  resolveList(Response.json(serverMemories));
  await flush();
  assert.equal(addButton.disabled, false);
  assert.equal(manageButton.disabled, false);
});

test('a transient post-upload image read failure is recovered without a stale warning', async () => {
  failures.imageAttempts.set(10, 1);
  await renderMemory();
  await chooseAndSubmit({ title: '重新載入後顯示照片' });
  assert.match(container.querySelector('.memory-card-caption').textContent, /重新載入後顯示照片/);
  assert.equal(container.textContent.includes('照片暫時無法載入'), false);
  assert.equal(requests.filter(item => item.method === 'GET' && item.url.endsWith('/memory-moments/10/image')).length, 2);
  assert.equal(requests.some(item => item.method === 'DELETE' && item.url.endsWith('/memory-moments/10')), false);
});

test('a post-upload image read failure keeps the persisted record without cleanup or duplicate retry prompt', async () => {
  failures.images.add(10); await renderMemory(); await chooseAndSubmit({ title: '已保存但圖片暫時失敗' }); assert.match(container.textContent, /回憶已儲存/); assert.match(container.textContent, /照片暫時無法載入/); assert.equal(serverMemories.some(item => item.id === 10), true); assert.equal(requests.some(item => item.method === 'DELETE' && item.url.endsWith('/memory-moments/10')), false); assert.equal(container.querySelector('.memory-add'), null);
});

test('an invalid replacement clears the previous valid image and cannot submit it', async () => {
  await renderMemory(); await click('新增回憶');
  const input = container.querySelector('input[type="file"]');
  Object.defineProperty(input, 'files', { configurable: true, value: [new window.File(['image'], 'valid.png', { type: 'image/png' })] });
  await act(async () => input.dispatchEvent(new window.Event('change', { bubbles: true })));
  const validPreview = container.querySelector('.memory-add img').getAttribute('src');
  assert.match(container.textContent, /已選擇：valid.png/);
  Object.defineProperty(input, 'files', { configurable: true, value: [new window.File(['text'], 'notes.txt', { type: 'text/plain' })] });
  await act(async () => input.dispatchEvent(new window.Event('change', { bubbles: true })));
  assert.match(container.querySelector('[role="alert"]').textContent, /JPEG、PNG 或 WEBP/);
  assert.equal(container.querySelector('.memory-add img'), null);
  assert.equal(container.textContent.includes('已選擇：valid.png'), false);
  assert.equal(revoked.filter(url => url === validPreview).length, 1);
  const postsBeforeSubmit = requests.filter(item => item.method === 'POST' && item.url.endsWith('/memory-moments')).length;
  await act(async () => container.querySelector('.memory-add form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })));
  assert.match(container.querySelector('[role="alert"]').textContent, /請先選擇一張照片/);
  assert.equal(requests.filter(item => item.method === 'POST' && item.url.endsWith('/memory-moments')).length, postsBeforeSubmit);

  const secondValid = new window.File(['image'], 'second.png', { type: 'image/png' });
  Object.defineProperty(input, 'files', { configurable: true, value: [secondValid] });
  await act(async () => input.dispatchEvent(new window.Event('change', { bubbles: true })));
  const secondPreview = container.querySelector('.memory-add img').getAttribute('src');
  const oversized = new window.File(['image'], 'large.png', { type: 'image/png' });
  Object.defineProperty(oversized, 'size', { configurable: true, value: 15 * 1024 * 1024 + 1 });
  Object.defineProperty(input, 'files', { configurable: true, value: [oversized] });
  await act(async () => input.dispatchEvent(new window.Event('change', { bubbles: true })));
  assert.match(container.querySelector('[role="alert"]').textContent, /15 MB/);
  assert.equal(container.querySelector('.memory-add img'), null);
  assert.equal(revoked.filter(url => url === secondPreview).length, 1);
  assert.equal(container.querySelector('input[maxlength="120"]').maxLength, 120);
  assert.equal(container.querySelector('textarea[maxlength="500"]').maxLength, 500);
});

test('POST failure does not upload and 503 has a friendly storage message', async () => {
  failures.create = 503; await renderMemory(); await chooseAndSubmit(); assert.equal(requests.some(item => item.method === 'PUT'), false); assert.match(container.querySelector('[role="alert"]').textContent, /儲存服務目前尚未啟用/); assert.equal(container.querySelector('.memory-add') !== null, true);
});

test('upload failure compensates pending metadata once and preserves preview for retry', async () => {
  failures.upload = 503; await renderMemory(); await chooseAndSubmit(); const cleanup = requests.filter(item => item.method === 'DELETE' && item.url.endsWith('/memory-moments/10')); assert.equal(cleanup.length, 1); assert.match(container.querySelector('[role="alert"]').textContent, /儲存服務目前尚未啟用/); assert.equal(container.querySelector('.memory-add img')?.getAttribute('src'), 'blob:memory-3'); assert.equal(revoked.includes('blob:memory-3'), false);
});

test('PATCH commits only after success and failure preserves the previous card', async () => {
  await renderMemory(); await click('管理模式'); await click('編輯回憶：後端回憶 2'); const title = container.querySelector('.memory-edit-form input[maxlength="120"]'); await inputValue(title, '更新後的回憶'); failures.patch = 500; await act(async () => container.querySelector('.memory-edit-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }))); await flush(); assert.equal(container.querySelector('.memory-thumbnail-grid h3').textContent, '後端回憶 2'); assert.equal(title.value, '更新後的回憶'); assert.match(container.querySelector('[role="alert"]').textContent, /儲存失敗/);
  failures.patch = 0; await act(async () => container.querySelector('.memory-edit-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }))); await flush(); assert.equal(container.querySelector('.memory-thumbnail-grid h3').textContent, '更新後的回憶');
});

test('an AI photo description is sent only after consent, comes back as an editable draft, and is saved with the edit', async () => {
  await renderMemory(); await click('管理模式'); await click('編輯回憶：後端回憶 2');
  const button = () => [...container.querySelectorAll('.memory-vision button')].find(item => item.textContent.includes('讓 AI 描述照片'));
  const consent = () => container.querySelector('.memory-vision-consent input');
  const visual = () => container.querySelector('.memory-vision textarea');
  assert.equal(button().disabled, true, 'nothing can be sent before ticking consent');
  assert.match(container.querySelector('.memory-vision').textContent, /Groq 雲端/);
  await act(async () => consent().click()); await flush();
  assert.equal(consent().checked, true); assert.equal(button().disabled, false);
  await act(async () => button().click()); await flush();
  const posts = requests.filter(item => item.method === 'POST' && item.url.endsWith('/memory-moments/2/visual-description'));
  assert.equal(posts.length, 1); assert.deepEqual(JSON.parse(posts[0].options.body), { consent: true });
  assert.equal(visual().value, '白色建築前有寬廣的廣場和階梯。');
  assert.match(container.querySelector('.memory-vision-note').textContent, /AI 可能看錯/);
  assert.equal(consent().checked, false, 'consent covers one send'); assert.equal(button().disabled, true);
  assert.equal(requests.some(item => item.method === 'PATCH'), false, 'the draft is not saved by itself');
  await inputValue(visual(), '白色建築前有廣場和很多階梯。');
  await act(async () => container.querySelector('.memory-edit-form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }))); await flush();
  const patch = requests.find(item => item.method === 'PATCH' && item.url.endsWith('/memory-moments/2'));
  assert.equal(JSON.parse(patch.options.body).visual_description, '白色建築前有廣場和很多階梯。');
  assert.equal(container.querySelector('.memory-edit-form'), null);
  assert.match(container.querySelector('.memory-thumbnail-grid article').textContent, /已有照片內容描述/);
});

test('a failed AI description explains why and leaves the text and the photo unchanged', async () => {
  serverMemories = serverMemories.map(item => item.id === 2 ? { ...item, visual_description: '原本的描述' } : item);
  failures.describe = 422; failures.describeMessage = '這張照片暫時無法可靠描述，沒有產生草稿；可以自己填寫照片內容。';
  await renderMemory(); await click('管理模式'); await click('編輯回憶：後端回憶 2');
  assert.equal(container.querySelector('.memory-vision textarea').value, '原本的描述');
  await act(async () => container.querySelector('.memory-vision-consent input').click()); await flush();
  await click('讓 AI 描述照片');
  assert.match(container.querySelector('.memory-vision [role="alert"]').textContent, /無法可靠描述/);
  assert.equal(container.querySelector('.memory-vision textarea').value, '原本的描述');
  assert.equal(container.querySelector('.memory-vision-note'), null);
  assert.equal(requests.some(item => item.method === 'PATCH'), false);
});

test('opening another photo clears the consent given for the previous one', async () => {
  await renderMemory(); await click('管理模式'); await click('編輯回憶：後端回憶 2');
  await act(async () => container.querySelector('.memory-vision-consent input').click()); await flush();
  await click('取消'); await click('編輯回憶：後端回憶 1');
  assert.equal(container.querySelector('.memory-vision-consent input').checked, false);
  assert.equal(requests.some(item => item.url.includes('/visual-description')), false);
});

test('DELETE removes and revokes only after success while failure keeps the item visible', async () => {
  await renderMemory(); await click('管理模式'); failures.delete = 500; await click('刪除回憶：後端回憶 2'); await click('確認刪除'); assert.equal(container.querySelectorAll('.memory-thumbnail-grid article').length, 2); assert.equal(revoked.length, 0); assert.ok(container.querySelector('[role="alertdialog"]'));
  failures.delete = 0; await click('確認刪除'); assert.equal(container.querySelectorAll('.memory-thumbnail-grid article').length, 1); assert.ok(revoked.includes('blob:memory-1'));
});

test('family manages only own-created records while senior can manage all', async () => {
  role = 'family'; auth.expireSession(); session = await auth.loginAccount('family@example.com', 'password'); await renderMemory(); await click('管理模式'); assert.ok(container.querySelector('[aria-label="編輯回憶：後端回憶 2"]')); assert.equal(container.querySelector('[aria-label="編輯回憶：後端回憶 1"]'), null); assert.match(container.textContent, /僅建立者可管理/);
  await act(async () => root.unmount()); root = createRoot(container); role = 'senior'; auth.expireSession(); session = await auth.loginAccount('senior@example.com', 'password'); await renderMemory(); await click('管理模式'); assert.equal(container.querySelectorAll('[aria-label^="編輯回憶："]').length, 2);
});

test('loading, empty, list error, retry, and single image failure are isolated', async () => {
  serverMemories = []; await renderMemory(); assert.match(container.textContent, /目前還沒有回憶/);
  failures.list = 500; await act(async () => root.unmount()); root = createRoot(container); await renderMemory(); assert.match(container.textContent, /暫時無法載入回憶/); failures.list = 0; await click('重新載入'); assert.match(container.textContent, /目前還沒有回憶/);
  serverMemories = [apiMemory({ id: 1 }), apiMemory({ id: 2 })]; failures.images.add(2); await act(async () => root.unmount()); root = createRoot(container); await renderMemory(); assert.equal(container.querySelectorAll('.memory-carousel-card').length, 2); await click('下一張回憶'); assert.match(container.textContent, /照片暫時無法載入/); assert.match(container.querySelector('.memory-card-caption').textContent, /後端回憶 2/);
});

test('a forbidden album list shows a permission-specific message without backend details', async () => {
  failures.list = 403;
  await renderMemory();
  assert.match(container.textContent, /你沒有權限查看這個回憶相簿/);
  assert.equal(container.textContent.includes('list failed'), false);
});

test('stale senior response cannot overwrite a newer senior session', async () => {
  let resolveOld; const oldList = new Promise(resolve => { resolveOld = resolve; }); const baseFetch = globalThis.fetch;
  globalThis.fetch = (input, options = {}) => { const url = String(input); if (url.includes('/seniors/3/memory-moments?')) { requests.push({ url, method: options.method ?? 'GET', options }); return oldList; } if (url.includes('/seniors/4/memory-moments?')) return Response.json([apiMemory({ id: 4, senior_id: 4, title: '新照護對象回憶' })]); return baseFetch(input, options); };
  await act(async () => root.render(createElement(MemoryHarness, { activeSession: session, seniorId: 3 }))); await act(async () => root.render(createElement(MemoryHarness, { activeSession: session, seniorId: 4 }))); await flush(); assert.match(container.textContent, /新照護對象回憶/); resolveOld(Response.json([apiMemory({ id: 1, title: '舊照護對象回憶' })])); await flush(); assert.equal(container.textContent.includes('舊照護對象回憶'), false);
});


test('a stale image response is revoked and cannot overwrite a new album identity', async () => {
  serverMemories = [apiMemory({ id: 1, title: '舊相簿照片' })];
  const baseFetch = globalThis.fetch;
  let releaseOldImage;
  let holdFirstImage = true;
  globalThis.fetch = (input, options = {}) => {
    const url = String(input);
    if (url.includes('/seniors/4/memory-moments?')) return Response.json([apiMemory({ id: 4, senior_id: 4, title: '新相簿照片' })]);
    if (holdFirstImage && url.endsWith('/memory-moments/1/image')) {
      holdFirstImage = false;
      requests.push({ url, method: options.method ?? 'GET', options });
      return new Promise(resolve => { releaseOldImage = resolve; });
    }
    return baseFetch(input, options);
  };
  await act(async () => root.render(createElement(MemoryHarness, { activeSession: session, seniorId: 3 })));
  await flush();
  await act(async () => root.render(createElement(MemoryHarness, { activeSession: session, seniorId: 4 })));
  await flush();
  assert.match(container.querySelector('.memory-card-caption').textContent, /新相簿照片/);
  releaseOldImage(new Response(new Blob(['old'], { type: 'image/png' })));
  await flush();
  assert.match(container.querySelector('.memory-card-caption').textContent, /新相簿照片/);
  assert.ok(revoked.includes('blob:memory-2'), 'the object URL created by the stale image response is revoked');
  assert.equal(container.querySelector('.memory-carousel-card img')?.getAttribute('src'), 'blob:memory-1');
});

test('authenticated image request retries once after 401 without exposing token in URL', async () => {
  let attempts = 0; const baseFetch = globalThis.fetch; globalThis.fetch = async (input, options = {}) => { const url = String(input); if (url.endsWith('/memory-moments/99/image')) { requests.push({ url, method: options.method ?? 'GET', options }); attempts += 1; if (attempts === 1) return errorResponse(401, 'expired'); return new Response(new Blob(['ok'], { type: 'image/png' })); } return baseFetch(input, options); };
  const blob = await vocareApi.fetchMemoryMomentImage(session, 99); assert.equal(await blob.text(), 'ok'); assert.equal(attempts, 2); assert.equal(requests.filter(item => item.url.includes('memory-token')).length, 0);
});

test('reduced motion styling and production copy remain intact', async () => {
  const css = await readFile(new URL('../app/memory-moments.css', import.meta.url), 'utf8'); const source = await readFile(new URL('../app/memory-moments.tsx', import.meta.url), 'utf8'); assert.match(css, /prefers-reduced-motion:\s*reduce/); assert.doesNotMatch(source, /TEMPORARY PREVIEW|加入介面預覽|重新載入後不會保留/);
});
