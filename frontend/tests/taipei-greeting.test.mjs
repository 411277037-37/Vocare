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

test('the senior overview keeps the Taipei greeting with the senior name', async () => {
  const page = await readFile(new URL('../app/page.tsx', import.meta.url), 'utf8');
  assert.match(page, /const greeting = useTaipeiGreeting\(\)/);
  assert.match(page, /className="today-overview-greeting">\{greeting\}，\{seniorName\}/);
});
