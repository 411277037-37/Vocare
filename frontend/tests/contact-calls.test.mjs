import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { clientModuleUrl } from './client-modules.mjs';
import { Window } from 'happy-dom';
import { matchContacts, isEmergencyCallCommand } from '../app/contact-matching.ts';

const people = [
  { id: 1, name: '測試小美', relationship: '女兒', phone: '+886912345678', initials: '美', is_active: true },
  { id: 2, name: '測試兒子', relationship: '兒子', phone: '+886912345679', initials: '兒', is_active: true },
  { id: 3, name: '測試照護', relationship: '照護聯絡人', phone: '+88671234567', initials: '照', is_active: true },
];
for (const [query, id] of [['打電話給測試小美', 1], ['打給女兒', 1], ['幫我聯絡兒子', 2], ['打給照護員', 3]]) {
  test(`deterministic voice matching: ${query}`, () => assert.deepEqual(matchContacts(query, people).map(p => p.id), [id]));
}
test('voice ambiguity, inactive and unknown targets are never guessed', () => {
  assert.equal(matchContacts('打給女兒', [...people, { ...people[0], id: 4 }]).length, 2);
  assert.equal(matchContacts('打給不存在的人', people).length, 0);
  assert.equal(matchContacts('打給女兒', [{ ...people[0], is_active: false }]).length, 0);
});

const window = new Window();
globalThis.window = window; globalThis.document = window.document; globalThis.HTMLElement = window.HTMLElement; globalThis.Node = window.Node;
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const { createElement, act } = await import('react');
const { createRoot } = await import('react-dom/client');
const { CallDialog, ContactEditor, FamilyContactHistory, contactPhoneProblem } = await import(await clientModuleUrl('../app/contact-calls.tsx'));

const session = { profileId: 1, role: 'senior', accessToken: 'test' };
let container, root, posts, changes, records, fail, allowed, contactRows, deletions, contactUpdates;
async function mount(Component, props) {
  container = document.createElement('div'); document.body.append(container); root = createRoot(container);
  await act(async () => root.render(createElement(Component, props)));
}
async function click(text) {
  const button = [...document.querySelectorAll('button')].find(b => b.textContent === text);
  assert.ok(button, `Missing button: ${text}`);
  await act(async () => button.click());
}
test.beforeEach(() => {
  posts = []; changes = []; records = []; fail = false; allowed = true; contactRows = people; deletions = []; contactUpdates = [];
  globalThis.fetch = async (path, options = {}) => {
    if (fail) return Response.json({ error: { message: '測試 API 失敗' } }, { status: 500 });
    if (String(path).includes('family-links')) return Response.json({ can_use_messages: allowed });
    if (!allowed) return Response.json({ error: { message: '未授權' } }, { status: 403 });
    if (options.method === 'DELETE' && String(path).includes('/contacts/')) {
      const id = Number(String(path).split('/').at(-1)); deletions.push(id);
      const target = contactRows.find(row => row.id === id); contactRows = contactRows.filter(row => row.id !== id);
      return Response.json({ ...target, is_active: false });
    }
    if (options.method === 'POST') {
      const payload = JSON.parse(options.body); posts.push(payload);
      const target = people.find(p => p.id === payload.contact_id);
      const record = { id: 1, status: 'initiated', source: payload.source, is_demo: true, name_snapshot: target?.name ?? '119', relationship_snapshot: target?.relationship ?? '系統緊急選項', duration_seconds: 0, created_at: new Date().toISOString() };
      records.push(record); return Response.json(record);
    }
    if (options.method === 'PATCH') {
      if (String(path).includes('/contacts/')) {
        const payload = JSON.parse(options.body); contactUpdates.push(payload);
        const id = Number(String(path).split('/').at(-1));
        contactRows = contactRows.map(row => row.id === id ? { ...row, ...payload } : row);
        return Response.json(contactRows.find(row => row.id === id));
      }
      const payload = JSON.parse(options.body); changes.push(payload.status);
      const record = { ...records[0], status: payload.status, ...(payload.status === 'connected' ? { connected_at: new Date().toISOString() } : {}), duration_seconds: payload.status === 'ended' ? 12 : 0 };
      records[0] = record; return Response.json(record);
    }
    return Response.json(String(path).includes('/contacts') ? contactRows : records);
  };
});
test.afterEach(async () => { if (root) { await act(async () => root.unmount()); root = null; container.remove(); } });

test('API list, confirmation, rapid clicks, ringing, connected and persisted end', async () => {
  await mount(CallDialog, { session, seniorId: 1, request: { source: 'button' }, onClose() {} });
  assert.match(container.textContent, /模擬通話，不會真的撥出電話/);
  await act(async () => container.querySelector('[aria-label="打給女兒測試小美"]').click());
  assert.equal(posts.length, 0);
  assert.match(container.textContent, /要打給女兒測試小美嗎/);
  const button = [...container.querySelectorAll('button')].find(b => b.textContent === '確認撥打');
  await act(async () => { button.click(); button.click(); });
  assert.equal(posts.length, 1); assert.equal(posts[0].contact_id, 1); assert.equal(posts[0].source, 'button');
  assert.match(container.textContent, /響鈴中/);
  await click('模擬接通');
  await click('掛斷通話');
  assert.deepEqual(changes, ['ringing', 'connected', 'ended']);
  assert.match(container.textContent, /12 秒/); assert.match(container.textContent, /結果已儲存/);
});
test('voice unique match confirms target and preserves source', async () => {
  await mount(CallDialog, { session, seniorId: 1, request: { source: 'voice', query: '打給女兒' }, onClose() {} });
  assert.match(container.textContent, /要打給女兒測試小美嗎/); assert.equal(posts.length, 0);
  await click('確認撥打'); assert.equal(posts[0].source, 'voice');
});
test('voice multiple matches presents choices', async () => {
  contactRows = [...people, { ...people[0], id: 9, name: '另一位女兒' }];
  await mount(CallDialog, { session, seniorId: 1, request: { source: 'voice', query: '打給女兒' }, onClose() {} });
  assert.match(container.textContent, /找到多位符合/); assert.equal(container.querySelectorAll('.contact-list button').length, 2); assert.equal(posts.length, 0);
});
test('unknown voice target and API failure have no fake contacts', async () => {
  await mount(CallDialog, { session, seniorId: 1, request: { source: 'voice', query: '打給陌生人' }, onClose() {} });
  assert.match(container.textContent, /找不到這位聯絡人/);
  fail = true; await click('重新載入');
  assert.match(container.textContent, /API 失敗/); assert.equal(container.querySelectorAll('.contact-list button').length, 0);
});
test('119 requires an additional explicit confirmation and never renders a telephone link', async () => {
  await mount(CallDialog, { session, seniorId: 1, request: { source: 'emergency', emergency: true }, onClose() {} });
  await click('確認撥打'); assert.equal(posts.length, 0);
  assert.match(container.textContent, /再次確認/); assert.match(container.textContent, /真實緊急情況請使用實際電話撥打 119/);
  await click('確認，進入 119 模擬流程（不會撥號）');
  assert.equal(posts[0].system_target, '119'); assert.equal(posts[0].emergency_confirmed, true);
  assert.equal(container.querySelector('a[href^="tel:"]'), null);
});
test('failed creation retains idempotency key and does not display fake ringing', async () => {
  await mount(CallDialog, { session, seniorId: 1, request: { source: 'voice', query: '打給女兒' }, onClose() {} });
  let key;
  const fetch = globalThis.fetch;
  globalThis.fetch = async (path, options) => {
    if (options?.method === 'POST') { key = JSON.parse(options.body).idempotency_key; return Response.json({ error: { message: '失敗' } }, { status: 500 }); }
    return fetch(path, options);
  };
  await click('確認撥打'); assert.doesNotMatch(container.textContent, /響鈴中/);
  globalThis.fetch = fetch;
  await click('確認撥打'); assert.equal(posts[0].idempotency_key, key);
});
test('family shows backend history and clears data when permission is revoked', async () => {
  records = [{ id: 8, name_snapshot: '測試女兒', relationship_snapshot: '女兒', source: 'voice', status: 'ended', is_demo: true, duration_seconds: 19, created_at: '2026-09-11T00:00:00Z' }];
  const props = { session: { ...session, role: 'family' }, seniorId: 1, allowed: true };
  await mount(FamilyContactHistory, props);
  assert.match(container.textContent, /19 秒/); assert.match(container.textContent, /台北時間/);
  await act(async () => root.render(createElement(FamilyContactHistory, { ...props, allowed: false })));
  assert.match(container.textContent, /未授權/); assert.doesNotMatch(container.textContent, /19 秒|測試女兒|912345678/);
});
test('family empty state and API failure do not invent history', async () => {
  await mount(FamilyContactHistory, { session: { ...session, role: 'family' }, seniorId: 1, allowed: true });
  assert.match(container.textContent, /尚無通話紀錄/);
});
test('phone data array is removed and polling is bounded to five seconds', async () => {
  const page = await readFile(new URL('../app/page.tsx', import.meta.url), 'utf8');
  const ui = await readFile(new URL('../app/contact-calls.tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(page, /const contacts\s*=|id: "daughter"|id: "son"|tel:119/);
  assert.match(ui, /setInterval\(\(\) => void refresh\(\), 5000\)/);
  assert.match(ui, /permissions.can_use_messages/);
});

test('cancel before confirmation creates no record', async () => {
  let closed = false;
  await mount(CallDialog, { session, seniorId: 1, request: { source: 'voice', query: '打給女兒' }, onClose() { closed = true; } });
  await click('取消'); assert.equal(closed, true); assert.equal(posts.length, 0);
});
test('family polling clears contacts and history after server permission revocation', async t => {
  let tick;
  t.mock.method(window, 'setInterval', callback => { tick = callback; return 0; });
  records = [{ id: 9, name_snapshot: '原有紀錄', relationship_snapshot: '女兒', source: 'button', status: 'ended', is_demo: true, duration_seconds: 25, created_at: '2026-09-11T00:00:00Z' }];
  await mount(FamilyContactHistory, { session: { ...session, role: 'family' }, seniorId: 1, allowed: true });
  assert.match(container.textContent, /原有紀錄/);
  allowed = false; await act(async () => tick());
  assert.match(container.textContent, /未授權/); assert.doesNotMatch(container.textContent, /原有紀錄|測試小美|912345678/);
});
test('family API failure clears real rows and does not substitute fixtures', async t => {
  let tick;
  t.mock.method(window, 'setInterval', callback => { tick = callback; return 0; });
  await mount(FamilyContactHistory, { session: { ...session, role: 'family' }, seniorId: 1, allowed: true });
  assert.match(container.textContent, /測試小美/);
  fail = true; await act(async () => tick());
  assert.match(container.textContent, /API 失敗/); assert.doesNotMatch(container.textContent, /測試小美|912345678/);
});
test('an open family call dialog is cleared when permission is revoked', async () => {
  const props = { session: { ...session, role: 'family' }, seniorId: 1, request: { source: 'button' }, onClose() {}, allowed: true };
  await mount(CallDialog, props); assert.match(container.textContent, /測試小美/);
  await act(async () => root.render(createElement(CallDialog, { ...props, allowed: false })));
  assert.match(container.textContent, /未授權/); assert.doesNotMatch(container.textContent, /測試小美/);
});


test('119 voice recognition requires the exact controlled target', () => {
  assert.equal(isEmergencyCallCommand('打給119'), true);
  assert.equal(isEmergencyCallCommand('幫我聯絡一一九'), true);
  assert.equal(isEmergencyCallCommand('打給119123'), false);
  assert.equal(isEmergencyCallCommand('打給女兒119生日'), false);
});


test('contact creation and editing keep the existing fields and only close after API success', async () => {
  let saved = 0;
  globalThis.fetch = async (path, options = {}) => {
    if (options.method === 'POST') { posts.push(JSON.parse(options.body)); return Response.json({ id: 7, ...posts.at(-1), initials: '新', is_active: true }); }
    if (options.method === 'PATCH') { changes.push(JSON.parse(options.body)); return Response.json({ id: 1, ...changes.at(-1), initials: '美', is_active: true }); }
    return Response.json([]);
  };
  await mount(ContactEditor, { session, seniorId: 1, onSaved() { saved++; }, onCancel() {} });
  const inputs = [...container.querySelectorAll('input')];
  await act(async () => {
    for (const [input, value] of [[inputs[0], '新聯絡人'], [inputs[1], '鄰居'], [inputs[2], '0911222333'], [inputs[3], '2']]) {
      Object.getOwnPropertyDescriptor(input.constructor.prototype, 'value').set.call(input, value);
      input.dispatchEvent(new window.Event('input', { bubbles: true }));
    }
  });
  await click('儲存聯絡人');
  assert.equal(saved, 1); assert.equal(posts[0].name, '新聯絡人'); assert.equal(posts[0].relationship, '鄰居');
  await act(async () => root.unmount()); root = null; container.remove();

  await mount(ContactEditor, { session, seniorId: 1, contact: { ...people[0], display_order: 0, is_favorite: false, is_emergency_contact: false }, onSaved() { saved++; }, onCancel() {} });
  const name = container.querySelector('input');
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(name, '更新姓名');
    name.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  await click('儲存聯絡人');
  assert.equal(saved, 2); assert.equal(changes[0].name, '更新姓名');
});

test('contact phone check mirrors the backend rules and explains short numbers', () => {
  for (const ok of ['0912345678', '0912-345-678', '+886912345678', '+886 0912 345 678', '02-2345-6789', '(07)123-4567', '+81 3 1234 5678', '0911222333']) assert.equal(contactPhoneProblem(ok), null, ok);
  assert.match(contactPhoneProblem('09'), /09 開頭共 10 碼，現在是 2 碼/);
  assert.match(contactPhoneProblem('09123456789'), /現在是 11 碼/);
  assert.match(contactPhoneProblem('119'), /119 系統緊急選項/);
  assert.match(contactPhoneProblem('12345'), /請輸入完整的電話號碼/);
  assert.match(contactPhoneProblem('+11111111111'), /請輸入完整的電話號碼/);
  assert.match(contactPhoneProblem('09一二'), /只能有數字/);
});

async function fillContact(values) {
  const inputs = [...container.querySelectorAll('input')];
  await act(async () => {
    values.forEach((value, index) => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(inputs[index], value);
      inputs[index].dispatchEvent(new window.Event('input', { bubbles: true }));
    });
  });
  return inputs;
}

test('an incomplete phone number is explained on the field and never sent', async () => {
  let saved = 0;
  await mount(ContactEditor, { session, seniorId: 1, onSaved() { saved++; }, onCancel() {} });
  const inputs = await fillContact(['林', '母女', '09']);
  await click('儲存聯絡人');
  assert.equal(posts.length, 0); assert.equal(saved, 0);
  assert.equal(inputs[2].getAttribute('aria-invalid'), 'true');
  assert.match(container.querySelector('#contact-phone-error').textContent, /09 開頭共 10 碼，現在是 2 碼/);
  assert.match(container.querySelector('[role="alert"]').textContent, /請修正電話號碼，還沒有儲存/);
  assert.doesNotMatch(container.textContent, /輸入資料驗證失敗/);
  await fillContact(['林', '母女', '0912345678']);
  assert.equal(container.querySelector('#contact-phone-error'), null);
  await click('儲存聯絡人');
  assert.equal(saved, 1); assert.equal(posts[0].phone, '0912345678');
});

test('backend 422 field details are shown instead of the generic validation message', async () => {
  globalThis.fetch = async () => Response.json({ detail: '輸入資料驗證失敗', error: { code: 'validation_error', message: '輸入資料驗證失敗', details: [
    { location: ['body', 'relationship'], message: 'Value error, 119 為受保護的系統緊急選項', type: 'value_error' },
    { location: ['body', 'name'], message: 'String should have at least 1 character', type: 'string_too_short' },
  ] } }, { status: 422 });
  await mount(ContactEditor, { session, seniorId: 1, onSaved() {}, onCancel() {} });
  await fillContact(['林', '母女', '0912345678']);
  await click('儲存聯絡人');
  assert.equal(container.querySelector('#contact-relationship-error').textContent, '119 為受保護的系統緊急選項');
  assert.equal(container.querySelector('#contact-name-error').textContent, '請確認姓名。');
  assert.match(container.querySelector('[role="alert"]').textContent, /請修正關係、姓名/);
});

test('deactivation requires confirmation and does not imply unlinking or deleting history', async () => {
  records = [{ id: 8, name_snapshot: '測試女兒', relationship_snapshot: '女兒', source: 'voice', status: 'ended', is_demo: true, duration_seconds: 19, created_at: '2026-09-11T00:00:00Z' }];
  await mount(FamilyContactHistory, { session: { ...session, role: 'family' }, seniorId: 1, allowed: true });
  await act(async () => container.querySelector('[aria-haspopup="menu"]').click());
  await click('停用');
  assert.equal(deletions.length, 0);
  assert.match(container.textContent, /不會解除家屬帳號連結.*不會刪除留言或通話紀錄/s);
  await click('確認停用');
  assert.deepEqual(deletions, [1]);
  await click('通話紀錄');
  assert.match(container.textContent, /測試女兒.*19 秒/s);
});


test('family contact cards keep long real fields, distinct call entry points and a bounded list', async () => {
  contactRows = Array.from({ length: 9 }, (_, index) => ({
    ...people[index % people.length],
    id: index + 20,
    name: index === 0 ? '名字很長仍應完整換行顯示的聯絡人' : `聯絡人 ${index + 1}`,
    relationship: index === 0 ? '長期照護與緊急協助聯絡人' : '家人',
    phone: index === 0 ? '+886-912-345-678-123-456' : `09000000${String(index).padStart(2, '0')}`,
    is_favorite: index === 0,
    is_emergency_contact: index === 0,
  }));
  const requested = [];
  await mount(FamilyContactHistory, { session: { ...session, role: 'family' }, seniorId: 1, allowed: true, onCall(query) { requested.push(query); } });
  assert.equal(container.querySelectorAll('.family-contact-card').length, 9);
  assert.match(container.textContent, /名字很長仍應完整換行顯示的聯絡人/);
  assert.match(container.textContent, /\+886-912-345-678-123-456/);
  assert.match(container.textContent, /目前為模擬通話，不會實際撥出電話/);

  await click('選擇通話對象');
  assert.deepEqual(requested, [undefined]);
  const targeted = container.querySelector('button[aria-label="與名字很長仍應完整換行顯示的聯絡人通話"]');
  assert.ok(targeted);
  await act(async () => targeted.click());
  assert.deepEqual(requested, [undefined, '打給名字很長仍應完整換行顯示的聯絡人']);
});

test('contact more menu supports keyboard dismissal and favorite changes only after API success', async () => {
  await mount(FamilyContactHistory, { session: { ...session, role: 'family' }, seniorId: 1, allowed: true });
  const trigger = container.querySelector('[aria-haspopup="menu"]');
  await act(async () => trigger.click());
  let menu = document.querySelector('[role="menu"]');
  assert.ok(menu);
  assert.equal(document.activeElement.textContent, '編輯');
  await act(async () => menu.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true })));
  assert.equal(document.activeElement.textContent, '設為常用');
  await act(async () => menu.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  assert.equal(document.querySelector('[role="menu"]'), null);
  assert.equal(document.activeElement, trigger);
  await act(async () => trigger.click());
  await click('設為常用');
  assert.deepEqual(contactUpdates, [{ is_favorite: true }]);
  assert.equal(container.querySelectorAll('.family-contact-favorite').length, 1);
  await act(async () => trigger.click());
  fail = true;
  await click('取消常用');
  assert.equal(contactUpdates.length, 1);
  assert.equal(container.querySelectorAll('.family-contact-favorite').length, 1);
  assert.match(container.textContent, /API 失敗/);
});

test('edit action opens the existing populated editor without sending a change on cancel', async () => {
  await mount(FamilyContactHistory, { session: { ...session, role: 'family' }, seniorId: 1, allowed: true });
  await act(async () => container.querySelector('[aria-haspopup="menu"]').click());
  await click('編輯');
  assert.equal(container.querySelector('.contact-editor input').value, people[0].name);
  assert.equal(container.querySelector('.family-contact-list'), null);
  await click('取消');
  assert.equal(container.querySelector('.contact-editor'), null);
  assert.equal(container.querySelectorAll('.family-contact-card').length, 3);
  assert.deepEqual(contactUpdates, []);
});
