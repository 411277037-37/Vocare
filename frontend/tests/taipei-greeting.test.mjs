import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { clientModuleUrl } from './client-modules.mjs';

const { getGreetingForTaipeiTime } = await import(await clientModuleUrl('../app/taipei-greeting.ts'));

const cases = [
  ['09:00', '2026-10-06T01:00:00.000Z', '早安'],
  ['14:00', '2026-10-06T06:00:00.000Z', '午安'],
  ['20:00', '2026-10-06T12:00:00.000Z', '晚安'],
  ['02:00', '2026-10-05T18:00:00.000Z', '晚安'],
];

for (const [taipeiTime, instant, expected] of cases) {
  test(`Asia/Taipei ${taipeiTime} uses ${expected}`, () => {
    assert.equal(getGreetingForTaipeiTime(new Date(instant)), expected);
  });
}

test('the senior account greeting keeps the authenticated session name', async () => {
  const account = await readFile(new URL('../app/auth-gate.tsx', import.meta.url), 'utf8');
  assert.match(account, /session\.role === "senior"[\s\S]*\{greeting\}，\{session\.name\}/);
  assert.match(account, /className="account-menu-summary"/);
  assert.doesNotMatch(account, /午安，\{session\.name\}/);
});
