import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer as httpServer } from 'node:http';
import { createServer as viteServer } from 'vite';
import { clientModuleUrl } from './client-modules.mjs';
const { robotDevProxy } = await import(await clientModuleUrl('../build/robot-proxy.ts'));

test('development gateway authenticates and binds the senior, limits GET endpoints, strips upstream credentials and prevents caching', async () => {
  let upstreamCalls = [], authRole = 'senior', authId = 3, isDemo = false, authStatus = 200;
  const backend = httpServer((req, res) => {
    assert.equal(req.url, '/api/v1/auth/me');
    if (req.headers.authorization !== 'Bearer synthetic-robot-test') { res.writeHead(401); res.end('{}'); return; }
    res.writeHead(authStatus, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ role: authRole, profile_id: authId, is_demo: isDemo }));
  });
  const upstream = httpServer((req, res) => {
    upstreamCalls.push({ path: req.url, headers: req.headers });
    res.writeHead(200, { 'Content-Type': 'application/json', 'Cache-Control': 'public, max-age=100', 'Set-Cookie': 'untrusted=1', 'Access-Control-Allow-Origin': '*' });
    res.end('{"online":true}');
  });
  const listen = server => new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = server => `http://127.0.0.1:${server.address().port}`;
  let vite;
  try {
    await listen(backend); await listen(upstream);
    vite = await viteServer({ configFile: false, logLevel: 'silent', server: { host: '127.0.0.1', port: 0,
      proxy: { '/robot-api': robotDevProxy(origin(upstream), origin(backend), '3') } } });
    await vite.listen();
    const base = origin(vite.httpServer);
    const headers = { Authorization: 'Bearer synthetic-robot-test', Cookie: 'app=private', 'X-VoCare-Senior-Id': '3', 'X-VoCare-CSRF': '1' };
    const request = (path = '/api/status', options = {}) => fetch(`${base}/robot-api${path}`, { headers, ...options });
    const response = await request();
    assert.equal(response.status, 200); assert.deepEqual(await response.json(), { online: true });
    assert.equal(response.headers.get('cache-control'), 'no-store');
    assert.equal(response.headers.get('set-cookie'), null); assert.equal(response.headers.get('access-control-allow-origin'), null);
    assert.equal(upstreamCalls[0].path, '/api/status');
    for (const name of ['authorization', 'cookie', 'x-vocare-senior-id', 'x-vocare-csrf']) assert.equal(upstreamCalls[0].headers[name], undefined);
    for (const path of ['/api/map', '/api/pose', '/api/scan']) assert.equal((await request(path)).status, 200);
    assert.equal((await request('/api/cmd_vel')).status, 404);
    assert.equal((await request('/api/status?other=1')).status, 404);
    assert.equal((await request('/api/status', { method: 'POST' })).status, 404);
    const count = upstreamCalls.length;
    assert.equal((await request('/api/status', { headers: { 'X-VoCare-Senior-Id': '3' } })).status, 401);
    assert.equal((await request('/api/status', { headers: { ...headers, 'X-VoCare-Senior-Id': '4' } })).status, 403);
    authRole = 'family'; assert.equal((await request()).status, 403);
    authRole = 'senior'; authId = 4; assert.equal((await request()).status, 403);
    authId = 3; isDemo = true; assert.equal((await request()).status, 403);
    isDemo = false; authStatus = 401; assert.equal((await request()).status, 401);
    assert.equal(upstreamCalls.length, count);
  } finally { await vite?.close(); backend.closeAllConnections(); upstream.closeAllConnections(); await Promise.all([new Promise(resolve => backend.close(resolve)), new Promise(resolve => upstream.close(resolve))]); }
});

test('development gateway rejects remote clients, missing bindings and unsafe upstream URL configuration', async () => {
  for (const url of ['file:///tmp/robot', 'http://u:p@robot', 'http://robot/path', 'http://robot?token=private']) assert.throws(() => robotDevProxy(url, 'http://backend', '3'));
  const req = { socket: { remoteAddress: '100.64.0.2' }, headers: {}, method: 'GET', url: '/robot-api/api/status' };
  const res = { setHeader() {}, end() {}, statusCode: 0 };
  const proxy = robotDevProxy('http://robot', 'http://backend', '3');
  await proxy.bypass(req, res, proxy); assert.equal(res.statusCode, 403);
  req.socket.remoteAddress = '127.0.0.1';
  const unbound = robotDevProxy('http://robot', 'http://backend', undefined);
  await unbound.bypass(req, res, unbound); assert.equal(res.statusCode, 503);
});
