import test from 'node:test';
import assert from 'node:assert/strict';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
Object.assign(globalThis, {window, document:window.document, HTMLElement:window.HTMLElement, Node:window.Node, IS_REACT_ACT_ENVIRONMENT:true});
const {act, createElement} = await import('react');
const {createRoot} = await import('react-dom/client');
const {FamilyMessaging} = await import(await clientModuleUrl('../app/family-messaging.tsx'));
let root, host, calls, messages, allowed, fail, hold, release;
const session = {role:'senior',profileId:3,accessToken:'test'};
async function render(id=3) { await act(async()=>root.render(createElement(FamilyMessaging,{session,seniorId:id,onInvite:()=>{}}))); }
async function click(name) { const b=[...host.querySelectorAll('button')].find(b=>b.textContent.includes(name));assert.ok(b);await act(async()=>b.click()); }
async function input(text) { await act(async()=>{const el=host.querySelector('textarea');Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set.call(el,text);el.dispatchEvent(new window.Event('input',{bubbles:true}));}); }
const posts=()=>calls.filter(c=>c.options?.method==='POST');
test.beforeEach(()=>{
  calls=[];allowed=true;fail=false;hold=false;release=null;
  messages={11:[{id:3,senior_id:3,family_member_id:11,sender_role:'family',content:'另一位兒子測試留言',created_at:'2026-10-01T03:00:00Z'}],8:[{id:1,senior_id:3,family_member_id:8,sender_role:'family',content:'兒子測試留言',created_at:'2026-10-01T01:00:00Z'}],9:[{id:2,senior_id:3,family_member_id:9,sender_role:'family',content:'女兒測試留言',created_at:'2026-10-01T02:00:00Z'}]};
  globalThis.fetch=async(url,options)=>{
    calls.push({url,options});
    if(url.includes('/family-members?'))return Response.json([{id:8,name:'測試甲',relationship_label:'兒子'},{id:9,name:'測試乙',relationship_label:'女兒'},{id:11,name:'測試丙',relationship_label:'兒子'},{id:10,name:'未授權'}]);
    if(url.includes('/family-links/'))return Response.json({can_use_messages:allowed&&!url.endsWith('/10')});
    if(options?.method==='POST'){
      if(hold)await new Promise(r=>release=r);
      if(fail)return Response.json({}, {status:503});
      const data=JSON.parse(options.body);const row={...data,id:99,created_at:'2026-10-01T03:00:00Z'};messages[data.family_member_id].push(row);return Response.json(row);
    }
    const id=new URL(url,'http://localhost').searchParams.get('family_member_id');
    return Response.json(messages[id]??[]);
  };
  host=document.createElement('div');document.body.append(host);root=createRoot(host);
});
test.afterEach(async()=>{await act(async()=>root.unmount());host.remove();await window.happyDOM.abort();});
test('real bound authorized rooms keep names, relationships and separate histories; phone disabled',async()=>{
  await render();assert.doesNotMatch(host.textContent,/未授權|未讀/);
  assert.equal(host.querySelectorAll('.family-chat-person').length,3);
  const phone=host.querySelector('button[aria-label="打電話給兒子測試甲，通話功能尚未連線"]');assert.equal(phone.disabled,true);
  await act(async()=>phone.click());assert.equal(host.querySelector('textarea'),null);
  await click('測試甲');assert.match(host.querySelector('ol').textContent,/兒子測試留言/);assert.doesNotMatch(host.querySelector('ol').textContent,/女兒測試留言/);
  await click('測試乙');assert.match(host.querySelector('ol').textContent,/女兒測試留言/);
  assert.equal(host.querySelector('h2'),document.activeElement);
  await click('測試丙');assert.match(host.querySelector('ol').textContent,/另一位兒子測試留言/);assert.doesNotMatch(host.querySelector('ol').textContent,/女兒測試留言/);
});
test('empty message blocked; reply uses selected identity and persists after reload',async()=>{
  await render();await click('測試乙');assert.equal(host.querySelector('form button').disabled,true);
  await input('  ');await click('傳送');assert.equal(posts().length,0);
  await input('給女兒的合成回覆');await click('傳送');
  assert.deepEqual(JSON.parse(posts()[0].options.body),{senior_id:3,family_member_id:9,sender_role:'senior',content:'給女兒的合成回覆'});
  assert.equal(posts()[0].options.headers.Authorization,'Bearer test');
  assert.match(host.querySelector('ol').textContent,/給女兒的合成回覆/);
  await act(async()=>root.render(null));await render();await click('測試乙');assert.match(host.querySelector('ol').textContent,/給女兒的合成回覆/);
});
test('failed send preserves text and allows retry without false success',async()=>{
  await render();await click('測試甲');await input('合成回覆');fail=true;await click('傳送');
  assert.equal(host.querySelector('textarea').value,'合成回覆');assert.match(host.textContent,/無法確認是否送出/);assert.doesNotMatch(host.textContent,/已傳送/);
  fail=false;await click('傳送');assert.equal(posts().length,2);assert.equal(host.querySelector('textarea').value,'');assert.match(host.textContent,/已傳送/);
});
test('duplicate lock and switching rooms cannot send or apply replies to wrong family',async()=>{
  await render();await click('測試甲');await input('甲的回覆');hold=true;await click('傳送');await click('傳送');assert.equal(posts().length,1);
  await click('測試乙');await act(async()=>{hold=false;release();});
  assert.match(host.querySelector('h2').textContent,/測試乙/);assert.doesNotMatch(host.querySelector('ol').textContent,/甲的回覆/);assert.equal(host.querySelector('textarea').value,'');
});
test('revocation clears thread and draft; identity remount clears previous state',async()=>{
  await render();await click('測試甲');await input('未送出草稿');allowed=false;
  await act(async()=>window.dispatchEvent(new window.Event('focus')));
  assert.equal(host.querySelector('textarea'),null);assert.doesNotMatch(host.textContent,/兒子測試留言/);
  await render(4);assert.equal(host.querySelector('textarea'),null);
});

test('older slow GET cannot restore messages after a newer permission revocation', async()=>{
  await render();await click('測試甲');
  const originalFetch=globalThis.fetch;const pending=[];let pause=true;
  globalThis.fetch=async(url,options)=>{
    const response=await originalFetch(url,options);
    if(pause&&String(url).includes('/messages?'))await new Promise(resolve=>pending.push(resolve));
    return response;
  };
  await act(async()=>window.dispatchEvent(new window.Event('focus')));
  assert.equal(pending.length,3);
  pause=false;allowed=false;await act(async()=>window.dispatchEvent(new window.Event('focus')));
  assert.equal(host.querySelector('textarea'),null);
  await act(async()=>pending.forEach(resolve=>resolve()));
  assert.equal(host.querySelector('.family-chat-person'),null);assert.doesNotMatch(host.textContent,/兒子測試留言|女兒測試留言/);
});
