import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { default: Page } = await import(await clientModuleUrl('../app/page.tsx'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));
const { vocareApi } = await import(await clientModuleUrl('../app/vocare-api.ts'));
let root, container, plans, calls, allowed, patchStatus, getStatus, held, release, role, accountId;
let scanResult, scanReply, createReply;
const scanned = () => ({ usable: true, requires_confirmation: true, warnings: [], medications: [{ name: '合成辨識用藥', dosage: '測試劑量', instruction: null, schedule_text: null, reminder_times: [], confidence: 0.6 }] });
globalThis.createImageBitmap = async () => ({ width: 10, height: 10, close() {} });
window.HTMLCanvasElement.prototype.getContext = () => ({ drawImage() {} });
window.HTMLCanvasElement.prototype.toDataURL = () => 'data:image/jpeg;base64,' + 'A'.repeat(100);

const fixture = () => ({ id: 5, senior_id: 3, name: '合成測試用藥', dosage: '測試劑量', instruction: '合成說明', reminder_times: ['08:00', '23:59'], active: true, created_at: '2026-01-01T00:00:00Z' });
function installFetch() {
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input); calls.push({ url, options });
    if (url.endsWith('/medications/analyze-image')) return scanReply ? scanReply() : Response.json(scanResult);
    if (url.endsWith('/medications') && options.method === 'POST') {
      const body = JSON.parse(options.body);
      if (createReply) { const response = await createReply(body); if (response) return response; }
      const created = { ...fixture(), ...body, id: 10 + plans.length };
      plans.push(created); return Response.json(created, { status: 201 });
    }
    if (url.endsWith('/auth/config')) return Response.json({ demo_mode: false });
    if (/\/auth\/(login|refresh)$/.test(url)) return Response.json({ access_token: 'test' });
    if (url.endsWith('/auth/me')) return Response.json({ account_id: accountId, profile_id: role === 'family' ? 8 : 3, role, email: 'test@example.com', name: role === 'family' ? '測試家屬' : '測試長者', email_verified: true });
    if (url.endsWith('/auth/logout')) return new Response(null, { status: 204 });
    if (url.endsWith('/seniors')) return Response.json([{ id: 3, name: '測試長者' }]);
    if (url.includes('/family-members?')) return Response.json([{ id: 8, name: '測試家屬' }]);
    if (url.includes('/family-links/')) return Response.json({ can_view_health: allowed });
    if (url.endsWith('/medications') && options.method !== 'POST') {
      const snapshot = structuredClone(plans.filter(p => p.active));
      if (held) await new Promise(resolve => release.push(resolve));
      return getStatus === 200 ? Response.json(snapshot) : Response.json({ error: { message: 'private-response' } }, { status: getStatus });
    }
    if (url.endsWith('/medications/5')) {
      if (patchStatus !== 200) return Response.json({ error: { message: 'private-response' } }, { status: patchStatus });
      plans[0] = { ...plans[0], ...JSON.parse(options.body) };
      return Response.json(plans[0]);
    }
    if (url.includes('/conversation-health?')) return Response.json({ days: 30, total: 0, entries: [] });
    if (/daily-summary|weekly-trend/.test(url)) return Response.json(null);
    return Response.json([]);
  };
}
async function click(name) {
  const button = [...container.querySelectorAll('button')].find(b => b.getAttribute('aria-label') === name || b.textContent === name);
  assert.ok(button, name); await act(async () => button.click());
}
async function mount() {
  await act(async () => root.render(createElement(Page)));
  if (role === 'family') await click('健康與用藥');
  else {
    await click('更多功能');
    await click('行程與提醒');
    assert.ok(container.querySelector('.schedule-medication-card'));
  }
}
async function input(label, value) {
  if (label === '提醒時間') {
    const card = container.querySelector('.medication-draft');
    const values = value.split(/[，,\s]+/);
    while (card.querySelectorAll('.medication-time-input').length > values.length) {
      await act(async () => [...card.querySelectorAll('.medication-remove-time')].at(-1).click());
    }
    while (card.querySelectorAll('.medication-time-input').length < values.length) {
      await act(async () => [...card.querySelectorAll('button')].find(b => b.textContent === '新增時間').click());
    }
    for (const [index, time] of values.entries()) {
      const field = card.querySelectorAll('.medication-time-input')[index];
      await act(async () => {
        Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(field, time);
        field.dispatchEvent(new window.Event('input', { bubbles: true }));
      });
    }
    return;
  }
  const labelElement = [...container.querySelectorAll('label')].find(l => l.textContent.startsWith(label));
  const field = labelElement?.querySelector('input, textarea') ?? document.getElementById(labelElement?.htmlFor);
  assert.ok(field, label);
  await act(async () => {
    const prototype = field.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(prototype, 'value').set.call(field, value);
    field.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
}
const refresh = () => act(async () => window.dispatchEvent(new window.Event('focus')));
test.beforeEach(async () => {
  scanResult = scanned(); scanReply = createReply = null;
  accountId = 7; role = 'family'; plans = [fixture()]; calls = []; allowed = true; patchStatus = getStatus = 200; held = false; release = [];
  window.happyDOM.setURL('http://localhost:5173/'); installFetch();
  await auth.loginAccount('test@example.com', 'test-password');
  container = document.createElement('div'); document.body.append(container); root = createRoot(container);
});
test.afterEach(async () => { await act(async () => root.unmount()); container.remove(); await window.happyDOM.abort(); });
test('API exposes PATCH and effective plans are independent of empty daily schedule', async () => {
  assert.equal(typeof vocareApi.updateMedication, 'function'); await mount();
  assert.equal(container.querySelectorAll('.medication-plans article').length, 1);
  assert.match(container.querySelector('.medication-plans').textContent, /08:00、23:59/);
  assert.ok(calls.some(c => c.url.endsWith('/seniors/3/medications')));
});
test('authorized family edits through PATCH, reloads persisted fields and times', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥');
  await input('藥品名稱', '已更新測試用藥'); await input('每次劑量', '新測試劑量'); await input('提醒時間', '09:00, 21:00');
  await click('儲存變更');
  const patch = calls.find(c => c.options.method === 'PATCH');
  assert.ok(patch.url.endsWith('/medications/5'));
  assert.equal(patch.options.headers.Authorization, 'Bearer test');
  assert.deepEqual(JSON.parse(patch.options.body), { name: '已更新測試用藥', dosage: '新測試劑量', instruction: '合成說明', reminder_times: ['09:00', '21:00'] });
  await refresh(); assert.match(container.querySelector('.medication-plans').textContent, /已更新測試用藥/);
  assert.match(container.textContent, /用藥計畫已更新/);
});
test('failed PATCH preserves form and does not show false success or upstream content', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥'); patchStatus = 500;
  await input('藥品名稱', '保留的輸入'); await click('儲存變更');
  assert.ok([...container.querySelectorAll('input')].some(i => i.value === '保留的輸入'));
  assert.match(container.querySelector('[role="alert"]').textContent, /暫時無法確認/);
  assert.doesNotMatch(container.textContent, /private-response|用藥計畫已更新/);
});
test('deactivation requires confirmation and removes only active display after PATCH', async () => {
  await mount(); await click('停用用藥計畫：合成測試用藥');
  assert.match(container.querySelector('[role="dialog"]').textContent, /過去已服用、略過與漏服紀錄會保留/);
  assert.equal(calls.filter(c => c.options.method === 'PATCH').length, 0);
  await click('取消'); assert.equal(plans[0].active, true);
  await click('停用用藥計畫：合成測試用藥'); await click('確認停用');
  assert.equal(plans[0].active, false); assert.equal(plans.length, 1);
  assert.deepEqual(JSON.parse(calls.find(c => c.options.method === 'PATCH').options.body), { active: false });
  assert.match(container.querySelector('.medication-plans').textContent, /目前沒有有效用藥計畫/);
});
test('revocation clears plans and an open editor; unauthorized family does not request plans', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥'); allowed = false; calls = [];
  await refresh();
  assert.equal(container.querySelectorAll('.medication-plans article').length, 0);
  assert.match(container.querySelector('.medication-plans').textContent, /未獲授權管理用藥計畫/);
  assert.equal(container.querySelector('[role="dialog"]'), null);
  assert.doesNotMatch(container.textContent, /合成測試用藥/);
  assert.equal(calls.filter(c => c.url.endsWith('/medications')).length, 0);
});
test('failed plan GET clears prior sensitive data', async () => {
  await mount(); getStatus = 403; await refresh();
  assert.equal(container.querySelectorAll('.medication-plans article').length, 0);
  assert.doesNotMatch(container.textContent, /合成測試用藥/);
});
test('slow pre-edit GET cannot restore an old plan after successful PATCH', async () => {
  await mount(); held = true; await refresh();
  await click('編輯用藥計畫：合成測試用藥'); held = false;
  await input('藥品名稱', '最新計畫'); await click('儲存變更');
  await act(async () => release.splice(0).forEach(resolve => resolve()));
  assert.match(container.querySelector('.medication-plans').textContent, /最新計畫/);
  assert.doesNotMatch(container.querySelector('.medication-plans').textContent, /合成測試用藥/);
});
test('senior sees the same unique plans even before any dose is due', async () => {
  role = 'senior'; await auth.loginAccount('test@example.com', 'test-password'); await mount();
  assert.equal(container.querySelectorAll('.medication-plans article').length, 1);
  await click('編輯用藥計畫：合成測試用藥');
  assert.equal(container.querySelector('[role="dialog"]').getAttribute('aria-label'), '編輯用藥計畫');
  await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  assert.equal(container.querySelector('[role="dialog"]'), null);
  assert.equal(calls.filter(c => c.options.method === 'PATCH').length, 0);
});
test('logout clears active plan data and editor', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥');
  await act(async () => auth.logoutAccount());
  assert.doesNotMatch(container.textContent, /合成測試用藥/);
  assert.equal(container.querySelector('.medication-plans'), null);
});
test('invalid reminder time is rejected before PATCH and form is retained', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥');
  await input('提醒時間', '25:00'); await click('儲存變更');
  assert.equal(calls.filter(c => c.options.method === 'PATCH').length, 0);
  assert.ok([...container.querySelectorAll('input')].some(i => i.value === '25:00'));
});

test('account switch discards the previous account plans and draft', async () => {
  await mount(); await click('編輯用藥計畫：合成測試用藥');
  accountId = 99; plans = [];
  await act(async () => auth.loginAccount('other@example.com', 'test-password'));
  assert.doesNotMatch(container.textContent, /合成測試用藥/);
  assert.equal(container.querySelector('[aria-label="編輯用藥計畫"]'), null);
});

async function selectPhoto() {
  const picker = container.querySelector('input[type="file"]');
  assert.ok(picker);
  Object.defineProperty(picker, 'files', { configurable: true, value: [new window.File(['synthetic'], 'synthetic.png', { type: 'image/png' })] });
  await act(async () => picker.dispatchEvent(new window.Event('change', { bubbles: true })));
}
async function openScan() {
  await mount(); await click('新增用藥');
  const scan = [...container.querySelectorAll('button')].find(b => b.textContent.includes('拍藥袋辨識'));
  await act(async () => scan.click()); await selectPhoto(); await click('開始 AI 辨識');
}
const creations = () => calls.filter(c => c.url.endsWith('/medications') && c.options.method === 'POST');
test('scan enters explicit review without creating; corrected fields and unique times are submitted', async () => {
  await openScan(); assert.match(container.textContent, /確認辨識結果/); assert.equal(creations().length, 0);
  await input('藥品名稱', '修正的合成名稱'); await input('提醒時間', '21:00,08:00,08:00');
  await click('確認並建立提醒');
  const payload = JSON.parse(creations()[0].options.body);
  assert.equal(payload.name, '修正的合成名稱'); assert.deepEqual(payload.reminder_times, ['08:00', '21:00']);
  assert.match(container.textContent, /用藥資訊已確認並建立提醒/);
});
test('scan required field errors are associated with fields and block creation', async () => {
  scanResult.medications[0].name = ''; await openScan(); await click('確認並建立提醒');
  assert.equal(creations().length, 0);
  for (const field of container.querySelectorAll('[aria-invalid="true"]')) assert.ok(document.getElementById(field.getAttribute('aria-describedby')));
  await input('藥品名稱', '合成'); await input('提醒時間', '25:00'); await click('確認並建立提醒'); assert.equal(creations().length, 0);
});
test('cancel clears image and review, sends no create and reopening is empty', async () => {
  await openScan(); await click('取消'); assert.equal(creations().length, 0);
  assert.equal(container.querySelector('img[alt="待辨識的藥袋照片"]'), null);
  await click('新增用藥'); assert.doesNotMatch(container.querySelector('[role="dialog"]').textContent, /確認辨識結果|合成辨識用藥/);
});
test('creation duplicate click is locked while pending', async () => {
  await openScan(); await input('提醒時間', '08:00'); let finish;
  createReply = () => new Promise(resolve => { finish = resolve; });
  await click('確認並建立提醒');
  const saving = [...container.querySelectorAll('button')].find(b => b.textContent === '正在建立…');
  await act(async () => { saving.click(); saving.click(); }); assert.equal(creations().length, 1);
  await act(async () => finish(null)); assert.equal(creations().length, 1);
});
test('partial creation failure preserves corrections and retry does not recreate successful items', async () => {
  scanResult.medications.push({ ...scanResult.medications[0], name: '第二筆合成', reminder_times: ['09:00'] });
  await openScan(); await input('提醒時間', '08:00');
  createReply = body => body.name === '第二筆合成' ? Response.json({}, { status: 422 }) : null;
  await click('確認並建立提醒'); assert.equal(creations().length, 2);
  assert.match(container.textContent, /這筆已建立提醒/); assert.match(container.textContent, /這筆尚未確認/);
  createReply = null; await click('確認並建立提醒');
  assert.equal(creations().length, 3); assert.equal(JSON.parse(creations()[2].options.body).name, '第二筆合成');
});
test('failed reanalysis retains edited review with safe error and no raw provider content', async () => {
  await openScan(); await input('藥品名稱', '保留修正');
  scanReply = () => Response.json({ detail: 'private-provider-response' }, { status: 503 });
  await selectPhoto(); await click('重新辨識');
  assert.ok([...container.querySelectorAll('input')].some(i => i.value === '保留修正'));
  assert.match(container.textContent, /原有確認內容仍保留/); assert.doesNotMatch(container.textContent, /private-provider-response/);
});
test('older scan response cannot overwrite newer image result', async () => {
  await openScan(); let finish;
  scanReply = () => new Promise(resolve => { finish = resolve; }); await click('重新辨識');
  await selectPhoto(); scanReply = null; scanResult.medications[0].name = '新的合成結果'; await click('重新辨識');
  await act(async () => finish(Response.json(scanned())));
  assert.ok([...container.querySelectorAll('input')].some(i => i.value === '新的合成結果'));
});
test('revocation clears review and preview and invalidates pending scan', async () => {
  await openScan(); let finish;
  scanReply = () => new Promise(resolve => { finish = resolve; }); await click('重新辨識'); allowed = false; await refresh();
  await act(async () => finish(Response.json(scanned())));
  assert.equal(container.querySelector('img[alt="待辨識的藥袋照片"]'), null); assert.doesNotMatch(container.textContent, /合成辨識用藥/);
  assert.equal(creations().length, 0);
});
for (const action of ['logout', 'switch']) test(`scan review is cleared on ${action}`, async () => {
  await openScan();
  await act(async () => { if (action === 'logout') return auth.logoutAccount(); accountId = 99; return auth.loginAccount('other@example.com', 'test-password'); });
  assert.equal(container.querySelector('img[alt="待辨識的藥袋照片"]'), null); assert.doesNotMatch(container.textContent, /合成辨識用藥/);
});

test('uncertain network outcome cannot blindly create a duplicate on retry', async () => {
  await openScan(); await input('提醒時間', '08:00');
  createReply = () => { throw new TypeError('private-network-detail'); };
  await click('確認並建立提醒'); await click('確認並建立提醒');
  assert.equal(creations().length, 1);
  assert.match(container.textContent, /已停止重送/); assert.doesNotMatch(container.textContent, /private-network-detail/);
});
test('double scan click invokes recognition only once', async () => {
  await openScan(); let finish;
  scanReply = () => new Promise(resolve => { finish = resolve; });
  const button = [...container.querySelectorAll('button')].find(b => b.textContent === '重新辨識');
  await act(async () => { button.click(); button.click(); });
  assert.equal(calls.filter(c => c.url.endsWith('/analyze-image')).length, 2);
  await act(async () => finish(Response.json(scanned())));
});
test('missing confidence is not fabricated; unusable rescan keeps existing edits', async () => {
  delete scanResult.medications[0].confidence; await openScan();
  assert.doesNotMatch(container.textContent, /AI 辨識信心/);
  await input('藥品名稱', '保留內容'); scanResult = { ...scanned(), usable: false, medications: [] };
  await click('重新辨識');
  assert.ok([...container.querySelectorAll('input')].some(i => i.value === '保留內容'));
  assert.match(container.textContent, /照片資訊不足/);
});

async function openManual() {
  await mount(); await click('新增用藥');
  const manual = [...container.querySelectorAll('button')].find(b => b.textContent.includes('自己輸入'));
  await act(async () => manual.click());
}
test('manual cards add and remove independently, retain corrections and submit selected meal instructions', async () => {
  await openManual();
  await input('藥品名稱', '第一筆合成用藥'); await input('每次劑量', '合成劑量');
  const meal = container.querySelector('input[type="radio"][value="飯後"]');
  await act(async () => meal.click());
  await input('注意事項', '合成備註');
  await click('新增其他用藥');
  assert.equal(container.querySelectorAll('.medication-draft').length, 2);
  await click('移除第 2 筆用藥');
  assert.equal(container.querySelectorAll('.medication-draft').length, 1);
  assert.equal(container.querySelector('input[type="radio"][value="飯後"]').checked, true);
  await click('確認並建立提醒');
  assert.equal(creations().length, 1);
  assert.deepEqual(JSON.parse(creations()[0].options.body), {
    senior_id: 3, name: '第一筆合成用藥', dosage: '合成劑量', instruction: '合成備註；飯後', reminder_times: ['08:00'],
  });
});
test('time chips preserve empty slots for correction and never allow removing the last time', async () => {
  await openManual(); await input('藥品名稱', '合成名稱'); await input('每次劑量', '合成劑量');
  assert.equal(container.querySelector('.medication-remove-time').disabled, true);
  await click('新增時間'); await click('新增時間');
  assert.equal(container.querySelectorAll('.medication-time-input').length, 3);
  await click('確認並建立提醒'); assert.equal(creations().length, 0);
  const slots = container.querySelectorAll('.medication-time-input');
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(slots[1], '19:00');
    slots[1].dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  await click('移除第 1 筆用藥的第 3 個提醒時間');
  await click('確認並建立提醒');
  assert.deepEqual(JSON.parse(creations()[0].options.body).reminder_times, ['08:00', '19:00']);
});
test('custom meal instructions remain editable and choice changes remove stale custom text', async () => {
  await openManual();
  const selectMeal = async value => act(async () => container.querySelector(`input[type="radio"][value="${value}"]`).click());
  await selectMeal('其他'); await input('其他服法', '合成藥袋服法');
  await selectMeal('飯前');
  assert.equal(container.querySelector('.medication-custom-schedule'), null);
  await input('藥品名稱', '合成用藥'); await input('每次劑量', '合成劑量'); await click('確認並建立提醒');
  assert.equal(JSON.parse(creations()[0].options.body).instruction, '飯前');
});
test('manual cancel discards unsaved cards without creating reminders', async () => {
  await openManual(); await input('藥品名稱', '尚未儲存'); await click('新增其他用藥'); await click('取消');
  assert.equal(container.querySelector('[role="dialog"]'), null); assert.equal(creations().length, 0);
  await click('新增用藥');
  assert.doesNotMatch(container.querySelector('[role="dialog"]').textContent, /尚未儲存/);
});

for (const prior of ['飯後', '合成備註；飯後']) test(`editing stored meal timing replaces it without accumulating contradictory instructions: ${prior}`, async () => {
  plans[0].instruction = prior;
  await mount(); await click('編輯用藥計畫：合成測試用藥');
  assert.equal(container.querySelector('input[type="radio"][value="飯後"]').checked, true);
  await act(async () => container.querySelector('input[type="radio"][value="飯前"]').click());
  await click('儲存變更');
  const payload = JSON.parse(calls.find(call => call.options.method === 'PATCH').options.body);
  assert.equal(payload.instruction, prior.includes('；') ? '合成備註；飯前' : '飯前');
});
test('unrecognized prescription text is preserved verbatim when editing without changes', async () => {
  const originalInstruction = '依合成藥袋完整說明服用；保留原文';
  plans[0].instruction = originalInstruction;
  await mount(); await click('編輯用藥計畫：合成測試用藥'); await click('儲存變更');
  assert.equal(JSON.parse(calls.find(call => call.options.method === 'PATCH').options.body).instruction, originalInstruction);
});
test('adding a time or a medication focuses its new field and keeps drafts independent after removal', async () => {
  await openManual(); await click('新增時間');
  assert.ok(document.activeElement === container.querySelectorAll('.medication-time-input')[1], 'focus should move to the added time');
  await click('新增其他用藥');
  const secondName = container.querySelectorAll('.medication-draft .medication-field > input')[2];
  assert.ok(document.activeElement === secondName, 'focus should move to the new medication name');
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(secondName, '保留的第二筆');
    secondName.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  await click('移除第 1 筆用藥');
  assert.equal(container.querySelector('.medication-draft .medication-field > input').value, '保留的第二筆');
  assert.equal(container.querySelectorAll('.medication-time-input').length, 1);
});
test('invalid save focuses the first invalid field instead of leaving the error above the viewport', async () => {
  await openManual(); await click('確認並建立提醒');
  await act(async () => new Promise(resolve => window.requestAnimationFrame(resolve)));
  assert.ok(document.activeElement === container.querySelector('[aria-invalid="true"]'), 'focus should move to the first invalid field');
  assert.equal(creations().length, 0);
});
test('family account entry opens account controls without pretending to enter the senior view', async () => {
  await mount(); const before = calls.length;
  await click('帳號與身分');
  assert.equal(container.querySelector('.account-menu-family').open, true);
  assert.ok(document.activeElement === container.querySelector('.account-menu-summary'), 'account summary should receive focus');
  assert.equal(calls.length, before);
});
test('changing a dashboard page returns to its top', async () => {
  const original = window.scrollTo;
  const scrolls = [];
  window.scrollTo = options => scrolls.push(options);
  try {
    await mount(); scrolls.length = 0;
    await click('留言與聯絡');
    assert.ok(scrolls.some(options => options.top === 0 && options.left === 0));
  } finally { window.scrollTo = original; }
});
test('Escape closes the help chooser without sending any help request', async () => {
  role = 'senior'; await auth.loginAccount('test@example.com', 'test-password');
  await mount(); await click('安全與求助'); await click('我需要幫助');
  assert.ok(container.querySelector('[aria-label="求助確認"]'));
  await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  assert.equal(container.querySelector('[role="dialog"]'), null);
  assert.equal(calls.filter(call => call.options.method === 'POST' && /check-ins|help/.test(call.url)).length, 0);
});
