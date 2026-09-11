import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import ts from 'typescript';
import { Window } from 'happy-dom';

const window = new Window();
globalThis.window = window;
globalThis.document = window.document;
globalThis.HTMLElement = window.HTMLElement;
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const { createElement, act } = await import('react');
const { createRoot } = await import('react-dom/client');
const moduleUrl = source => `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`;
const compile = source => ts.transpileModule(source, { compilerOptions: {
  target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext, jsx: ts.JsxEmit.ReactJSX,
} }).outputText;
const api = moduleUrl(compile((await readFile(new URL('../app/vocare-api.ts', import.meta.url), 'utf8')).replace('import.meta.env.VITE_API_BASE_URL', 'undefined')));
let component = compile(await readFile(new URL('../app/water-intake.tsx', import.meta.url), 'utf8'));
for (const [name, url] of Object.entries({
  'react': import.meta.resolve('react'),
  'react/jsx-runtime': import.meta.resolve('react/jsx-runtime'),
  './vocare-api': api,
  './water-intake-state': new URL('../app/water-intake-state.ts', import.meta.url).href,
})) component = component.replaceAll(`from "${name}"`, `from ${JSON.stringify(url)}`);
const { WaterIntake } = await import(moduleUrl(component));

test('rendered drinking form: presets, custom totals, errors, duplicate lock and labels', async () => {
  const container = document.createElement('div'); document.body.append(container);
  const root = createRoot(container);
  let total = null, fail = false, release, hold = false;
  const posts = [];
  globalThis.fetch = async (url, options = {}) => {
    if (options.method === 'POST') {
      const body = JSON.parse(options.body);
      posts.push(body);
      if (hold) await new Promise(resolve => { release = resolve; });
      if (fail) return new Response(JSON.stringify({ error: { message: '測試連線失敗' } }), { status: 500 });
      total = (total ?? 0) + body.amount_ml;
      return Response.json({ ...body, id: posts.length });
    }
    assert.match(String(url), /daily-summary\?date=/);
    return Response.json({ hydration_total_ml: total });
  };
  await act(async () => root.render(createElement(WaterIntake, {
    session: { accessToken: 'test', profileId: 1, role: 'senior' }, onAdded() {},
  })));
  assert.match(container.textContent, /尚無紀錄/);
  const input = container.querySelector('input');
  assert.equal(container.querySelector('label').htmlFor, input.id);
  assert.equal(input.inputMode, 'numeric');
  const enter = async value => act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(input, value);
    input.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  const submit = async () => act(async () => {
    container.querySelector('form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }));
  });
  for (const amount of [200, 300]) { await enter(String(amount)); await submit(); }
  assert.match(container.textContent, /今天已回報 500 ml/);
  assert.match(container.textContent, /已新增 300 ml，今日累積 500 ml/);
  assert.equal(input.value, '');
  assert.deepEqual(posts.map(p => p.amount_ml), [200, 300]);
  for (const amount of [150, 250, 350, 500]) {
    await act(async () => container.querySelector(`[aria-label="新增 ${amount} ml 飲水紀錄"]`).click());
    assert.equal(posts.at(-1).amount_ml, amount);
    assert.equal(posts.at(-1).category, 'hydration');
  }
  const count = posts.length;
  for (const invalid of ['', '0', '-1', '1.5', '文字', '2001']) {
    await enter(invalid); await submit();
    assert.equal(posts.length, count);
    assert.match(container.querySelector('[role=alert]').textContent, /1 至 2000/);
  }
  fail = true;
  await enter('300'); await submit();
  assert.equal(input.value, '300');
  assert.match(container.querySelector('[role=alert]').textContent, /飲水新增失敗/);
  assert.doesNotMatch(container.querySelector('#water-message').textContent, /已新增/);
  fail = false; hold = true;
  await act(async () => {
    const button = container.querySelector('[aria-label="新增 150 ml 飲水紀錄"]');
    button.click(); button.click();
  });
  assert.ok([...container.querySelectorAll('button')].every(button => button.disabled));
  assert.equal(posts.length, count + 2);
  await act(async () => { release(); });
  assert.ok([...container.querySelectorAll('button')].every(button => !button.disabled));
  await act(async () => root.unmount());
  window.happyDOM.abort();
});
