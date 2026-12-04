import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window();
Object.assign(globalThis, {
  window,
  document: window.document,
  HTMLElement: window.HTMLElement,
  Node: window.Node,
  IS_REACT_ACT_ENVIRONMENT: true,
});
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { FamilyMessageCenter } = await import(await clientModuleUrl('../app/family-message-center.tsx'));

const session = { profileId: 9, role: 'family', accessToken: 'family-token' };
let host, root, messages, allowed, loadFails, sendFails, calls, draft, changedMessages;
let intervalCallbacks, clearedIntervals, holdMessageLoads, messageLoadReleases;
const nativeSetInterval = window.setInterval.bind(window);
const nativeClearInterval = window.clearInterval.bind(window);

const row = (id, sender_role, content, created_at, read_at = null) => ({
  id, senior_id: 4, family_member_id: 9, sender_role, content, created_at, read_at,
});
async function settle() { await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); }); }
async function render() {
  const props = {
    session, seniorId: 4, familyMemberId: 9, seniorName: '王伯伯', familyName: '林小美', allowed,
    initialMessages: [], draft,
    onDraftChange(value) { draft = value; void render(); },
    onMessagesChange(value) { changedMessages = value; },
    onCall() {},
  };
  await act(async () => root.render(createElement(FamilyMessageCenter, props)));
}
async function click(text) {
  const button = [...host.querySelectorAll('button')].find(item => item.textContent.includes(text));
  assert.ok(button, `Missing button: ${text}`);
  await act(async () => button.click());
}
async function type(text) {
  const textarea = host.querySelector('textarea');
  assert.ok(textarea);
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(textarea, text);
    textarea.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
}

test.beforeEach(() => {
  messages = [
    row(2, 'family', '家屬先留言', '2026-11-01T15:20:00Z', '2026-11-02T01:00:00Z'),
    row(1, 'senior', '長者較早留言', '2026-11-01T01:10:00Z'),
    row(3, 'senior', '隔日回覆', '2026-11-02T02:30:00Z'),
  ];
  allowed = true; loadFails = false; sendFails = false; calls = []; draft = ''; changedMessages = [];
  intervalCallbacks = []; clearedIntervals = []; holdMessageLoads = false; messageLoadReleases = [];
  window.setInterval = callback => { intervalCallbacks.push(callback); return intervalCallbacks.length; };
  window.clearInterval = id => { clearedIntervals.push(id); };
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url: String(url), options });
    const path = String(url);
    if (path.includes('/family-links/')) return Response.json({ can_use_messages: allowed });
    if (!allowed) return Response.json({ error: { message: '未授權' } }, { status: 403 });
    if (path.includes('/messages?')) {
      if (loadFails) return Response.json({ error: { message: '留言讀取失敗' } }, { status: 503 });
      const snapshot = structuredClone(messages);
      if (holdMessageLoads) await new Promise(resolve => messageLoadReleases.push(resolve));
      return Response.json(snapshot);
    }
    if (path.match(/\/messages\/\d+\/read$/) && options.method === 'PATCH') {
      const id = Number(path.match(/\/messages\/(\d+)\/read$/)[1]);
      const current = messages.find(item => item.id === id);
      const updated = { ...current, read_at: '2026-11-02T03:00:00Z' };
      messages = messages.map(item => item.id === id ? updated : item);
      return Response.json(updated);
    }
    if (path.endsWith('/messages') && options.method === 'POST') {
      if (sendFails) return Response.json({ error: { message: '傳送失敗' } }, { status: 503 });
      const payload = JSON.parse(options.body);
      const created = { ...payload, id: 99, created_at: '2026-11-02T04:00:00Z', read_at: null };
      messages.push(created); return Response.json(created);
    }
    if (path.includes('/contacts')) return Response.json([]);
    if (path.includes('/call-records')) return Response.json([]);
    throw new Error(`Unexpected request: ${options.method ?? 'GET'} ${path}`);
  };
  host = document.createElement('div'); document.body.append(host); root = createRoot(host);
});

test.afterEach(async () => {
  messageLoadReleases.splice(0).forEach(resolve => resolve());
  await act(async () => root.unmount()); host.remove(); await window.happyDOM.abort();
  window.setInterval = nativeSetInterval; window.clearInterval = nativeClearInterval;
});

test('renders only the requested one-to-one scope, sorted sender bubbles, Taipei dates and backend read state', async () => {
  messages.push({ ...row(777, 'family', '其他家屬不應出現', '2026-11-02T02:40:00Z'), family_member_id: 999 });
  await render(); await settle();
  assert.match(host.textContent, /只包含您與王伯伯/);
  const bubbles = [...host.querySelectorAll('.family-message-bubble')];
  assert.equal(bubbles.length, 3);
  assert.doesNotMatch(host.textContent, /其他家屬不應出現/);
  assert.match(bubbles[0].textContent, /王伯伯.*長者較早留言/s);
  assert.ok(bubbles[0].classList.contains('is-senior'));
  assert.match(bubbles[1].textContent, /林小美.*家屬先留言.*已讀/s);
  assert.ok(bubbles[1].classList.contains('is-mine'));
  assert.equal(host.querySelectorAll('.family-message-date').length, 2);
  assert.ok(calls.some(call => /\/messages\/1\/read$/.test(call.url)));
  assert.ok(calls.some(call => /\/messages\/3\/read$/.test(call.url)));
  assert.equal(changedMessages.filter(item => item.sender_role === 'senior' && item.read_at).length, 2);
});

test('failed send preserves the draft and retry uses the authenticated family identity', async () => {
  await render(); await settle(); await type('  真實家屬留言  ');
  sendFails = true; await click('傳送留言'); await settle();
  assert.equal(host.querySelector('textarea').value, '  真實家屬留言  ');
  assert.match(host.textContent, /內容已保留/);
  assert.equal(host.querySelectorAll('.family-message-bubble').length, 3);
  sendFails = false; await click('傳送留言'); await settle();
  const posts = calls.filter(call => call.url.endsWith('/messages') && call.options.method === 'POST');
  assert.equal(posts.length, 2);
  assert.deepEqual(JSON.parse(posts.at(-1).options.body), {
    senior_id: 4, family_member_id: 9, sender_role: 'family', content: '真實家屬留言',
  });
  assert.equal(host.querySelector('textarea').value, '');
  assert.match(host.textContent, /真實家屬留言/);
});

test('compact composer only shows the count for a draft and does not allow empty sends', async () => {
  await render(); await settle();
  assert.equal(host.querySelector('.family-message-count'), null);
  assert.equal(host.querySelector('button[type="submit"]').disabled, true);
  await type('一則留言');
  assert.equal(host.querySelector('.family-message-count').textContent, '4 / 1000');
  assert.equal(host.querySelector('button[type="submit"]').disabled, false);
  await type('   ');
  assert.equal(host.querySelector('button[type="submit"]').disabled, true);
  await type('');
  assert.equal(host.querySelector('.family-message-count'), null);
});

test('failed initial load is not presented as an empty conversation and can be retried', async () => {
  loadFails = true;
  await render(); await settle();
  assert.match(host.textContent, /暫時無法取得留言/);
  assert.match(host.textContent, /目前無法判斷是否已有留言/);
  assert.equal(host.querySelector('.family-message-bubble'), null);
  loadFails = false;
  await click('重新載入'); await settle();
  assert.equal(host.querySelectorAll('.family-message-bubble').length, 3);
  assert.doesNotMatch(host.textContent, /暫時無法取得留言/);
});

test('five-second polling never overlaps, clears its timer and ignores a response after revocation', async () => {
  await render(); await settle();
  const messageCallsBefore = calls.filter(call => call.url.includes('/messages?')).length;
  holdMessageLoads = true;
  await act(async () => {
    intervalCallbacks.at(-1)();
    intervalCallbacks.at(-1)();
    await Promise.resolve();
  });
  await settle();
  assert.equal(calls.filter(call => call.url.includes('/messages?')).length, messageCallsBefore + 1);
  assert.equal(messageLoadReleases.length, 1);

  allowed = false;
  await render();
  assert.match(host.textContent, /未獲授權/);
  assert.equal(host.querySelector('.family-message-bubble'), null);
  assert.ok(clearedIntervals.length >= 1);

  await act(async () => messageLoadReleases.splice(0).forEach(resolve => resolve()));
  await settle();
  assert.match(host.textContent, /未獲授權/);
  assert.equal(host.querySelector('.family-message-bubble'), null);
});

test('large histories render a bounded page and permission revocation removes protected content', async () => {
  messages = Array.from({ length: 45 }, (_, index) => row(index + 1, index % 2 ? 'family' : 'senior', `留言 ${index + 1}`, `2026-10-${String(Math.floor(index / 2) + 1).padStart(2, '0')}T01:00:00Z`));
  await render(); await settle();
  assert.equal(host.querySelectorAll('.family-message-bubble').length, 40);
  assert.doesNotMatch(host.textContent, /留言 1(?:\D|$)/);
  await click('顯示較早留言');
  assert.equal(host.querySelectorAll('.family-message-bubble').length, 45);
  allowed = false;
  await act(async () => { window.dispatchEvent(new window.Event('focus')); await Promise.resolve(); });
  await settle();
  assert.match(host.textContent, /未獲授權/);
  assert.equal(host.querySelector('.family-message-bubble'), null);
  assert.equal(host.querySelector('textarea'), null);
});


test('keeps an upward reader in place, exposes return-to-latest, and bounds composer growth', async () => {
  messages = Array.from({ length: 14 }, (_, index) => row(index + 1, index % 2 ? 'family' : 'senior', `歷史留言 ${index + 1}`, `2026-11-02T${String(index).padStart(2, '0')}:00:00Z`));
  await render(); await settle();
  const history = host.querySelector('.family-message-history');
  assert.ok(history);
  Object.defineProperties(history, {
    scrollHeight: { configurable: true, get: () => 1200 },
    clientHeight: { configurable: true, get: () => 300 },
  });
  history.scrollTop = 700;
  await act(async () => history.dispatchEvent(new window.Event('scroll', { bubbles: true })));
  assert.match(host.textContent, /回到最新訊息/);

  const preservedScroll = history.scrollTop;
  messages.push(row(15, 'senior', '輪詢取得的新留言', '2026-11-02T15:00:00Z'));
  await act(async () => { intervalCallbacks.at(-1)(); await Promise.resolve(); });
  await settle();
  assert.match(host.textContent, /輪詢取得的新留言/);
  assert.equal(history.scrollTop, preservedScroll);

  await click('回到最新訊息');
  assert.equal(history.scrollTop, 1200);
  assert.doesNotMatch(host.textContent, /回到最新訊息/);

  const textarea = host.querySelector('textarea');
  assert.equal(Number(textarea.rows), 1);
  assert.equal(textarea.maxLength, 1000);
  Object.defineProperty(textarea, 'scrollHeight', { configurable: true, get: () => 220 });
  await type('第一行\n第二行\n第三行\n第四行\n第五行\n第六行');
  assert.equal(textarea.style.height, '152px');
  assert.equal(textarea.style.overflowY, 'auto');
});

test('resizing the history follows the latest conversation without moving an upward reader', async () => {
  const previous = globalThis.ResizeObserver;
  let resize;
  globalThis.ResizeObserver = class { constructor(callback) { resize = callback; } observe() {} disconnect() {} };
  try {
    await render(); await settle();
    const history = host.querySelector('.family-message-history');
    Object.defineProperties(history, { scrollHeight: { configurable: true, get: () => 1200 }, clientHeight: { configurable: true, get: () => 300 } });
    history.scrollTop = 900;
    await act(async () => history.dispatchEvent(new window.Event('scroll', { bubbles: true })));
    await act(async () => resize());
    assert.equal(history.scrollTop, 1200);
    history.scrollTop = 400;
    await act(async () => history.dispatchEvent(new window.Event('scroll', { bubbles: true })));
    await act(async () => resize());
    assert.equal(history.scrollTop, 400);
  } finally { globalThis.ResizeObserver = previous; }
});

test('labels the three declared sources and colors only family AI proxy replies', async () => {
  const sources = ['human', 'ai_generated', 'ai_assisted', 'template', 'unknown', undefined];
  messages = sources.map((source, index) => ({
    ...row(index + 10, 'family', '今天的花開得很漂亮。', '2026-11-02T02:30:00Z', '2026-11-02T02:40:00Z'),
    source,
  }));
  messages.push({ ...row(20, 'senior', '我剛剛也去看了。', '2026-11-02T02:31:00Z'), source: 'human' });
  await render();
  await settle();
  const bubbles = [...host.querySelectorAll('.family-message-bubble')];
  assert.deepEqual(bubbles.map(bubble => bubble.querySelector('.family-message-source')?.textContent),
    [undefined, 'AI 代理', 'AI 輔助回覆', '系統回覆', undefined, undefined, undefined]);
  assert.deepEqual(bubbles.map(bubble => bubble.classList.contains('is-ai-proxy')),
    [false, true, false, false, false, false, false]);
  assert.ok(bubbles.slice(0, 6).every(bubble => bubble.classList.contains('is-mine')));
  assert.ok(bubbles[6].classList.contains('is-senior'));
  assert.equal(bubbles[1].querySelector('small').textContent, '已讀');
});
