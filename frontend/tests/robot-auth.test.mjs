import assert from 'node:assert/strict';
import test from 'node:test';
import { clientModuleUrl } from './client-modules.mjs';
const { createRobotApi } = await import(await clientModuleUrl('../app/robot/client.ts'));
const auth = await import(await clientModuleUrl('../app/auth-session.ts'));
const session = { accessToken: 'initial-test-token', role: 'senior', profileId: 3 };
const status = { online: true, lidar: true, map_available: true, map_updated_recently: true, localization: true, motor: 'not_connected', battery: null };
const me = { account_id: 1, profile_id: 3, role: 'senior', email: 'test@example.test', name: '測試長者', email_verified: true, is_demo: false };

test('robot 401 reuses VoCare session refresh and retries with the rotated token', async () => {
  const original = globalThis.fetch, calls = [];
  try {
    globalThis.fetch = async (url, options) => {
      calls.push({ url, options });
      if (url.endsWith('/auth/refresh')) return Response.json({ access_token: 'rotated-test-token' });
      if (url.endsWith('/auth/me')) return Response.json(me);
      return options.headers.Authorization === 'Bearer rotated-test-token' ? Response.json(status) : new Response('{}', { status: 401 });
    };
    assert.deepEqual(await createRobotApi(session, 3).status(new AbortController().signal), status);
    const requests = calls.filter(call => call.url.startsWith('/robot-api'));
    assert.equal(requests.length, 2);
    assert.equal(requests[0].options.headers.Authorization, 'Bearer initial-test-token');
    assert.equal(requests[1].options.headers.Authorization, 'Bearer rotated-test-token');
    assert.equal(calls.filter(call => call.url.endsWith('/auth/refresh')).length, 1);
  } finally { auth.expireSession(); globalThis.fetch = original; }
});

test('cancellation during a slow shared auth refresh stops the robot retry immediately', async () => {
  const original = globalThis.fetch;
  let release, refreshing, robotRequests = 0;
  try {
    globalThis.fetch = async url => {
      if (url.startsWith('/robot-api')) { robotRequests++; return new Response('{}', { status: 401 }); }
      if (url.endsWith('/auth/refresh')) {
        refreshing = new Promise(resolve => { release = () => resolve(Response.json({ access_token: 'late-test-token' })); });
        return refreshing;
      }
      return Response.json(me);
    };
    const controller = new AbortController(), request = createRobotApi(session, 3).status(controller.signal);
    for (let i = 0; i < 8; i++) await Promise.resolve();
    assert.ok(release); controller.abort();
    await assert.rejects(request, { name: 'AbortError' });
    release(); await refreshing;
    await auth.recoverSession();
    assert.equal(robotRequests, 1);
  } finally { release?.(); auth.expireSession(); globalThis.fetch = original; }
});
