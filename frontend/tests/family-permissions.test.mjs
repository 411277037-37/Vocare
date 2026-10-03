import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { default: AuthenticatedPage } = await import(await clientModuleUrl('../app/page.tsx'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));

const location = { id: 1, senior_id: 3, latitude: 23.45678, longitude: 121.23456, accuracy_m: 18, captured_at: '2026-09-16T01:02:03Z', received_at: '2026-09-16T01:03:00Z', source: 'network', client_event_id: 'test-location' };
const device = { id: 2, senior_id: 3, battery_percent: 37, is_charging: true, network_type: 'cellular', app_version: '2.3.4', captured_at: location.captured_at, received_at: location.received_at, client_event_id: 'test-device' };
let healthSettings, holdSettings, oldSettingsResponses;
let root, container, permissions, calls, empty, forbidden, held, release, accountId;
let bound = true, role = "senior", patchStatus = 200, getStatus = 200, membersFail = false, holdPatch = false, releasePatch;
function installFetch() {
  globalThis.fetch = async (url, options) => {
    calls.push({ url: String(url), options });
    if (url.endsWith('/auth/config')) return Response.json({ demo_mode: false });
    if (url.endsWith('/auth/me')) return Response.json({ account_id: accountId, profile_id: role === 'senior' ? 3 : 8, role, email: 'test@example.com', email_verified: true, is_demo: false });
    if (url.endsWith('/auth/logout')) return new Response(null, { status: 204 });
    if (url.endsWith('/auth/refresh') || url.endsWith('/auth/login')) return Response.json({ access_token: 'test' });
    if (url.endsWith('/seniors')) return Response.json([{ id: 3, name: '測試長者' }]);
    if (url.includes('/family-members?')) return membersFail ? new Response('{}', {status: 403}) : Response.json(bound ? [{ id: 8, name: '測試家屬' }] : []);
    if (url.includes('/family-links/')) {
      if (options?.method === 'PATCH') {
        if (holdPatch) await new Promise(resolve => { releasePatch = resolve; });
        if (patchStatus !== 200) return Response.json({error: {message: 'API PostgreSQL Token private-response-payload traceback'}}, {status: patchStatus});
        permissions = {...permissions, ...JSON.parse(options.body)};
      }
      if (options?.method !== 'PATCH' && getStatus !== 200) return Response.json({error: {message: 'FamilyLink HTTP 403 private-response-payload'}}, {status: getStatus});
      const snapshot = {...permissions};
      if (held && options?.method !== 'PATCH') await new Promise(resolve => release.push(resolve));
      return Response.json(snapshot);
    }
    if (/locations\?|device-status/.test(url)) {
      if (held) await new Promise(resolve => release.push(resolve));
      if (forbidden) return Response.json({ error: { message: '長者尚未授權' } }, { status: 403 });
      return Response.json(url.includes('/locations?') ? (empty ? [] : [location]) : (empty ? null : device));
    }
    if (/daily-summary|weekly-trend/.test(url)) return Response.json(null);
    if (url.endsWith('/settings')) {
      if (options?.method === 'PATCH') healthSettings = {...healthSettings, ...JSON.parse(options.body)};
      const snapshot = {...healthSettings};
      if (holdSettings && options?.method !== 'PATCH') await new Promise(resolve => oldSettingsResponses.push(resolve));
      return Response.json(snapshot);
    }
    return Response.json([]);
  };
}
async function mount(expand = true) {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  await click('設定與隱私');
  await click('家屬分享授權');
  if (expand) for (const button of container.querySelectorAll('.permission-group-toggle')) await act(async () => button.click());
}
async function click(label) {
  const button = [...container.querySelectorAll('button')].find(b => b.getAttribute('aria-label') === label || b.textContent.includes(label));
  assert.ok(button, label); await act(async () => button.click());
}
const switches = () => [...container.querySelectorAll('[data-family-permissions] button[aria-pressed]')];
async function refresh() { await act(async () => window.dispatchEvent(new window.Event('focus'))); }
const patches = () => calls.filter(c => c.options?.method === 'PATCH');
test.beforeEach(async () => {
  healthSettings = {height_cm: 170, weight_kg: 50, camera_enabled: false, microphone_enabled: false, updated_at: '2026-09-21T00:00:00Z'};
  holdSettings = false; oldSettingsResponses = [];
  accountId = 7; bound = true; role = "senior"; patchStatus = 200; getStatus = 200; membersFail = false; holdPatch = false; releasePatch = undefined;
  window.happyDOM.setURL('http://localhost:5173/');
  permissions = {};
  calls = []; empty = false; forbidden = false; held = false; release = [];
  installFetch(); await auth.loginAccount('test@example.com', 'test-password'); calls = []; container = document.createElement('div'); document.body.append(container); root = createRoot(container);
});
test.afterEach(async () => { await act(async () => root.unmount()); container.remove(); await window.happyDOM.abort(); });
test('unbound senior sees explicit message instead of nine disabled switches', async () => {
  bound = false; await mount();
  assert.match(container.textContent, /目前還沒有已連結的家屬/);
  assert.equal(calls.filter(c => c.url.includes('/family-links/')).length, 0);
});

test('bound senior can save all nine permissions with correct identity, body and token', async () => {
  await mount();
  assert.equal(switches().length, 9);
  const fields = ['can_view_health', 'can_view_schedule', 'can_view_life_status', 'can_view_daily_summary', 'can_view_safety_status', 'can_receive_alerts', 'can_view_device', 'can_view_location', 'can_use_messages'];
  assert.ok(calls.some(c => c.url.endsWith('/family-members?senior_id=3')));
  assert.ok(calls.some(c => c.url.endsWith('/family-links/3/8')));
  for (let i = 0; i < fields.length; i++) {
    assert.equal(switches()[i].disabled, false);
    await act(async () => switches()[i].click());
    const request = patches().at(-1);
    assert.equal(request.url, '/api/v1/family-links/3/8');
    assert.deepEqual(JSON.parse(request.options.body), {[fields[i]]: true});
    assert.equal(request.options.headers.Authorization, 'Bearer test');
    assert.equal(switches()[i].getAttribute('aria-pressed'), 'true');
    await refresh();
    assert.equal(switches()[i].getAttribute('aria-pressed'), 'true');
  }
  assert.equal(patches().length, 9);
});
for (const status of [403, 404]) test(`PATCH ${status} preserves state and displays error`, async () => {
  permissions.can_view_health = true; await mount(); patchStatus = status;
  await act(async () => switches()[0].click());
  assert.equal(switches()[0].getAttribute('aria-pressed'), 'true');
  assert.match(container.querySelector('[role="alert"]').textContent, /分享設定沒有變更，請稍後再試/);
  assert.doesNotMatch(container.textContent, /private-response-payload|PostgreSQL|Token|traceback|API/);
});
test('PATCH 401 uses existing session refresh then safely expires protected UI', async () => {
  await mount(); patchStatus = 401;
  await act(async () => switches()[0].click());
  assert.match(container.textContent, /登入 VoCare/);
  assert.equal(container.querySelector('[data-family-permissions]'), null);
});
test('family UI remains read only', async () => {
  role = 'family'; await act(async () => root.render(createElement(AuthenticatedPage)));
  assert.ok(container.querySelector('.family-portal'));
  assert.match(container.textContent, /家屬照護中心/);
  await click('授權與紀錄');
  assert.equal(switches().length, 0); assert.equal(patches().length, 0);
});
test('failed family list is not confused with an empty binding', async () => {
  membersFail = true; await act(async () => root.render(createElement(AuthenticatedPage)));
  assert.match(container.textContent, /家屬綁定讀取失敗/);
  assert.doesNotMatch(container.textContent, /目前還沒有已連結的家屬/);
});
for (const status of [403, 404]) test(`link GET ${status} is visibly explained`, async () => {
  getStatus = status; await mount();
  assert.equal(switches().length, 0); assert.match(container.textContent, /暫時無法取得分享設定，請稍後再試/);
  assert.doesNotMatch(container.textContent, /FamilyLink|HTTP 403|private-response-payload/);
});
test('pre-write slow GET cannot overwrite successful PATCH and polling pauses until save completes', async () => {
  await mount(); held = true; await refresh(); assert.equal(release.length, 1);
  holdPatch = true;
  await act(async () => switches()[0].click());
  assert.equal(switches()[0].getAttribute('aria-pressed'), 'false');
  assert.doesNotMatch(container.textContent, /分享設定已儲存/);
  assert.ok(switches().every(b => b.disabled));
  const count = calls.length; await refresh(); assert.equal(calls.length, count);
  await act(async () => releasePatch());
  assert.match(container.textContent, /分享設定已儲存/);
  assert.equal(switches()[0].getAttribute('aria-pressed'), 'true');
  await act(async () => release.forEach(resolve => resolve()));
  assert.equal(switches()[0].getAttribute('aria-pressed'), 'true');
  held = false; await refresh(); assert.equal(switches()[0].getAttribute('aria-pressed'), 'true');
});

test('settings categories isolate personal, sensors and family content across closing', async () => {
  bound = false; await mount(); await click('關閉');
  await click('個人與介面');
  let dialog = container.querySelector('[role="dialog"]');
  assert.doesNotMatch(dialog.textContent, /目前還沒有已連結的家屬|相機感測|麥克風感測|健康與用藥/);
  assert.match(dialog.textContent, /個人與介面/);
  await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  assert.equal(container.querySelector('[role="dialog"]'), null);
  await click('感測與資料'); dialog = container.querySelector('[role="dialog"]');
  assert.match(dialog.textContent, /相機感測/); assert.match(dialog.textContent, /麥克風感測/); assert.match(dialog.textContent, /家屬查看紀錄/);
  assert.doesNotMatch(dialog.textContent, /目前還沒有已連結的家屬|健康與用藥|個人與介面/);
  await click('關閉'); await click('家屬分享授權'); dialog = container.querySelector('[role="dialog"]');
  assert.match(dialog.textContent, /目前還沒有已連結的家屬/);
  assert.doesNotMatch(dialog.textContent, /相機感測|麥克風感測|個人與介面/);
  await click('前往帳號與登入');
  assert.equal(container.querySelector('[role="dialog"]'), null);
  const account = container.querySelector('.account-menu');
  assert.equal(account.open, true); assert.equal(account.querySelector('details').open, true);
  assert.ok(document.activeElement === account.querySelector('details').querySelector('summary'), 'invitation summary receives focus');
});

test('permission groups start collapsed, expose unique controls and count shares', async () => {
  permissions = {can_view_health: true, can_view_daily_summary: true, can_view_location: true, can_use_messages: true};
  await mount(false);
  const groups = [...container.querySelectorAll('.permission-group-toggle')];
  assert.equal(groups.length, 3); assert.equal(switches().length, 0);
  for (const [i, text] of ['日常照護已分享 2／4 項', '安全與裝置已分享 1／4 項', '聯絡互動已分享 1／1 項'].entries()) {
    assert.ok(groups[i].textContent.includes(text));
    assert.equal(groups[i].getAttribute('aria-expanded'), 'false');
    assert.ok(document.getElementById(groups[i].getAttribute('aria-controls')).hidden);
    await act(async () => groups[i].click());
    assert.equal(groups[i].getAttribute('aria-expanded'), 'true');
  }
  assert.equal(switches().length, 9);
  assert.equal(new Set(switches().map(b => b.querySelector('strong').textContent)).size, 9);
  await act(async () => switches()[0].click());
  assert.match(groups[0].textContent, /已分享 1／4 項/);
  await act(async () => groups[0].click());
  assert.equal(groups[0].getAttribute('aria-expanded'), 'false');
  await click('關閉'); await click('家屬分享授權');
  assert.ok([...container.querySelectorAll('.permission-group-toggle')].every(b => b.getAttribute('aria-expanded') === 'false'));
});

test('senior home retains two named actions without duplicate labels; settings remain in more features', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  const home = container.querySelector('[aria-label="主要操作"]');
  assert.deepEqual([...home.querySelectorAll('button')].map(b => b.getAttribute('aria-label')), ['更多功能', '打電話']);
  assert.equal(home.querySelectorAll('span').length, 0);
  assert.equal(container.querySelectorAll('.account-menu > summary').length, 1);
  assert.equal(container.querySelector('.family-entry'), null);
  assert.doesNotMatch(container.querySelector('.companion-screen').textContent, /家屬端|查看照護摘要/);
  assert.doesNotMatch(container.querySelector('.companion-screen').textContent, /設定與隱私/);
  await click('打電話'); assert.ok(container.querySelector('[role="dialog"]'));
  await click('關閉通話視窗'); await click('更多功能');
  await click('設定與隱私');
  assert.ok([...container.querySelectorAll('.section-card strong')].some(e => e.textContent === '個人與介面'));
  await click('返回陪伴畫面'); await click('更多功能');
  const groups = [...container.querySelectorAll('.senior-function-group')];
  assert.deepEqual(groups.map(g => g.querySelector('h2').textContent), ['今日照護', '安全與關心', '聯絡家人', '其他功能']);
  const expected = [['查看全部', '用藥設定', '提醒設定'], ['我很平安', '查看平安與風險紀錄'], ['家人留言', '聯絡家屬'], ['跟 VoCare 說']];
  for (const [i, names] of expected.entries()) for (const name of names) {
    assert.equal([...groups[i].querySelectorAll('button')].filter(b => b.textContent.includes(name)).length, 1, name);
    assert.equal(groups.flatMap(g => [...g.querySelectorAll('button')]).filter(b => b.textContent.includes(name)).length, 1, name);
  }
  for (const group of groups) assert.equal(group.getAttribute('aria-labelledby'), group.querySelector('h2').id);
  assert.equal(groups[0].querySelector('.status-card.mint'), null);
  await click('提醒設定'); assert.ok(container.querySelector('[role="dialog"]').textContent.includes('新增行程'));
});

test('senior settings use plain copy and nine explanations match actual PATCH keys', async () => {
  await mount();
  const expected = [
    ['can_view_health', '健康與用藥', '讓家屬查看用藥和健康紀錄'],
    ['can_view_schedule', '行程與提醒', '讓家屬查看行程、提醒及完成情況'],
    ['can_view_life_status', '每日生活回報', '讓家屬查看飲水、飲食、睡眠與身體狀況'],
    ['can_view_daily_summary', '照護總覽', '讓家屬查看每日照護摘要'],
    ['can_view_safety_status', '平安狀態', '讓家屬查看平安回報與安全確認'],
    ['can_receive_alerts', '警報與求助通知', '發生求助或警報時通知家屬'],
    ['can_view_device', '裝置狀態', '讓家屬查看裝置的電量、充電與網路狀態'],
    ['can_view_location', '位置資料', '讓家屬查看你分享的位置與定位時間'],
    ['can_use_messages', '留言與聯絡', '讓你和家屬互相留言及聯絡'],
  ];
  for (const [i, [key, name, copy]] of expected.entries()) {
    assert.equal(switches()[i].querySelector('strong').textContent, name);
    assert.equal(switches()[i].querySelector('small').textContent, copy + '・已關閉');
    await act(async () => switches()[i].click());
    assert.deepEqual(JSON.parse(patches().at(-1).options.body), {[key]: true});
  }
  const technical = /PostgreSQL|FamilyLink|Token|API|同步序號|擷取時間|裝置回報|存取紀錄|private-response-payload/;
  assert.doesNotMatch(container.textContent, technical);
  for (const name of ['個人與介面', '感測與資料']) {
    await click('關閉'); await click(name);
    assert.doesNotMatch(container.textContent, technical);
  }
  await click('關閉'); await click('今日總覽'); await click('用藥設定');
  assert.doesNotMatch(container.textContent, technical);
  assert.match(container.querySelector('[role="dialog"]').textContent, /依已設定的時間提醒你服藥/);
});

test('slow pre-save settings GET cannot replace the newly saved weight', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能'); await click('設定與隱私'); await click('個人與介面');
  const form = () => container.querySelector('.health-settings-form');
  assert.equal(form().querySelectorAll('input')[1].value, '50');
  holdSettings = true; await refresh(); assert.ok(oldSettingsResponses.length > 0);
  await act(async () => {
    const field = form().querySelectorAll('input')[1];
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(field, '65');
    field.dispatchEvent(new window.Event('input', {bubbles:true}));
  });
  await act(async () => form().dispatchEvent(new window.Event('submit', {bubbles:true,cancelable:true})));
  assert.equal(healthSettings.weight_kg, 65);
  const request = patches().find(call => call.url.endsWith('/seniors/3/settings'));
  assert.ok(request); assert.deepEqual(JSON.parse(request.options.body), {height_cm:170,weight_kg:65,water_cup_ml:200});
  assert.match(request.options.headers.Authorization, /^Bearer /);
  await act(async () => { holdSettings = false; oldSettingsResponses.forEach(resolve => resolve()); });
  // Remount the form to assert the parent state, not only its protected local draft.
  await act(async () => window.dispatchEvent(new window.KeyboardEvent('keydown', {key:'Escape',bubbles:true})));
  await click('個人與介面');
  assert.equal(form().querySelectorAll('input')[1].value, '65');
});


test('senior sidebar omits retired entries, preserves navigation order and custom water access', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  const nav = () => [...container.querySelectorAll('.sidebar nav > button')];
  assert.deepEqual(nav().map(b => b.getAttribute('aria-label')), ['今日總覽', '行程與提醒', '家人聯絡', '安全與求助', '設定與隱私']);
  assert.equal(nav().filter(b => b.classList.contains('active')).length, 1);
  assert.equal(nav()[0].classList.contains('active'), true);
  assert.ok(container.querySelector('[aria-label="今日照護圖形摘要"]'));
  for (const b of nav()) {
    assert.equal(b.disabled, false); assert.equal(b.tabIndex, 0);
    b.focus(); assert.equal(document.activeElement, b);
  }
  await click('行程與提醒');
  assert.equal(nav()[1].classList.contains('active'), true);
  await click('日常生活提醒');
  assert.ok(container.querySelector('[role="dialog"] input[aria-describedby="water-help water-message"]'));
  await click('關閉'); await click('今日總覽');
  assert.equal(nav()[0].classList.contains('active'), true);
  assert.ok(container.querySelector('[aria-label="今日照護圖形摘要"]'));
});

test('retired health and companion states resolve to overview without deleting old tools', async () => {
  const source = await readFile(new URL('../app/page.tsx', import.meta.url), 'utf8');
  assert.match(source, /const visibleSection = section === "health" \|\| section === "companion" \? "overview" : section;/);
  assert.match(source, /className=\{activeNavSection === id \? "active" : ""\}/);
  assert.match(source, /visibleSection === "overview" \? renderOverview\(\) : renderSectionPage\(visibleSection\)/);
  assert.match(source, /case "health": return/);
  assert.match(source, /case "companion": return/);
  for (const title of ["陪 VoCare 聊聊天", "互動遊戲與活動", "個人記憶"]) assert.ok(source.includes(`title: "${title}"`));
  assert.match(source, /case "life":/);
  assert.match(source, /id: "life", title: "日常生活提醒"/);
});

test('device settings reuse all original tools and return with settings active', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能'); await click('設定與隱私');
  assert.equal(container.querySelector('.sidebar nav [aria-label="機器人與裝置"]'), null);
  await click('機器人與裝置');
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'),'設定與隱私');
  assert.deepEqual([...container.querySelectorAll('.section-card strong')].map(e=>e.textContent),['裝置狀態','移動與視野','離線與同步']);
  for(const label of ['裝置狀態','移動與視野','離線與同步']) {
    await click(label);
    const dialog=container.querySelector('[role="dialog"]');
    for(const content of ['Android 手機','移動底盤','網路','視野','安全優先']) assert.ok(dialog.textContent.includes(content));
    await click('關閉');
  }
  await click('返回設定與隱私');
  assert.equal(container.querySelector('.section-hero h1').textContent,'設定與隱私');
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'),'設定與隱私');
  await click('感測與資料');
  assert.match(container.querySelector('[role="dialog"]').textContent,/相機/);
  assert.match(container.querySelector('[role="dialog"]').textContent,/麥克風/);
});

test('overview hides companion preview while return retains the real home controls', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能');
  assert.ok(container.querySelector('.dashboard-shell'));
  assert.doesNotMatch(container.querySelector('.sidebar nav').textContent, /陪伴與活動/);
  assert.doesNotMatch(container.querySelector('.content-inner').textContent, /陪伴活動|聊天、放鬆與短問答/);
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'), '今日總覽');
  const back = [...container.querySelectorAll('.sidebar-footer button')].find(b => b.textContent === '返回陪伴畫面');
  assert.ok(back); assert.ok(back.querySelector('svg')); assert.equal(back.tabIndex, 0);
  back.focus(); assert.equal(document.activeElement, back);
  await act(async () => back.click());
  assert.ok(container.querySelector('.companion-screen'));
  assert.match(container.querySelector('.companion-screen').textContent, /隨時跟我說話/);
  assert.ok(container.querySelector('button[aria-label="打電話"]'));
  assert.match(container.querySelector('.face-help-button').textContent, /我需要幫助/);
  await click('更多功能');
  assert.ok(container.querySelector('.dashboard-shell'));
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'), '今日總覽');
});


test('family contact retains real reply and medication tools without misleading entrances', async () => {
  permissions.can_use_messages = true;
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    if (String(url).includes('/messages') && (!options?.method || options.method === 'GET')) return Response.json([{id:1,sender_role:'family',content:'合成家人留言',created_at:'2026-10-01T00:00:00Z'}]);
    return originalFetch(url, options);
  };
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await click('更多功能'); await click('家人聯絡');
  assert.equal(container.querySelector('.section-hero h1').textContent, '家人聯絡');
  assert.equal(container.querySelector('.sidebar nav .active').getAttribute('aria-label'), '家人聯絡');
  assert.deepEqual([...container.querySelectorAll('.section-card strong')].map(e => e.textContent), ['家人留言', '用藥協作']);
  assert.doesNotMatch(container.textContent, /前往家屬端|1 則未讀/);
  assert.equal(container.querySelector('.sidebar nav i'), null);
  await click('家人留言');
  const dialog = container.querySelector('[role="dialog"]');
  assert.match(dialog.textContent, /合成家人留言/);
  assert.doesNotMatch(dialog.textContent, /語音回覆|直接打電話|Demo/);
  await click('文字回覆：我很好，妳放心。');
  const sent = calls.find(c => c.url.endsWith('/messages') && c.options?.method === 'POST');
  assert.ok(sent);
  assert.deepEqual(JSON.parse(sent.options.body), {senior_id:3,family_member_id:8,sender_role:'senior',content:'我很好，妳放心。'});
  assert.equal(sent.options.headers.Authorization, 'Bearer test');
  await click('管理'); assert.ok(container.querySelector('[data-family-permissions]'));
  await click('關閉'); await click('用藥協作');
  assert.match(container.querySelector('[role="dialog"]').textContent, /有效用藥計畫/);
});
