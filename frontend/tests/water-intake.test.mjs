import assert from 'node:assert/strict';
import test from 'node:test';
import { createWaterSubmission, parseWaterAmount, WATER_PRESETS } from '../app/water-intake-state.ts';

for (const amount of [...WATER_PRESETS, 200, 300, 1, 2000]) {
  test(`submits ${amount} ml and confirms server total`, async () => {
    const calls = [], states = [];
    await createWaterSubmission()(String(amount), async n => calls.push(n), async () => 500, s => states.push(s));
    assert.deepEqual(calls, [amount]);
    assert.equal(states.at(-1).message, `已新增 ${amount} ml，今日累積 500 ml`);
    assert.equal(states.at(-1).success, true);
  });
}
for (const value of ['', ' ', '0', '-1', '1.5', 'abc', '2001', '1e2', ' 200 ']) {
  test(`rejects invalid input ${JSON.stringify(value)} before API`, async () => {
    assert.throws(() => parseWaterAmount(value));
    let called = false, state;
    await createWaterSubmission()(value, async () => { called = true; }, async () => 0, s => { state = s; });
    assert.equal(called, false);
    assert.equal(state.success, false);
    assert.match(state.message, /1 至 2000/);
  });
}
test('API failure preserves input and never confirms success', async () => {
  let input = '300'; const states = [];
  await createWaterSubmission()(input, async () => { throw Error('offline'); }, async () => assert.fail(), s => {
    states.push(s); if (s.success) input = '';
  });
  assert.equal(input, '300');
  assert.ok(states.every(s => !s.success));
  assert.match(states.at(-1).message, /飲水新增失敗/);
});
test('rapid clicks create only one record', async () => {
  let release, count = 0;
  const pending = new Promise(resolve => { release = resolve; });
  const submit = createWaterSubmission();
  const create = async () => { count++; await pending; };
  const first = submit('200', create, async () => 200, () => {});
  await submit('200', create, async () => 200, () => {});
  release(); await first;
  assert.equal(count, 1);
});
test('summary retry never inserts the committed drink again', async () => {
  let count = 0, state;
  const submit = createWaterSubmission();
  const create = async () => { count++; };
  await submit('200', create, async () => { throw Error('offline'); }, s => { state = s; });
  assert.equal(state.success, false);
  await submit('200', create, async () => 500, s => { state = s; });
  assert.equal(count, 1);
  assert.equal(state.success, true);
});
test('other life reports contain no hydration writes', async () => {
  const { readFile } = await import('node:fs/promises');
  const page = await readFile(new URL('../app/page.tsx', import.meta.url), 'utf8');
  const save = page.slice(page.indexOf('async function saveLifeReport()'), page.indexOf('async function updateMedicine('));
  assert.doesNotMatch(save, /hydration|amount_ml/);
  assert.match(save, /category: "meal"/);
  assert.match(save, /category: "sleep"/);
  assert.match(save, /category: "discomfort"/);
});
