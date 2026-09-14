import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { productionApiUrl, productionFrameworkBases } from '../build/production-policy.mjs';
import { checkArtifact } from '../scripts/check-production-artifact.mjs';
const publicConfig = { VITE_API_BASE_URL: 'https://api.example.com/api/v1' };
test('production requires explicit HTTPS API; local proxy remains available', () => {
  assert.equal(productionApiUrl({}, false), '/api/v1');
  assert.equal(productionApiUrl({ VITE_API_BASE_URL: 'http://localhost:8000/api/v1' }, false), 'http://localhost:8000/api/v1');
  for (const value of [undefined, '', 'http://api.example.com/api/v1', 'https://localhost/api/v1', 'https://127.0.0.1/api/v1', 'https://u:p@api.example.com/api/v1', 'https://api.example.com/api/v1?key=value']) {
    assert.throws(() => productionApiUrl({ VITE_API_BASE_URL: value }, true));
  }
  assert.equal(productionApiUrl(publicConfig, true), publicConfig.VITE_API_BASE_URL);
  assert.throws(() => productionApiUrl({ ...publicConfig, VITE_JWT_SECRET: 'fixture' }, true));
});
test('artifact checker catches loopback, secret names and runtime secret values', async () => {
  const root = await mkdtemp(join(tmpdir(), 'vocare-artifact-'));
  try {
    for (const bad of ['localhost', '127.0.0.1', 'OPENAI_API_KEY', 'JWT_SECRET', 'SMTP_PASSWORD', 'DATABASE_URL', 'ephemeral-fixture-value']) {
      await writeFile(join(root, 'app.js'), publicConfig.VITE_API_BASE_URL + bad);
      await assert.rejects(checkArtifact(root, { ...publicConfig, JWT_SECRET: 'ephemeral-fixture-value' }));
    }
    await writeFile(join(root, 'app.js'), publicConfig.VITE_API_BASE_URL);
    await checkArtifact(root, publicConfig);
  } finally { await rm(root, { recursive: true, force: true }); }
});

test('framework normalization cannot hide application loopback URLs', () => {
  const plugin = productionFrameworkBases();
  const source = 'const base = "http://localhost";';
  assert.equal(plugin.transform(source, '/project/app/example.ts'), null);
  assert.doesNotMatch(plugin.transform(source, '/project/node_modules/vinext/dist/shims/server.js').code, /localhost/);
});
