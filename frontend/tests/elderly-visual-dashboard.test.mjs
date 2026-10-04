import assert from 'node:assert/strict';
import test from 'node:test';
import { readFile } from 'node:fs/promises';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const data = await import(await clientModuleUrl('../app/elderly-visual-data.ts'));
const ui = await import(await clientModuleUrl('../app/elderly-care-visual-summary.tsx'));
const document = new Window().document;
function render(Component, props) {
  const host = document.createElement('div'); host.innerHTML = renderToStaticMarkup(createElement(Component, props)); return host;
}
const plan = { id: 1, active: true, name: 'Synthetic medication', reminder_times: ['20:00', '08:00', '12:00', '15:00', '18:00'] };
test('no target: true ml, no invented percent, progressbar or water level', () => {
  const el = render(ui.WaterSummaryOrb, { amount: 300 });
  assert.match(el.textContent, /今天已喝 1.5 杯/); assert.match(el.textContent, /300 ml/); assert.match(el.textContent, /填寫體重/);
  assert.doesNotMatch(el.textContent, /%|2000|2,000/); assert.equal(el.querySelector('[role=progressbar]'), null);
  assert.equal(el.querySelector('.elder-visual-water-level'), null);
});
test('valid target: 300/2000 = 15%, truthful accessible range and remaining', () => {
  assert.deepEqual(data.waterProgress(300, 2000), { percent: 15, fillRatio: .15, remaining: 1700, exceeded: 0, reached: false });
  const el = render(ui.WaterSummaryOrb, { amount: 300, goal: 2000 });
  const bar = el.querySelector('[role=progressbar]');
  assert.equal(bar.getAttribute('aria-valuenow'), '300'); assert.equal(bar.getAttribute('aria-valuemin'), '0'); assert.equal(bar.getAttribute('aria-valuemax'), '2000');
  assert.match(bar.getAttribute('aria-label'), /300／2,000 ml/);
  assert.match(el.querySelector('.elder-visual-water-level').getAttribute('style'), /15%/);
});
for (const [amount, goal] of [[null, 2000], [-1, 2000], [300, 0], [300, -1], [NaN, 2000], [300, Infinity], [undefined, undefined]]) test(`invalid or missing water values remain indeterminate: ${String(amount)}, ${String(goal)}`, () => {
  assert.equal(data.waterProgress(amount, goal), null);
  const el = render(ui.WaterSummaryOrb, { amount, goal });
  assert.equal(el.querySelector('[role=progressbar]'), null); assert.doesNotMatch(el.textContent, /NaN|Infinity/);
});
test('zero and exceeded target keep truthful numbers but clamp visual level', () => {
  assert.equal(data.waterProgress(0, 2000).percent, 0);
  assert.deepEqual(data.waterProgress(2500, 2000), { percent: 100, fillRatio: 1, remaining: 0, exceeded: 500, reached: true });
  const el = render(ui.WaterSummaryOrb, { amount: 2500, goal: 2000 });
  assert.match(el.textContent, /2,500/); assert.match(el.textContent, /已達標/);
  assert.equal(el.querySelector('[role=progressbar]').getAttribute('aria-valuenow'), '2000');
});
test('timeline merges real plan times and records, deduplicates and sorts AM/PM correctly', () => {
  const entries = data.medicationTimeline([plan], [{ id: 1, name: plan.name, time: '下午8:00', status: 'taken' }]);
  assert.deepEqual(entries.map(entry => entry.time), ['08:00', '12:00', '15:00', '18:00', '20:00']);
  assert.equal(entries.at(-1).status, 'taken'); assert.equal(data.clockTime('上午12:00'), '00:00');
  assert.equal(data.clockTime('下午12:00'), '12:00'); assert.equal(data.clockTime('25:00'), null);
});
test('five medication states each have both icon and visible text', () => {
  const statuses = ['taken', 'pending', 'snoozed', 'skipped', 'missed'];
  const records = statuses.map((status, i) => ({ id: 1, name: plan.name, time: ['08:00', '12:00', '15:00', '18:00', '20:00'][i], status }));
  const el = render(ui.MedicationTimeline, { plans: [plan], records });
  assert.match(el.textContent, /1／5/);
  for (const [i, row] of [...el.querySelectorAll('li')].entries()) { assert.ok(row.querySelector('svg[aria-hidden=true]')); assert.match(row.textContent, new RegExp(data.doseLabels[statuses[i]])); }
});
test('empty medication and activity show no fictional records or rings', () => {
  const el = render(ui.MedicationTimeline, { plans: [], records: [] }); assert.match(el.textContent, /沒有用藥計畫/); assert.equal(el.querySelector('li'), null);
  const activity = render(ui.ActivityEmptyState); assert.match(activity.textContent, /尚無活動資料/); assert.match(activity.textContent, /未提供步數或活動分鐘數/);
  assert.doesNotMatch(activity.textContent, /\d|%/); assert.equal(activity.querySelector('[role=progressbar]'), null);
});
test('sleep gaps are neither filled nor connected; supplied values remain unchanged', () => {
  const days = [{ date: '2026-09-01', sleep_hours: 6 }, { date: '2026-09-02', sleep_hours: 7 }, { date: '2026-09-03', sleep_hours: null }, { date: '2026-09-04', sleep_hours: 8 }, { date: '2026-09-06', sleep_hours: 5 }];
  assert.deepEqual(data.sleepSeries(days).segments.map(s => s.length), [2, 1, 1]);
  const el = render(ui.SleepTrend, { days }); assert.equal(el.querySelectorAll('polyline').length, 1); assert.equal(el.querySelectorAll('circle').length, 4);
  assert.match(el.querySelector('title').textContent, /本人回報/); assert.match(el.querySelector('desc').textContent, /缺漏日期不連線/);
  assert.doesNotMatch(el.textContent, /09\/05/); assert.match(el.textContent, /非裝置量測/);
});
test('one sleep record is a number, empty data has no invented line', () => {
  const el = render(ui.SleepTrend, { days: [{ date: '2026-09-02', sleep_hours: 6.5 }] }); assert.equal(el.querySelector('svg'), null); assert.match(el.textContent, /6.5 小時/);
  assert.match(render(ui.SleepTrend, { days: [] }).textContent, /尚無睡眠回報/);
});
test('invalid sleep dates and values never become measurements', () => {
  assert.equal(data.sleepSeries([{ date: 'invalid', sleep_hours: 8 }, { date: '2026-02-30', sleep_hours: 6 }]).days.length, 0);
  assert.equal(data.sleepSeries([{ date: '2026-09-01', sleep_hours: -1 }, { date: '2026-09-02', sleep_hours: 25 }]).latest, null);
});
test('loading and error do not render stale supplied records', () => {
  for (const status of ['connecting', 'error']) {
    const el = render(ui.ElderlyCareVisualSummary, { status, summary: { hydration_total_ml: 1234 }, trend: null, plans: [plan], records: [] });
    assert.doesNotMatch(el.textContent, /1234|1,234|Synthetic/); assert.ok(el.querySelector('[role=status]'));
  }
});
test('scoped stylesheet never targets outer layout or asks for scaling', async () => {
  const css = await readFile(new URL('../app/elderly-visual-dashboard.css', import.meta.url), 'utf8');
  assert.doesNotMatch(css, /\.sidebar|\.dashboard-shell|\.content-inner|transform\s*:|zoom\s*:/);
  assert.match(css, /@container/); assert.match(css, /minmax\(0, 1fr\)/); assert.match(css, /prefers-reduced-motion/);
});
test('water levels increase from empty through half, full and overflow with truthful excess text', () => {
  for (const [amount, ratio] of [[0,0],[300,.15],[1000,.5],[2000,1],[2500,1]]) {
    const el=render(ui.WaterSummaryOrb,{amount,goal:2000});
    assert.equal(data.waterProgress(amount,2000).fillRatio,ratio);
    assert.equal(el.querySelector('.elder-visual-orb').getAttribute('data-fill-ratio'),String(ratio));
    assert.match(el.querySelector('.elder-visual-water-level').getAttribute('style'),new RegExp(`${ratio*100}%`));
    if(amount>2000) assert.match(el.textContent,/超過目標 500 ml/);
  }
});

test('known target with missing drink data remains visible without invented progress', () => {
  const el=render(ui.WaterSummaryOrb,{amount:null,goal:1625});
  assert.match(el.textContent,/每日目標 1,625 ml/);
  assert.match(el.textContent,/尚無飲水回報/);
  assert.doesNotMatch(el.textContent,/填寫體重/);
  assert.equal(el.querySelector('[role=progressbar]'),null);
});
test('today overview keeps real water and medication cards but removes activity and sleep-hour cards', () => {
  const el=render(ui.ElderlyCareVisualSummary,{status:'connected',summary:{hydration_total_ml:300},trend:{days:[{date:'2026-10-01',sleep_hours:7.5}]},plans:[],records:[]});
  assert.ok(el.querySelector('[aria-label="今日飲水摘要"]'));
  assert.ok(el.querySelector('[aria-label="今日用藥時序"]'));
  assert.equal(el.querySelector('[aria-label="活動量摘要"]'),null);
  assert.equal(el.querySelector('[aria-label="本人回報睡眠摘要"]'),null);
  assert.doesNotMatch(el.textContent,/7.5|尚無活動資料|本人回報睡眠/);
});
