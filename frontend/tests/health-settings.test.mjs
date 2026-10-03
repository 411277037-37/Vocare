import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { HealthSettingsForm } = await import(await clientModuleUrl('../app/health-settings-form.tsx'));
const { dailyWaterTarget, parseMeasurement } = await import(await clientModuleUrl('../app/health-settings-data.ts'));
test('one target formula validates actual weight and rounds decimals', () => {
  for (const value of [null, undefined, 0, -1, NaN, Infinity, 401, 9, true, '65']) assert.equal(dailyWaterTarget(value), null);
  assert.equal(dailyWaterTarget(65), 1625); assert.equal(dailyWaterTarget(65.5), 1638);
  assert.equal(parseMeasurement('65.5', 'weight'), 65.5);
  for (const value of ['', '0', '-1', 'abc', 'Infinity', '500', '65kg']) assert.equal(parseMeasurement(value, 'weight'), null);
});
test('owner form loads, validates, preserves failed input, blocks duplicate submits and permits retry', async () => {
  const container = document.createElement('div'); document.body.append(container); const root = createRoot(container);
  let calls = 0, rejectSave, resolveSave;
  const onSave = values => { calls++; assert.deepEqual(values, { height_cm: 170.5, weight_kg: 65.5, water_cup_ml: 200 }); return new Promise((resolve,reject) => { resolveSave=resolve; rejectSave=reject; }); };
  const settings = { height_cm: 170.5, weight_kg: 65.5 };
  try {
    await act(async () => root.render(createElement(HealthSettingsForm, { settings, onSave })));
    assert.deepEqual([...container.querySelectorAll('input')].map(i=>i.value), ['170.5','65.5']);
    const submit = () => container.querySelector('form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true}));
    await act(async () => { submit(); submit(); }); assert.equal(calls, 1); assert.equal(container.querySelector('button').disabled,true);
    await act(async () => rejectSave(new Error('private raw server details')));
    assert.match(container.textContent,/輸入仍保留/); assert.doesNotMatch(container.textContent,/private/);
    await act(async () => root.render(createElement(HealthSettingsForm, { settings: {height_cm:150,weight_kg:50}, onSave })));
    assert.equal(container.querySelectorAll('input')[1].value,'65.5');
    await act(async () => submit()); await act(async () => resolveSave());
    assert.equal(calls,2); assert.match(container.textContent,/已儲存/);
  } finally { await act(async()=>root.unmount()); container.remove(); }
});
test('empty measurements cannot submit and errors are linked to fields', async () => {
  const container=document.createElement('div'); const root=createRoot(container); let called=false;
  try {
    await act(async()=>root.render(createElement(HealthSettingsForm,{settings:{height_cm:null,weight_kg:null},onSave:async()=>{called=true;}})));
    await act(async()=>container.querySelector('form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})));
    assert.equal(called,false); assert.equal(container.querySelectorAll('[role=alert]').length,2);
    for(const input of container.querySelectorAll('input')) { assert.equal(input.getAttribute('aria-invalid'),'true'); assert.ok(container.querySelector(`[id="${input.getAttribute('aria-describedby')}"]`)); }
  } finally { await act(async()=>root.unmount()); }
});
test('invalid edited values never reach API; valid decimals use exact entered values', async () => {
  const container=document.createElement('div'); document.body.append(container); const root=createRoot(container); let calls=0;
  try {
    await act(async()=>root.render(createElement(HealthSettingsForm,{settings:{height_cm:170,weight_kg:65},onSave:async values=>{calls++;assert.deepEqual(values,{height_cm:170,weight_kg:65.555,water_cup_ml:200});}})));
    const weight=container.querySelectorAll('input')[1];
    for (const value of ['', '0', '-1', 'abc', '401', '9']) {
      await act(async()=>{ Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set.call(weight,value); weight.dispatchEvent(new window.Event('input',{bubbles:true})); });
      await act(async()=>container.querySelector('form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})));
      assert.equal(calls,0); assert.equal(weight.getAttribute('aria-invalid'),'true');
    }
    await act(async()=>{ Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set.call(weight,'65.555'); weight.dispatchEvent(new window.Event('input',{bubbles:true})); });
    await act(async()=>container.querySelector('form').dispatchEvent(new window.Event('submit',{bubbles:true,cancelable:true})));
    assert.equal(calls,1);
  } finally { await act(async()=>root.unmount()); container.remove(); }
});
test('cup choice saves without weight, persists on reload and rejects unsupported selection', async () => {
 const host=document.createElement('div');document.body.append(host);const root=createRoot(host);let saved={height_cm:null,weight_kg:null,water_cup_ml:200},calls=0;
 const render=key=>root.render(createElement(HealthSettingsForm,{key,settings:saved,onSave:async v=>{calls++;assert.deepEqual(Object.keys(v),['water_cup_ml']);saved={...saved,...v};}}));
 try {
  await act(async()=>render('a'));
  const select=host.querySelector('select');assert.equal(select.value,'200');assert.deepEqual([...select.options].map(o=>o.value),['150','200','240','250','300']);
  await act(async()=>{select.value='250';select.dispatchEvent(new window.Event('change',{bubbles:true}));});
  await act(async()=>[...host.querySelectorAll('button')].find(b=>b.textContent==='儲存水杯容量').click());
  assert.equal(calls,1);assert.equal(saved.water_cup_ml,250);
  await act(async()=>render('b'));assert.equal(host.querySelector('select').value,'250');
  await act(async()=>{host.querySelector('select').value='999';host.querySelector('select').dispatchEvent(new window.Event('change',{bubbles:true}));});
  await act(async()=>[...host.querySelectorAll('button')].find(b=>b.textContent==='儲存水杯容量').click());assert.equal(calls,1);
 } finally {await act(async()=>root.unmount());host.remove();}
});
