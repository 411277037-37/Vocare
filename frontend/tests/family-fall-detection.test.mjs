import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { default: AuthenticatedPage } = await import(await clientModuleUrl('../app/page.tsx'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));

let root, container, carebotEvents, carebotOffline, resolveCalls;

function installFetch() {
  globalThis.fetch = async (url, options) => {
    const target = String(url);
    if (target.endsWith('/auth/config')) return Response.json({ demo_mode: false });
    if (target.endsWith('/auth/me')) return Response.json({ account_id: 7, profile_id: 8, role: 'family', email: 'test@example.com', name: '測試家屬', email_verified: true, is_demo: false });
    if (target.endsWith('/auth/logout')) return new Response(null, { status: 204 });
    if (target.endsWith('/auth/refresh') || target.endsWith('/auth/login')) return Response.json({ access_token: 'test' });
    if (target.endsWith('/seniors')) return Response.json([{ id: 3, name: '王志明' }]);
    if (target.includes('/family-links/')) return Response.json({ can_receive_alerts: true, can_view_health: true, can_use_messages: true, can_view_location: true, can_view_device: true });
    if (target.includes('/alerts')) return Response.json([]);
    if (target.includes('/api/events/') && target.endsWith('/resolve') && options?.method === 'PUT') {
      const id = Number(target.split('/api/events/')[1].split('/')[0]);
      resolveCalls.push(id);
      carebotEvents = carebotEvents.map((e) => (e.id === id ? { ...e, status: '已處理' } : e));
      return Response.json({ success: true });
    }
    if (target.endsWith(':5001/api/events')) {
      if (carebotOffline) throw new Error('Connection refused');
      return Response.json(carebotEvents);
    }
    if (target.endsWith(':5001/api/summary/today')) {
      if (carebotOffline) throw new Error('Connection refused');
      const unresolved = carebotEvents.filter((e) => e.status !== '已處理').length;
      const resolved = carebotEvents.length - unresolved;
      const high = carebotEvents.filter((e) => e.risk === '高').length;
      return Response.json({
        success: true,
        date: '2026-12-01',
        total_events: carebotEvents.length,
        unresolved_events: unresolved,
        resolved_events: resolved,
        high_risk_events: high,
        medium_risk_events: 0,
        low_risk_events: 0,
        summary: `今日共發生 ${carebotEvents.length} 筆事件，其中 ${high} 筆為高風險事件，仍有 ${unresolved} 筆尚未處理。`,
      });
    }
    return Response.json([]);
  };
}

test.beforeEach(async () => {
  window.happyDOM.setURL('http://localhost:5173/');
  carebotOffline = false;
  resolveCalls = [];
  carebotEvents = [
    {
      id: 4,
      time: '2026-12-01 14:20:15',
      area: '臥室',
      type: '疑似跌倒',
      risk: '高',
      image: '/static/images/fall_test.jpg',
      status: '未處理',
      note: 'YOLO + MediaPipe 判斷疑似跌倒',
    },
  ];
  installFetch();
  await auth.loginAccount('test@example.com', 'test-password');
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
});

test.afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  await window.happyDOM.abort();
});

test('family sidebar order matches requested layout without extra divider', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  const buttons = [...container.querySelectorAll('.family-sidebar nav button')];
  assert.deepEqual(
    buttons.map((b) => b.getAttribute('aria-label')),
    ['今日總覽', '留言與聯絡', '健康與用藥', '警報與事件', '安全與跌倒偵測', '回憶時光', '位置與裝置', '授權與紀錄'],
  );
  assert.equal(container.querySelector('.family-sidebar nav hr'), null);
});

test('安全與跌倒偵測 loads CareBot events, opens snapshot preview, and marks event resolved', async () => {
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await act(async () => container.querySelector('[aria-label="安全與跌倒偵測"]').click());

  assert.match(container.textContent, /偵測服務連線中/);
  assert.match(container.textContent, /疑似跌倒/);
  assert.match(container.textContent, /臥室/);

  const thumb = container.querySelector('.family-fall-thumb');
  assert.ok(thumb, 'expected snapshot thumbnail button');
  await act(async () => thumb.click());
  assert.ok(container.querySelector('.family-fall-lightbox'), 'expected lightbox to open');
  await act(async () => container.querySelector('[aria-label="關閉截圖預覽"]').click());
  assert.equal(container.querySelector('.family-fall-lightbox'), null);

  await act(async () => container.querySelector('.family-fall-resolve-btn').click());
  assert.deepEqual(resolveCalls, [4]);
  assert.match(container.textContent, /已確認/);
});

test('安全與跌倒偵測 shows honest offline notice when CareBot backend is unreachable', async () => {
  carebotOffline = true;
  await act(async () => root.render(createElement(AuthenticatedPage)));
  await act(async () => container.querySelector('[aria-label="安全與跌倒偵測"]').click());
  assert.match(container.textContent, /目前無法連線到 CareBot 跌倒偵測服務/);
});

