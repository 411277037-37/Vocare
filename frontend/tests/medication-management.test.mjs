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
let scanResult, scanReply, createReply, documentReply, confirmReply, dryRunReply, submitReply, confirmedContent;
let pickupEnabled, pickupReply, notificationReply, historyReply;
const scanned = () => ({ usable: true, requires_confirmation: true, warnings: [], medications: [{ name: '合成辨識用藥', dosage: '測試劑量', instruction: null, schedule_text: null, reminder_times: [], confidence: 0.6 }] });
globalThis.createImageBitmap = async () => ({ width: 10, height: 10, close() {} });
window.HTMLCanvasElement.prototype.getContext = () => ({ drawImage() {} });
window.HTMLCanvasElement.prototype.toDataURL = () => 'data:image/jpeg;base64,' + 'A'.repeat(100);

const fixture = () => ({ id: 5, senior_id: 3, name: '合成測試用藥', dosage: '測試劑量', instruction: '合成說明', reminder_times: ['08:00', '23:59'], active: true, created_at: '2026-01-01T00:00:00Z' });
function installFetch() {
  globalThis.fetch = async (input, options = {}) => {
    const url = String(input); calls.push({ url, options });
    if (url.includes('/reminder-notifications') && notificationReply) return notificationReply(url, options);
    if (url.includes('/medication-ocr-history')) return historyReply ? historyReply(new URL(url, 'http://localhost'), options) : Response.json({ items: [], total: 0, limit: 20, offset: 0 });
    if (url.endsWith('/medications/document-draft/manual')) return Response.json(syntheticDraft('unknown'));
    if (url.endsWith('/medications/document-draft/confirm')) {
      const body = JSON.parse(options.body);
      return confirmReply ? confirmReply(body, options) : confirmFixture(body);
    }
    if (url.endsWith('/medications/document-draft/dry-run')) {
      const body = JSON.parse(options.body);
      return dryRunReply ? dryRunReply(body, options) : dryRunFixture(body);
    }
    if (url.endsWith('/medications/document-draft/submit')) {
      assert.ok(submitReply, 'formal submission must be explicitly expected');
      return submitReply(JSON.parse(options.body), options);
    }
    if (url.endsWith('/medications/document-draft')) return documentReply();
    if (url.endsWith('/medications/analyze-image')) return scanReply ? scanReply() : Response.json(scanResult);
    if (url.endsWith('/medications') && options.method === 'POST') {
      const body = JSON.parse(options.body);
      if (createReply) { const response = await createReply(body); if (response) return response; }
      const created = { ...fixture(), ...body, id: 10 + plans.length };
      plans.push(created); return Response.json(created, { status: 201 });
    }
    if (url.includes('/prescriptions')) return pickupReply ? pickupReply(url, options) : Response.json([], { status: 503 });
    if (url.endsWith('/auth/config')) return Response.json({ demo_mode: false, prescription_pickup_enabled: pickupEnabled });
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
  const field = [...container.querySelectorAll('label')].find(l => l.textContent.startsWith(label))?.querySelector('input');
  assert.ok(field, label);
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(field, value);
    field.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
}
const refresh = () => act(async () => window.dispatchEvent(new window.Event('focus')));
test.beforeEach(async () => {
  scanResult = scanned(); scanReply = createReply = documentReply = confirmReply = dryRunReply = submitReply = confirmedContent = null;
  pickupEnabled = false; pickupReply = null; notificationReply = null; historyReply = null;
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
  const scan = [...container.querySelectorAll('button')].find(b => b.textContent.includes('AI 藥袋辨識'));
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

const draftSource = { view: 'original', source_line_index: 0, raw_text: '虛構藥 5 mg', confidence: 0.74,
  polygon: [[0, 0], [9, 0], [9, 9], [0, 9]] };
function draftField(value, status = 'extracted') {
  return { candidate_value: value, confirmed_value: null, confirmation_status: 'pending', status, candidates: [
    { value, ocr_value: draftSource.raw_text, confidence: draftSource.confidence, sources: [draftSource] },
  ] };
}
function syntheticDraft(type, rows = [], prescription = null) {
  return { schema_version: 1, image: 'document.png', document_type: type,
    review: { draft_id: '08e733b1-074b-429a-9f5d-c320354e4ea6', revision: 1, expires_at: '2099-01-01T00:00:00Z',
      row_ids: Object.fromEntries(rows.map((_, index) => [index, `f9ec1c72-a26d-4a0f-a39a-94299701a00${index}`])) },
    suggested_purpose: type === 'prescription' ? 'pickup_management' : rows.length ? 'medication_management' : null,
    medications: rows.map((fields, row_id) => ({ row_id, fields })), prescription,
    unassigned_source_line_indices: [0], ocr_lines: [draftSource] };
}
function confirmFixture(body) {
  confirmedContent = body;
  return Response.json({ revision: body.revision + 1, confirmation_id: 'synthetic-confirmation' });
}
function dryRunFixture(body, overrides = {}) {
  assert.equal(body.revision, confirmedContent.revision + 1);
  assert.equal(body.confirmation_id, 'synthetic-confirmation');
  assert.equal(body.draft_id, confirmedContent.draft_id);
  assert.notEqual(body.idempotency_key, confirmedContent.idempotency_key);
  assert.equal('medication_rows' in body, false);
  return Response.json({ ...confirmedContent, ...body, dry_run: true, plan_id: 'synthetic-server-plan', ...overrides });
}
const reviewCalls = path => calls.filter(({url}) => url.endsWith(`/document-draft/${path}`));
async function openDocumentReview() {
  await mount();
  await click(role === 'senior' ? '新增用藥資訊' : '新增用藥');
  const button = [...container.querySelectorAll('button')].find(b => b.textContent.includes('核對用藥文件'));
  await act(async () => button.click());
}
const reviewPane = () => container.querySelector('[aria-label="文件草稿核對"]');
const documentRequests = () => calls.filter(({ url }) => url.endsWith('/medications/document-draft'));
async function choosePurpose(purpose) {
  const select = reviewPane().querySelector('select');
  assert.equal(select.value, '');
  await act(async () => {
    select.value = purpose;
    select.dispatchEvent(new window.Event('change', { bubbles: true }));
  });
}
async function setInputValue(element, text) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(element, text);
    element.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
}

async function confirmFields(scope) {
  if (scope.querySelector('legend') && scope.textContent.includes('藥物筆數核對')) {
    const rows = [...scope.querySelectorAll('fieldset')].filter(fieldset =>
      /^用藥第 \d+ 列$/.test(fieldset.querySelector(':scope > legend')?.textContent ?? ''));
    await input('原始文件實際藥物筆數', String(rows.length));
    for (const label of [...scope.querySelectorAll('label')].filter(label => label.firstChild?.textContent === '劑量單位')) {
      await setInputValue(label.querySelector('input'), '錠');
    }
  }
  for (const checkbox of scope.querySelectorAll('input[type="checkbox"]')) {
    if (!checkbox.checked) await act(async () => checkbox.click());
  }
}

test('senior official bag entry uses local document review and never calls the legacy image API', async () => {
  role = 'senior';
  await auth.loginAccount('test@example.com', 'test-password');
  documentReply = () => Response.json(syntheticDraft('medication_bag', [
    { name: draftField('合成藥'), dosage: draftField('1 錠') },
    { name: draftField('合成藥'), dosage: draftField('2 錠'), strength: draftField('5 mg') },
  ]));
  await mount(); await click('新增用藥資訊');
  await act(async () => [...container.querySelectorAll('button')]
    .find(button => button.textContent.includes('核對用藥文件')).click());
  await selectPhoto(); await click('辨識文件草稿');
  assert.match(reviewPane().textContent, /OCR 辨識到 2 筆/);
  assert.equal(documentRequests().length, 1);
  assert.equal(calls.filter(({url}) => url.endsWith('/analyze-image')).length, 0);
  await choosePurpose('medication_management');
  await click('產生提交預覽');
  assert.equal(reviewCalls('confirm').length, 0);
  await confirmFields(reviewPane());
  await click('產生提交預覽');
  assert.equal(confirmedContent.document_check.actual_count, 2);
  assert.equal(reviewCalls('dry-run').length, 1);
  assert.equal(creations().length, 0);
});

test('experimental list review separates OCR from edits, confirms each row, and only previews', async () => {
  const row = { name: draftField('虛構藥'), strength: draftField('5 mg'), dosage: draftField('1 錠'),
    frequency: draftField('每日兩次'), route: draftField(null, 'low_confidence'), quantity: draftField(null, 'row_unverified') };
  documentReply = () => Response.json(syntheticDraft('medication_list', [row, { ...row, strength: draftField('10 mg') }]));
  await openDocumentReview();
  await selectPhoto();
  await click('辨識文件草稿');
  assert.match(reviewPane().textContent, /辨識信心不足/);
  assert.match(reviewPane().textContent, /無法確認列歸屬/);
  assert.match(reviewPane().textContent, /索引 0/);
  assert.match(reviewPane().textContent, /未配對文字/);
  assert.equal(documentRequests().length, 1);
  assert.equal(JSON.parse(documentRequests()[0].options.body).senior_id, 3);
  await choosePurpose('medication_management');
  await click('產生提交預覽');
  assert.match(reviewPane().querySelector('[role=alert]').textContent, /藥物筆數核對|核對文件實際藥物筆數|逐欄確認/);
  await click('拆分此列');
  await click('確認拆分');
  assert.equal(reviewPane().querySelectorAll('fieldset fieldset').length, 4);
  await click('刪除第 2 列');
  await input('規格', '6 mg');
  assert.match(reviewPane().textContent, /OCR 候選：5 mg/);
  await confirmFields(reviewPane());
  await input('藥名', '虛構藥修訂');
  await click('產生提交預覽');
  assert.equal(reviewPane().querySelector('[aria-label="提交預覽"]'), null);
  await confirmFields(reviewPane());
  await click('產生提交預覽');
  const preview = reviewPane().querySelector('[aria-label="提交預覽"]');
  assert.equal(preview.querySelectorAll('dl').length, 2);
  assert.match(preview.textContent, /虛構藥修訂.*6 mg.*每日兩次.*未設定.*10 mg/);
  assert.doesNotMatch(preview.textContent, /08:00/);
  assert.equal(confirmedContent.medication_rows[0].kind, 'ocr');
  assert.equal(confirmedContent.medication_rows[0].values.route, null);
  assert.equal(confirmedContent.medication_rows[0].values.course_start, null);
  assert.deepEqual(confirmedContent.medication_rows[0].values.reminder_times, []);
  assert.equal(creations().length, 0);
  await click('取消核對');
  assert.equal(reviewPane(), null);
  assert.equal(plans.length, 1);
});

test('prescription prioritizes pickup and permits explicitly blank pickup dates', async () => {
  documentReply = () => Response.json(syntheticDraft('prescription', [], { issued_date: draftField('2026-01-01'), prescription_type: draftField('general') }));
  await openDocumentReview();
  await selectPhoto();
  await click('辨識文件草稿');
  assert.match(reviewPane().textContent, /建議領藥管理/);
  await choosePurpose('pickup_management');
  await confirmFields(reviewPane());
  await click('產生提交預覽');
  assert.match(reviewPane().querySelector('[aria-label="提交預覽"]').textContent, /2026-01-01.*計畫領藥日期未載明/);
  assert.equal(creations().length, 0);
});

test('retake clears earlier non-target review, permission errors clear the photo, and manual fallback works', async () => {
  documentReply = () => Response.json(syntheticDraft('receipt_detail'));
  await openDocumentReview();
  await selectPhoto();
  await click('辨識文件草稿');
  assert.match(reviewPane().textContent, /收據／費用明細/);
  assert.equal(reviewPane().querySelectorAll('fieldset fieldset').length, 0);
  await selectPhoto();
  assert.doesNotMatch(reviewPane().textContent, /收據／費用明細/);
  documentReply = () => Response.json({}, { status: 403 });
  await click('辨識文件草稿');
  assert.equal(JSON.parse(documentRequests()[1].options.body).replaces_draft_id, '08e733b1-074b-429a-9f5d-c320354e4ea6');
  assert.match(reviewPane().querySelector('[role=alert]').textContent, /無權/);
  assert.equal(reviewPane().querySelector('img'), null);
  documentReply = () => Response.json({}, { status: 503 });
  await selectPhoto();
  await click('辨識文件草稿');
  assert.match(reviewPane().querySelector('[role=alert]').textContent, /重拍、重試/);
  await click('手動輸入草稿');
  assert.match(reviewPane().textContent, /用藥第 1 列/);
  assert.equal(creations().length, 0);
});

test('canceling pending experimental OCR aborts the request and leaves existing plans', async () => {
  let finish;
  documentReply = () => new Promise(resolve => { finish = resolve; });
  await openDocumentReview();
  await selectPhoto();
  await click('辨識文件草稿');
  await click('取消核對');
  assert.ok(documentRequests()[0].options.signal.aborted);
  await act(async () => finish(Response.json(syntheticDraft('unknown'))));
  assert.equal(reviewPane(), null);
  assert.equal(creations().length, 0);
  assert.equal(plans.length, 1);
});

test('senior previews one bag row with explicitly entered times without changing manual reminders', async () => {
  role = 'senior';
  await auth.loginAccount('test@example.com', 'test-password');
  documentReply = () => Response.json(syntheticDraft('medication_bag', [
    { name: draftField('虛構藥袋藥'), dosage: draftField('半錠'), frequency: draftField('每日兩次') },
  ]));
  await openDocumentReview();
  await selectPhoto();
  await click('辨識文件草稿');
  assert.match(reviewPane().textContent, /文件辨識：藥袋/);
  await choosePurpose('medication_management');
  await input('服藥提醒時間', '25:00');
  await confirmFields(reviewPane());
  await click('產生提交預覽');
  assert.match(reviewPane().querySelector('[role=alert]').textContent, /HH:MM/);
  await input('服藥提醒時間', '09:30, 18:45');
  await confirmFields(reviewPane());
  await click('產生提交預覽');
  assert.match(reviewPane().querySelector('[aria-label="提交預覽"]').textContent, /09:30、18:45/);
  await click('取消核對');
  const manual = [...container.querySelectorAll('button')].find(b => b.textContent.includes('自己輸入'));
  await act(async () => manual.click());
  assert.ok([...container.querySelectorAll('input')].some(el => el.value === '08:00'));
  assert.equal(creations().length, 0);
  await input('藥品名稱', '合成手動新增藥');
  await input('每次劑量', '1 錠');
  await click('確認並建立提醒');
  assert.equal(creations().length, 1);
  assert.equal(plans.at(-1).name, '合成手動新增藥');
  assert.deepEqual(plans.at(-1).reminder_times, ['08:00']);
});

test('explicit split moves only selected fields with OCR evidence and invalidates confirmation', async () => {
  documentReply = () => Response.json({
    ...syntheticDraft('medication_list', [{
      name: draftField('甲藥'), strength: draftField('5 mg'), dosage: draftField('半錠'),
    }]),
    corroborating_ocr_lines: [{ ...draftSource, view: 'corroborating', raw_text: '第二視圖獨有證據' }],
  });
  await openDocumentReview();
  await selectPhoto();
  await click('辨識文件草稿');
  await input('規格', '6 mg');
  await confirmFields(reviewPane());
  await click('拆分此列');
  const selected = [...reviewPane().querySelectorAll('label')].find(label => label.textContent === '移動規格');
  await act(async () => selected.querySelector('input').click());
  await click('確認拆分');
  const [original, created] = [...reviewPane().querySelectorAll('fieldset fieldset')].filter(fieldset => /^用藥第/.test(fieldset.querySelector('legend')?.textContent));
  assert.equal(original.querySelector('input').value, '甲藥');
  assert.doesNotMatch(original.textContent, /OCR 候選：5 mg/);
  assert.match(created.textContent, /OCR 候選：5 mg/);
  assert.ok([...created.querySelectorAll('input')].some(element => element.value === '6 mg'));
  assert.ok([...original.querySelectorAll('input[type=checkbox]'), ...created.querySelectorAll('input[type=checkbox]')]
    .every(checkbox => !checkbox.checked));
  assert.match(reviewPane().textContent, /檢視整份文件的 OCR 原文.*第二視圖獨有證據/);
  assert.equal(creations().length, 0);
});

async function preparePreview() {
  documentReply = () => Response.json(syntheticDraft('medication_bag', [
    { name: draftField('虛構藥'), dosage: draftField('1 錠'), duration: draftField('7天') },
  ]));
  await openDocumentReview();
  await selectPhoto();
  await click('辨識文件草稿');
  await choosePurpose('medication_management');
  await confirmFields(reviewPane());
}

test('server preview is authoritative and confirm and dry-run send different payloads', async () => {
  await preparePreview();
  dryRunReply = body => dryRunFixture(body, { medication_rows: confirmedContent.medication_rows.map(row => ({
    ...row, values: { ...row.values, name: '伺服器驗證名稱' },
  })) });
  await click('產生提交預覽');
  assert.equal(confirmedContent.medication_rows[0].values.duration, 7);
  assert.match(reviewPane().querySelector('[aria-label="提交預覽"]').textContent, /伺服器驗證名稱/);
  assert.equal(creations().length, 0);
});

test('timeout during confirm keeps the same idempotency key and payload', async () => {
  await preparePreview();
  const originalTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (func, ms, ...args) => originalTimeout(func, ms === 15000 ? 1 : ms, ...args);
  try {
    confirmReply = (body, { signal }) => new Promise((_, reject) => {
      confirmFixture(body);
      signal.addEventListener('abort', () => reject(new DOMException('Timed out', 'AbortError')), { once: true });
    });
    await click('產生提交預覽');
    await act(async () => new Promise(resolve => originalTimeout(resolve, 10)));
    assert.ok(reviewCalls('confirm')[0].options.signal.aborted);
    assert.match(reviewPane().querySelector('[role=alert]').textContent, /相同內容重試/);
    confirmReply = null;
    await click('重試提交預覽');
    assert.equal(reviewCalls('confirm').length, 2);
    assert.equal(reviewCalls('confirm')[0].options.body, reviewCalls('confirm')[1].options.body);
    assert.ok(reviewPane().querySelector('[aria-label="提交預覽"]'));
    assert.equal(creations().length, 0);
  } finally {
    globalThis.setTimeout = originalTimeout;
  }
});

test('dry-run retry reuses its receipt and key without another confirmation', async () => {
  await preparePreview();
  dryRunReply = () => Response.json({}, { status: 503 });
  await click('產生提交預覽');
  assert.equal(reviewPane().querySelector('[aria-label="提交預覽"]'), null);
  dryRunReply = null;
  await click('重試提交預覽');
  assert.equal(reviewCalls('confirm').length, 1);
  assert.equal(reviewCalls('dry-run')[0].options.body, reviewCalls('dry-run')[1].options.body);
  assert.ok(reviewPane().querySelector('[aria-label="提交預覽"]'));
  assert.equal(creations().length, 0);
});

test('one confirm in flight, cancel aborts it, and the late receipt never triggers dry-run', async () => {
  await preparePreview();
  let resolve;
  confirmReply = body => new Promise(finish => { resolve = () => finish(confirmFixture(body)); });
  const button = [...reviewPane().querySelectorAll('button')].find(item => item.textContent === '產生提交預覽');
  await act(async () => { button.click(); button.click(); });
  assert.equal(reviewCalls('confirm').length, 1);
  await click('取消核對');
  assert.ok(reviewCalls('confirm')[0].options.signal.aborted);
  await act(async () => resolve());
  assert.equal(reviewCalls('dry-run').length, 0);
  assert.equal(creations().length, 0);
});

for (const status of [403, 404, 409, 410, 422]) {
  test(`confirm HTTP ${status} does not bypass server validation`, async () => {
    await preparePreview();
    confirmReply = () => Response.json({}, { status });
    await click('產生提交預覽');
    assert.ok(reviewPane().querySelector('[role=alert]'));
    assert.equal(reviewPane().querySelector('[aria-label="提交預覽"]'), null);
    assert.equal(reviewCalls('dry-run').length, 0);
    assert.equal(creations().length, 0);
    if (status === 403) assert.equal(reviewPane().querySelector('img'), null);
    if ([404, 409, 410].includes(status)) {
      assert.ok(reviewPane().querySelector('fieldset').disabled);
      confirmReply = null;
      await click('辨識文件草稿');
      assert.equal(reviewPane().querySelector('fieldset').disabled, false);
    }
  });
}

test('a split is transmitted with independent ID and origin after fresh row confirmations', async () => {
  await preparePreview();
  await click('拆分此列');
  await click('確認拆分');
  await click('產生提交預覽');
  assert.equal(reviewCalls('confirm').length, 0);
  const split = [...reviewPane().querySelectorAll('fieldset fieldset')].find(node => node.querySelector('legend')?.textContent === '用藥第 2 列');
  for (const [label, value] of [['藥名', '虛構藥'], ['每次劑量', '2 錠']]) {
    const textbox = [...split.querySelectorAll('label')].find(item => item.firstChild?.textContent === label).querySelector('input');
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(textbox, value);
      textbox.dispatchEvent(new window.Event('input', { bubbles: true }));
    });
  }
  await confirmFields(reviewPane());
  await click('產生提交預覽');
  const [original, child] = confirmedContent.medication_rows;
  assert.equal(child.kind, 'split');
  assert.equal(child.origin_row_id, original.row_id);
  assert.notEqual(child.row_id, original.row_id);
  assert.equal(creations().length, 0);
});

test('manual review without a photo requests a server draft and follows confirm and dry-run', async () => {
  await openDocumentReview();
  await click('手動輸入草稿');
  await choosePurpose('medication_management');
  await input('藥名', '虛構手動草稿');
  await input('每次劑量', '1 錠');
  await confirmFields(reviewPane());
  await click('產生提交預覽');
  assert.equal(reviewCalls('manual').length, 1);
  assert.equal(documentRequests().length, 0);
  assert.equal(confirmedContent.medication_rows[0].kind, 'manual');
  assert.ok(reviewPane().querySelector('[aria-label="提交預覽"]'));
  assert.equal(creations().length, 0);
});

test('cancel during dry-run ignores a late server preview', async () => {
  await preparePreview();
  let resolve;
  dryRunReply = body => new Promise(finish => { resolve = () => finish(dryRunFixture(body)); });
  await click('產生提交預覽');
  await click('取消核對');
  assert.ok(reviewCalls('dry-run')[0].options.signal.aborted);
  await act(async () => resolve());
  assert.equal(reviewPane(), null);
  assert.equal(creations().length, 0);
});

test('formal save uses only the authoritative plan and refreshes the medication list', async () => {
  await preparePreview();
  dryRunReply = body => dryRunFixture(body, { can_submit: true });
  await click('產生提交預覽');
  assert.equal(reviewCalls('submit').length, 0);
  submitReply = body => {
    assert.equal(body.plan_id, 'synthetic-server-plan');
    assert.equal(body.confirmation_id, 'synthetic-confirmation');
    assert.equal(body.revision, confirmedContent.revision + 1);
    assert.notEqual(body.idempotency_key, JSON.parse(reviewCalls('dry-run')[0].options.body).idempotency_key);
    assert.equal('medication_rows' in body, false);
    plans.push({ ...fixture(), id: 20, name: '正式用藥', strength: '10 mg', reminder_times: [] });
    return Response.json({ ...body, submission_id: 'synthetic-submission', medication_ids: [20] });
  };
  await click('確認儲存');
  assert.equal(reviewCalls('submit').length, 1);
  assert.equal(creations().length, 0);
  assert.match(reviewPane().textContent, /已儲存 1 筆用藥/);
  await click('返回');
  assert.match(container.textContent, /正式用藥（10 mg）/);
});

test('lost submit response keeps the same request and prevents parallel or edited resubmission', async () => {
  await preparePreview();
  dryRunReply = body => dryRunFixture(body, { can_submit: true });
  await click('產生提交預覽');
  let fail;
  submitReply = () => new Promise((_, reject) => { fail = reject; });
  await click('確認儲存');
  assert.equal([...reviewPane().querySelectorAll('button')].find(b => b.textContent === '取消核對').disabled, true);
  await click('正在儲存…');
  assert.equal(reviewCalls('submit').length, 1);
  await act(async () => fail(new TypeError('Lost response')));
  assert.match(reviewPane().querySelector('[role=alert]').textContent, /同一份預覽重試/);
  assert.doesNotMatch(reviewPane().textContent, /已儲存 \d/);
  submitReply = body => Response.json({ ...body, submission_id: 'synthetic-submission', medication_ids: [20] });
  await click('重試確認儲存');
  const sends = reviewCalls('submit');
  assert.equal(sends.length, 2);
  assert.equal(sends[0].options.body, sends[1].options.body);
  assert.match(reviewPane().textContent, /已儲存 1 筆用藥/);
});

test('a submittable preview remains read-only when the user cancels', async () => {
  await preparePreview();
  dryRunReply = body => dryRunFixture(body, { can_submit: true });
  await click('產生提交預覽');
  await click('取消核對');
  assert.equal(reviewPane(), null);
  assert.equal(reviewCalls('submit').length, 0);
  assert.equal(creations().length, 0);
});

test('missing required course dates show the server reason and no save action', async () => {
  await preparePreview();
  dryRunReply = body => dryRunFixture(body, { can_submit: false, submission_blocked_reason: '請確認療程起日與迄日' });
  await click('產生提交預覽');
  assert.match(reviewPane().textContent, /請確認療程起日與迄日/);
  assert.ok(![...reviewPane().querySelectorAll('button')].some(b => b.textContent === '確認儲存'));
  assert.equal(reviewCalls('submit').length, 0);
});

const pickupRoot = '/seniors/3/prescriptions';
const pickupRequests = (method) => calls.filter(c => c.url.includes('/prescriptions') &&
  (method ? (c.options.method ?? 'GET') === method : true));
function pickupFixture() {
  const base = { senior_id: 3, issued_date: '2025-02-01', window_start: null, window_end: null,
    collected_count: 0, partially_collected_count: 0, cancelled_count: 0 };
  const open = { sequence: 1, revision: 1, id: 'batch-1', window_start: '2025-02-01', window_end: '2025-04-30',
    planned_date: null, actual_date: null, status: 'not_collected', transfer_id: null, medication_submission_id: null };
  return {
    general: { ...base, id: 'rx-general', prescription_type: 'general', approved_pickup_count: 1, remaining_count: 1,
      batches: [open], source_rows: [] },
    chronic: { ...base, id: 'rx-chronic', prescription_type: 'chronic_refill', approved_pickup_count: 3,
      collected_count: 1, cancelled_count: 1, remaining_count: 1,
      batches: [open, { ...open, sequence: 2, id: 'batch-2', actual_date: '2025-02-03', status: 'collected' },
        { ...open, sequence: 3, id: 'batch-3', status: 'cancelled' }],
      source_rows: [{ id: 'source-1', ocr_index: 1, candidates: { name: { candidate_value: '虛構原藥' } } },
        { id: 'source-2', ocr_index: 2, candidates: {} }] },
  };
}

function pickupServer(data, intercept) {
  pickupEnabled = true;
  pickupReply = (url, options) => {
    const response = intercept?.(url, options);
    if (response) return response;
    if (url.endsWith(pickupRoot)) return Response.json(Object.values(data));
    const detail = Object.values(data).find(row => url.endsWith(`${pickupRoot}/${row.id}`));
    assert.ok(detail, url);
    assert.equal(options.headers.Authorization, 'Bearer test');
    return Response.json(detail);
  };
}

async function selectPickup(label, value) {
  const select = [...container.querySelectorAll('label')].find(l => l.textContent.startsWith(label))?.querySelector('select');
  assert.ok(select, label);
  await act(async () => { select.value = value; select.dispatchEvent(new window.Event('change', { bubbles: true })); });
}

async function openPickups(id = '一般處方箋') {
  await mount(); await click('領藥管理');
  const item = [...container.querySelectorAll('.prescription-list button')].find(button => button.textContent.startsWith(id));
  assert.ok(item, id);
  await act(async () => item.click());
}

test('pickup entry defaults off and family permission remains required', async () => {
  await mount();
  assert.doesNotMatch(container.textContent, /領藥管理/);
  assert.equal(pickupRequests().length, 0);
});

test('family without health permission has no pickup entry even when enabled', async () => {
  allowed = false;
  pickupServer(pickupFixture());
  await mount();
  assert.doesNotMatch(container.textContent, /領藥管理/);
  assert.equal(pickupRequests().length, 0);
});

test('senior schedules explicit pickup date and time independently of the planned pickup date', async () => {
  role = 'senior';
  const data = pickupFixture();
  data.chronic.batches[0].planned_date = '2025-03-01';
  pickupServer(data, (url, options) => {
    if (!url.endsWith('/batches/1/reminder')) return;
    const item = data.chronic.batches[0];
    const payload = JSON.parse(options.body);
    assert.equal(payload.revision, item.revision);
    item.revision++;
    item.pickup_reminder = payload.reminder_date ? { id: 1, status: "pending", timezone: "Asia/Taipei",
      reminder_date: payload.reminder_date, reminder_time: payload.reminder_time, snoozed_until: null }
      : { ...item.pickup_reminder, status: "cancelled" };
    return Response.json({ batch_id: item.id, revision: item.revision, pickup_reminder: item.pickup_reminder });
  });
  await openPickups('慢性病連續處方箋');
  assert.match(container.querySelector('[role=dialog]').textContent, /已完成 1／3 次.*取消 1.*剩餘 1/);
  await selectPickup('選擇領藥批次', '3');
  assert.match(container.querySelector('[aria-label="第 3 批"]').textContent, /取消/);
  assert.doesNotMatch(container.querySelector('[aria-label="第 3 批"]').textContent, /更新日期/);
  await selectPickup('選擇領藥批次', '1');
  const scope = container.querySelector('[aria-label="第 1 批"]');
  assert.match(scope.textContent, /未領取.*2025-03-01.*實際領取日未確認/);
  assert.equal(scope.querySelector('input[type=time]').value, '');
  assert.equal(scope.querySelector('input[type=date]').value, '');
  await input('提醒日期', '2025-04-22');
  await input('通知時刻', '17:35');
  assert.equal(pickupRequests('PUT').length, 0);
  await click('確認領藥提醒');
  const payload = JSON.parse(pickupRequests('PUT')[0].options.body);
  assert.equal(payload.reminder_date, '2025-04-22');
  assert.equal(payload.reminder_time, '17:35');
  assert.equal('planned_date' in payload, false);
  assert.match(scope.textContent, /領藥提醒 · 已設定.*2025-04-22 17:35/);
  await click('撤銷領藥提醒');
  assert.match(scope.textContent, /領藥提醒 · 已撤銷/);
  assert.equal(creations().length, 0);
});

test('partial pickup requires actual date, timeout retries identical body, then conflict reloads', async () => {
  const data = pickupFixture();
  let attempt = 0;
  pickupServer(data, (_url, options) => {
    if (options.method !== 'PUT') return;
    const body = JSON.parse(options.body);
    if (++attempt === 1) return Promise.reject(new DOMException('Timed out', 'AbortError'));
    if (attempt === 3) return Response.json({}, { status: 409 });
    const old = data.general.batches[0];
    assert.equal(body.revision, old.revision);
    const { idempotency_key, ...updated } = body;
    assert.ok(idempotency_key);
    const receipt = { ...old, ...updated, revision: old.revision + 1 };
    data.general.batches = [receipt];
    data.general.partially_collected_count = 1;
    return Response.json(receipt);
  });
  await openPickups();
  await selectPickup('選擇領藥批次', '1');
  await click('更新日期或領取狀態');
  await selectPickup('領取狀態', 'partially_collected');
  await click('確認批次變更');
  assert.match(container.querySelector('[role=alert]').textContent, /實際領取日/);
  assert.equal(pickupRequests('PUT').length, 0);
  await input('實際領取日', '2025-02-07');
  const submit = [...container.querySelectorAll('button')].find(button => button.textContent === '確認批次變更');
  await act(async () => { submit.click(); submit.click(); });
  assert.equal(pickupRequests('PUT').length, 1);
  await click('重試同一筆操作');
  assert.equal(pickupRequests('PUT')[0].options.body, pickupRequests('PUT')[1].options.body);
  assert.match(container.querySelector('[aria-label="第 1 批"]').textContent, /部分領取.*2025-02-07/);
  await click('更新日期或領取狀態');
  await input('計畫領藥日', '2025-03-03');
  await click('確認批次變更');
  assert.match(container.querySelector('[role=alert]').textContent, /資料已更新/);
  assert.equal(container.querySelector('[aria-label="第 1 批"]'), null);
  await click('重新載入處方');
  assert.match(container.querySelector('[role=dialog]').textContent, /部分領取/);
  assert.equal(creations().length, 0);
});

test('batch cancel requires save; revocation clears prescription contents', async () => {
  const data = pickupFixture();
  let revoked = false;
  pickupServer(data, (_url, options) => {
    if (options.method !== 'PUT') return;
    if (revoked) return Response.json({}, { status: 403 });
    const { status, revision } = JSON.parse(options.body);
    const receipt = { ...data.general.batches[0], status, revision: revision + 1 };
    data.general.batches = [receipt]; data.general.remaining_count = 0; data.general.cancelled_count = 1;
    return Response.json(receipt);
  });
  await openPickups();
  await selectPickup('選擇領藥批次', '1');
  await click('更新日期或領取狀態');
  await selectPickup('領取狀態', 'cancelled');
  await click('放棄修改');
  assert.equal(pickupRequests('PUT').length, 0);
  await click('更新日期或領取狀態');
  await selectPickup('領取狀態', 'cancelled');
  await click('確認批次變更');
  assert.match(container.querySelector('[aria-label="第 1 批"]').textContent, /第 1 批 · 取消/);
  await click('返回處方清單');
  await act(async () => [...container.querySelectorAll('.prescription-list button')][1].click());
  await selectPickup('選擇領藥批次', '1');
  await click('更新日期或領取狀態');
  revoked = true;
  await click('確認批次變更');
  assert.match(container.querySelector('[role=alert]').textContent, /無權/);
  assert.equal(container.querySelector('[aria-label="第 1 批"]'), null);
  assert.doesNotMatch(container.querySelector('[role=dialog]').textContent, /2025-02-01/);
});

test('create prescription from existing preview requires explicit batch dates, with no medication submission', async () => {
  const data = pickupFixture();
  pickupServer(data, (url, options) => {
    if (url.endsWith('/document-draft/prescriptions')) {
      assert.equal(options.method, 'POST');
      return Response.json({ prescription_id: data.general.id });
    }
  });
  documentReply = () => Response.json(syntheticDraft('prescription', [], {
    issued_date: draftField('2025-02-01'), prescription_type: draftField('general'), pickup_count: draftField(1),
    pickup_window_start: draftField('2025-02-01'), pickup_window_end: draftField('2025-04-30'),
  }));
  dryRunReply = body => dryRunFixture(body, { can_submit_prescription: true, can_submit: false });
  await mount(); await click('領藥管理'); await click('拍攝處方箋');
  await selectPhoto(); await click('辨識文件草稿'); await confirmFields(reviewPane());
  await click('產生提交預覽'); await click('確認儲存處方箋');
  assert.equal(pickupRequests('POST').length, 0);
  assert.match(container.querySelector('[aria-label="建立領藥批次"]').textContent, /可領起日.*領取狀態/);
  await input('可領起日', '2025-02-01');
  await input('可領迄日', '2025-04-30');
  await selectPickup('領取狀態', 'not_collected');
  await click('確認儲存處方箋');
  const body = JSON.parse(pickupRequests('POST')[0].options.body);
  assert.equal(body.plan_id, 'synthetic-server-plan');
  assert.deepEqual(body.batches, [{ sequence: 1, status: 'not_collected', window_start: '2025-02-01',
    window_end: '2025-04-30', planned_date: null, actual_date: null }]);
  assert.equal(reviewCalls('submit').length, 0);
  assert.equal(creations().length, 0);
});

test('completed pickup reconciles substitution and shortage, resumes, and previews all seven fields', async () => {
  const data = pickupFixture();
  let transferred = false;
  pickupServer(data, (url, options) => {
    if (!url.endsWith('/transfer')) return;
    const payload = JSON.parse(options.body);
    if (transferred) assert.deepEqual(payload, { resume: true, revision: 1 });
    else {
      assert.deepEqual(payload.items, [
        { source_row_id: 'source-1', disposition: 'substituted_quantity_changed',
          received: { name: '虛構替代藥', strength: '10 mg', quantity: '7 錠' }, difference_note: '實領不同' },
        { source_row_id: 'source-2', disposition: 'missing', received: null, difference_note: '本批缺領' },
      ]);
      transferred = true;
      data.chronic.batches[1].transfer_id = 'synthetic-transfer';
    }
    return Response.json({ transfer_id: 'synthetic-transfer', draft: syntheticDraft('unknown', [{
      name: draftField('虛構替代藥', 'pickup_reviewed'), strength: draftField('10 mg', 'pickup_reviewed'),
      quantity: draftField('7 錠', 'pickup_reviewed'),
    }]) });
  });
  await openPickups('慢性病連續處方箋');
  await selectPickup('選擇領藥批次', '1');
  assert.doesNotMatch(container.querySelector('[aria-label="第 1 批"]').textContent, /核對實領/);
  await selectPickup('選擇領藥批次', '2');
  await click('核對實領用藥');
  await selectPickup('實領情況', 'substituted_quantity_changed');
  await input('實領藥名', '虛構替代藥'); await input('實領規格', '10 mg'); await input('實領總量', '7 錠');
  const note = async value => {
    const textarea = container.querySelector('textarea');
    await act(async () => {
      Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value').set.call(textarea, value);
      textarea.dispatchEvent(new window.Event('input', { bubbles: true }));
    });
  };
  await note('實領不同');
  await selectPickup('選擇藥物項目', '1');
  await selectPickup('實領情況', 'missing'); await note('本批缺領');
  await click('確認實領並核對用藥');
  assert.match(reviewPane().textContent, /虛構替代藥/);
  assert.equal(reviewPane().querySelector('input[readonly]').value, '虛構替代藥');
  assert.doesNotMatch(reviewPane().textContent, /新增用藥列|拆分此列/);
  await click('取消核對');
  await selectPickup('選擇領藥批次', '2');
  await click('繼續核對實領用藥');
  await input('每次劑量', '1 錠');
  await confirmFields(reviewPane()); await click('產生提交預覽');
  const [row] = confirmedContent.medication_rows;
  assert.equal(row.values.name, '虛構替代藥');
  assert.equal(row.values.frequency, null);
  assert.deepEqual(row.values.reminder_times, []);
  assert.equal(reviewCalls('submit').length, 0);
  assert.equal(creations().length, 0);
});

test('foreground pickup notification uses existing receipt and snooze routes, leaving pickup untouched', async () => {
  role = 'senior';
  const notice = {
    id: 12, senior_id: 3, source_type: 'pickup', source_id: 1, pickup_batch_id: 'batch-1',
    scheduled_at: '2025-02-01T12:00:00Z', due_at: '2025-02-01T12:00:00Z', notified_at: '2025-02-01T12:00:00Z',
    action: 'notified', title: '第 1 批領藥提醒',
  };
  let available = true;
  notificationReply = (url, options) => {
    if (options.method === 'PATCH') {
      available = false;
      return Response.json({ ...notice, action: JSON.parse(options.body).status });
    }
    return Response.json(available && url.includes('pending_only=true') ? [notice] : []);
  };
  await act(async () => root.render(createElement(Page)));
  let dialog = container.querySelector('[aria-label="到期提醒"]');
  assert.match(dialog.textContent, /仍須在領藥管理確認實際領取/);
  await click('10 分鐘後提醒');
  assert.equal(JSON.parse(calls.find(call => call.url.endsWith('/reminder-notifications/12')).options.body).status, 'snoozed');
  available = true;
  await refresh();
  dialog = container.querySelector('[aria-label="到期提醒"]');
  assert.ok(dialog);
  await click('確認收到');
  assert.equal(JSON.parse(calls.filter(call => call.url.endsWith('/reminder-notifications/12'))[1].options.body).status, 'completed');
  assert.equal(pickupRequests('PUT').length, 0);
  assert.equal(creations().length, 0);
});

const historyEntry = (overrides = {}) => ({
  id: 'history-1', recognized_at: '2026-11-30T02:05:00Z', updated_at: '2026-11-30T02:10:00Z',
  expires_at: '2026-11-30T02:35:00Z', document_type: 'medication_bag', medication_count: 2, status: 'saved',
  creator_role: 'family', purpose: 'medication_management', confirmed_count: 2, changed_count: 3,
  result: { kind: 'medications', medication_count: 2, prescription_saved: false }, superseded_by: null, failure_reason: null, ...overrides,
});
const historyDetail = (overrides = {}) => ({
  ...historyEntry(overrides),
  original: {
    rows: [{ row_id: 'r1', ocr_index: 1, fields: { name: '合成藥甲', strength: '5 mg', dosage: '1 錠' } },
      { row_id: 'r2', ocr_index: 2, fields: { name: '合成藥乙', dosage: '2 錠' } }],
    ocr_line_count: 2, prescription: null, suggested_purpose: 'medication_management', warnings: [],
  },
  raw_ocr: [{ view: 'original', index: 0, text: '〔個資已遮蔽〕', confidence: 0.9 },
    { view: 'original', index: 1, text: '合成藥甲 5mg 每日兩次', confidence: 0.88 }],
  raw_ocr_expires_at: '2026-12-07T02:05:00Z',
  confirmed: { purpose: 'medication_management', confirmed_at: '2026-11-30T02:08:00Z', pickup: null, rows: [] },
  differences: [
    { position: 1, row_id: 'r1', change: 'modified', fields: [{ field: 'strength', ocr: '5 mg', confirmed: '10 mg' }] },
    { position: 2, row_id: 'm1', change: 'added', fields: [{ field: 'name', ocr: null, confirmed: '人工新增藥' }] },
    { position: null, row_id: 'r2', change: 'removed', fields: [{ field: 'name', ocr: '合成藥乙', confirmed: null }] },
  ],
  ...overrides,
});
const historyCalls = () => calls.filter(({ url }) => url.includes('/medication-ocr-history'));
const historyPane = () => container.querySelector('[aria-label="OCR 辨識歷史"]');
async function selectValue(label, value) {
  const select = [...container.querySelectorAll('label')].find(l => l.textContent.startsWith(label))?.querySelector('select');
  assert.ok(select, label);
  await act(async () => { select.value = value; select.dispatchEvent(new window.Event('change', { bubbles: true })); });
}

test('family opens OCR history, filters by date, type and status, and reads OCR and corrections', async () => {
  historyReply = url => url.pathname.endsWith('/history-1')
    ? Response.json(historyDetail())
    : Response.json({ items: [historyEntry(), historyEntry({ id: 'history-2', status: 'expired', result: null,
      confirmed_count: null, changed_count: 0, document_type: 'prescription' })], total: 2, limit: 20, offset: 0 });
  await mount(); await click('新增用藥');
  await act(async () => [...container.querySelectorAll('button')].find(b => b.textContent.includes('OCR 辨識歷史')).click());
  assert.ok(historyPane());
  assert.equal(container.querySelector('[role="dialog"] h2').textContent, 'OCR 辨識歷史');
  assert.match(historyPane().textContent, /共 2 筆辨識紀錄/);
  assert.match(historyPane().textContent, /2026\/11\/30\s10:05/); // shown in Taipei time
  assert.match(historyPane().textContent, /已儲存 2 筆用藥/);
  assert.match(historyPane().textContent, /草稿已失效，需重新辨識/);
  assert.equal(historyCalls()[0].url.endsWith('/seniors/3/medication-ocr-history?limit=20&offset=0'), true);
  assert.equal(historyCalls()[0].options.headers.Authorization, 'Bearer test');

  await input('起日', '2026-11-01'); await input('迄日', '2026-11-30');
  await selectValue('文件類型', 'medication_bag'); await selectValue('狀態', 'saved');
  await click('套用篩選');
  const query = new URL(historyCalls().at(-1).url, 'http://localhost').searchParams;
  assert.deepEqual(Object.fromEntries(query), { date_from: '2026-11-01', date_to: '2026-11-30',
    document_type: 'medication_bag', status: 'saved', limit: '20', offset: '0' });

  await input('起日', '2026-12-02'); await input('迄日', '2026-12-01');
  const before = historyCalls().length;
  await click('套用篩選');
  assert.equal(historyCalls().length, before);
  assert.match(container.querySelector('[role="alert"]').textContent, /起日不得晚於迄日/);

  const open = [...historyPane().querySelectorAll('button')].find(b => b.textContent === '查看 OCR 與修正');
  await act(async () => open.click());
  const detail = container.querySelector('[aria-label="辨識紀錄細節"]');
  assert.ok(detail);
  const diff = detail.querySelector('[aria-label="人工修正差異"]').textContent;
  assert.match(diff, /人工修正.*規格.*5 mg.*10 mg/s);
  assert.match(diff, /人工新增.*人工新增藥/s);
  assert.match(diff, /人工刪除.*合成藥乙.*已刪除/s);
  assert.match(detail.textContent, /合成藥甲 5mg 每日兩次/);
  assert.match(detail.textContent, /〔個資已遮蔽〕/);
  assert.match(detail.textContent, /原文保存至 2026\/12\/07/);
  assert.match(detail.textContent, /照片只用於當次辨識，不會保存/);
  assert.equal(detail.querySelector('img'), null);
  assert.doesNotMatch(detail.textContent, /確認儲存|產生提交預覽/);
  await click('返回辨識歷史');
  assert.ok(historyPane());
});

test('expired history entry explains it cannot be resubmitted and history never posts drafts', async () => {
  historyReply = url => url.pathname.endsWith('/history-2')
    ? Response.json(historyDetail({ id: 'history-2', status: 'expired', result: null }))
    : Response.json({ items: [historyEntry({ id: 'history-2', status: 'expired', result: null })], total: 1, limit: 20, offset: 0 });
  await mount(); await click('新增用藥');
  await act(async () => [...container.querySelectorAll('button')].find(b => b.textContent.includes('OCR 辨識歷史')).click());
  await act(async () => [...historyPane().querySelectorAll('button')].find(b => b.textContent === '查看 OCR 與修正').click());
  assert.match(container.textContent, /這筆草稿已不能再提交/);
  assert.equal(calls.filter(({ url, options }) => url.includes('/document-draft') || options.method === 'POST' && url.includes('/medications')).length, 0);
});

test('senior reaches OCR history from the schedule page and from document review; denial clears entries', async () => {
  role = 'senior';
  await auth.loginAccount('test@example.com', 'test-password');
  historyReply = () => Response.json({ items: [historyEntry({ creator_role: 'senior' })], total: 1, limit: 20, offset: 0 });
  await mount();
  await act(async () => [...container.querySelectorAll('button.secondary-wide')].find(b => b.textContent.includes('OCR 辨識歷史')).click());
  assert.match(historyPane().textContent, /長者本人辨識/);
  await click('辨識新文件');
  assert.ok(reviewPane());
  historyReply = () => Response.json({ error: { message: 'private-response' } }, { status: 403 });
  await click('查看辨識歷史');
  assert.match(historyPane().textContent, /目前無權查看這位長者的辨識歷史/);
  assert.doesNotMatch(historyPane().textContent, /private-response|長者本人辨識/);
});

test('family without health permission sees no OCR history and sends no history request', async () => {
  allowed = false;
  await mount();
  assert.doesNotMatch(container.textContent, /OCR 辨識歷史/);
  assert.equal(historyCalls().length, 0);
});

test('history shows failed and cancelled runs, and an expired raw OCR period keeps only fields', async () => {
  historyReply = url => url.pathname.endsWith('/cancelled-1')
    ? Response.json(historyDetail({ id: 'cancelled-1', status: 'cancelled', result: null, raw_ocr: null, raw_ocr_expires_at: null }))
    : Response.json({ items: [
      historyEntry({ id: 'failed-1', status: 'failed', failure_reason: 'busy', medication_count: 0, result: null,
        confirmed_count: null, changed_count: 0, document_type: 'unknown' }),
      historyEntry({ id: 'cancelled-1', status: 'cancelled', result: null }),
    ], total: 2, limit: 20, offset: 0 });
  await mount(); await click('新增用藥');
  await act(async () => [...container.querySelectorAll('button')].find(b => b.textContent.includes('OCR 辨識歷史')).click());
  assert.match(historyPane().textContent, /辨識失敗.*辨識忙碌中，未產生草稿/s);
  assert.match(historyPane().textContent, /已取消核對.*未儲存，已取消核對/s);
  const cancelled = [...historyPane().querySelectorAll('button')].filter(b => b.textContent === '查看 OCR 與修正')[1];
  await act(async () => cancelled.click());
  const detail = container.querySelector('[aria-label="辨識紀錄細節"]');
  assert.match(detail.textContent, /OCR 原文已依保存期限刪除或未保存/);
  assert.match(detail.textContent, /這筆草稿已不能再提交/);
  assert.match(detail.textContent, /規格.*5 mg.*10 mg/s);
});

test('canceling a recognized draft tells the server once; nothing is sent before recognition', async () => {
  documentReply = () => Response.json(syntheticDraft('medication_bag', [{ name: draftField('合成藥'), dosage: draftField('1 錠') }]));
  await openDocumentReview();
  await selectPhoto(); await click('辨識文件草稿');
  assert.ok(reviewPane().textContent.includes('OCR 辨識到 1 筆'));
  await click('取消核對');
  const cancels = calls.filter(({ url }) => url.endsWith('/document-draft/cancel'));
  assert.equal(cancels.length, 1);
  assert.equal(cancels[0].options.method, 'POST');
  assert.deepEqual(JSON.parse(cancels[0].options.body), { senior_id: 3, draft_id: '08e733b1-074b-429a-9f5d-c320354e4ea6' });
  assert.equal(reviewPane(), null);
  await act(async () => [...container.querySelectorAll('button')].find(b => b.textContent.includes('核對用藥文件')).click());
  await click('取消核對');
  assert.equal(calls.filter(({ url }) => url.endsWith('/document-draft/cancel')).length, 1);
});
