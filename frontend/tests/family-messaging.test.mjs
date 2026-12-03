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
let failParticipants, failMessageIds, holdMessageReads, messageReadReleases, pollCallback;
let invites, manages, callsStarted, handlerArgs;
const nativeSetInterval = window.setInterval.bind(window);
const nativeClearInterval = window.clearInterval.bind(window);
const session = {role:'senior',profileId:3,accessToken:'test'};
async function render(id=3) { await act(async()=>root.render(createElement(FamilyMessaging,{session,seniorId:id,onInvite:()=>{invites++;},onManageContacts:(...args)=>{manages++;handlerArgs.push(args);},onCall:(...args)=>{callsStarted++;handlerArgs.push(args);}}))); }
async function settle() { await act(async()=>{ await new Promise(resolve=>setTimeout(resolve,0)); }); }
async function poll() { assert.ok(pollCallback); await act(async()=>{ pollCallback(); await Promise.resolve(); }); }
async function click(name) { const buttons=[...host.querySelectorAll('button')];const b=buttons.find(b=>b.getAttribute('aria-label')===name||b.textContent.trim()===name)??buttons.find(b=>b.textContent.includes(name));assert.ok(b);await act(async()=>b.click()); }
async function input(text) { await act(async()=>{const el=host.querySelector('textarea');Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set.call(el,text);el.dispatchEvent(new window.Event('input',{bubbles:true}));}); }
const posts=()=>calls.filter(c=>c.options?.method==='POST');
const matchingCalls=fragment=>calls.filter(call=>String(call.url).includes(fragment));
test.beforeEach(()=>{
  calls=[];allowed=true;fail=false;hold=false;release=null;failParticipants=false;failMessageIds=new Set();holdMessageReads=false;messageReadReleases=[];pollCallback=null;invites=0;manages=0;callsStarted=0;handlerArgs=[];
  window.setInterval=(callback)=>{pollCallback=callback;return 1;};window.clearInterval=()=>{};
  messages={11:[{id:3,senior_id:3,family_member_id:11,sender_role:'family',content:'另一位兒子測試留言',created_at:'2026-10-01T03:00:00Z'}],8:[{id:1,senior_id:3,family_member_id:8,sender_role:'family',content:'兒子測試留言',created_at:'2026-10-01T01:00:00Z'}],9:[{id:2,senior_id:3,family_member_id:9,sender_role:'family',content:'女兒測試留言',created_at:'2026-10-01T02:00:00Z'}]};
  globalThis.fetch=async(url,options)=>{
    calls.push({url,options});
    if(url.includes('/memory-moments?'))return Response.json([]);
    if(url.includes('/family-members?'))return failParticipants?Response.json({}, {status:503}):Response.json([{id:8,name:'測試甲',relationship_label:'兒子'},{id:9,name:'測試乙',relationship_label:'女兒'},{id:11,name:'測試丙',relationship_label:'兒子'},{id:10,name:'未授權'}]);
    if(url.includes('/family-links/'))return failParticipants?Response.json({}, {status:503}):Response.json({can_use_messages:allowed&&!url.endsWith('/10')});
    if(url.endsWith('/seniors/3/family-avatars'))return Response.json([{family_member_id:8,has_avatar:true}]);
    if(url.includes('/seniors/3/family-avatars/8/image'))return new Response(new Blob(['synthetic-avatar'],{type:'image/png'}),{headers:{'Content-Type':'image/png'}});
    if(options?.method==='POST'){
      if(hold)await new Promise(r=>release=r);
      if(fail)return Response.json({}, {status:503});
      const data=JSON.parse(options.body);const row={...data,id:99,created_at:'2026-10-01T03:00:00Z'};messages[data.family_member_id].push(row);return Response.json(row);
    }
    const id=Number(new URL(url,'http://localhost').searchParams.get('family_member_id'));
    if(holdMessageReads)await new Promise(resolve=>messageReadReleases.push(resolve));
    if(failMessageIds.has(id))return Response.json({}, {status:503});
    return Response.json(messages[id]??[]);
  };
  host=document.createElement('div');document.body.append(host);root=createRoot(host);
});
test.afterEach(async()=>{holdMessageReads=false;messageReadReleases.splice(0).forEach(resolve=>resolve());await act(async()=>root.unmount());host.remove();await window.happyDOM.abort();window.setInterval=nativeSetInterval;window.clearInterval=nativeClearInterval;});
test('real bound authorized rooms keep names, relationships and separate histories; phone disabled',async()=>{
  await render();await settle();assert.doesNotMatch(host.textContent,/未授權|未讀/);
  assert.equal(host.querySelectorAll('.family-chat-person').length,3);
  assert.equal(host.querySelectorAll('.family-chat-quick-person').length,3);
  assert.ok(host.querySelector('.family-family-card'));
  assert.ok(host.querySelector('.family-quick-actions'));
  assert.ok(host.querySelector('.family-chat-list'));
  assert.ok(host.querySelector('.family-chat-stage'));
  assert.match(host.querySelector('.family-chat-stage').textContent,/家人快照|示意照片/);
  assert.match(host.querySelector('.family-chat > .family-chat-intro').textContent,/已連結 3 位家人|家人聯絡/);
  assert.equal(host.querySelector('.family-family-card .family-chat-intro'),null);
  assert.equal(host.querySelector('.family-family-card').getAttribute('aria-labelledby'),'family-list-title');
  assert.ok(host.querySelector('.family-chat-quick-person img'));
  const phone=host.querySelector('button[aria-label="打電話給兒子測試甲，通話功能尚未連線"]');assert.equal(phone.disabled,true);
  await act(async()=>phone.click());assert.equal(host.querySelector('textarea'),null);
  await click('測試甲');assert.match(host.querySelector('ol').textContent,/兒子測試留言/);assert.doesNotMatch(host.querySelector('ol').textContent,/女兒測試留言/);
  await click('測試乙');assert.match(host.querySelector('ol').textContent,/女兒測試留言/);
  assert.equal(host.querySelector('.family-chat-thread h2'),document.activeElement);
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
  assert.match(host.querySelector('.family-chat-thread h2').textContent,/測試乙/);assert.doesNotMatch(host.querySelector('ol').textContent,/甲的回覆/);assert.equal(host.querySelector('textarea').value,'');
});
test('revocation clears thread and draft; identity remount clears previous state',async()=>{
  await render();await click('測試甲');await input('未送出草稿');allowed=false;
  await act(async()=>window.dispatchEvent(new window.Event('focus')));
  assert.equal(host.querySelector('textarea'),null);assert.doesNotMatch(host.textContent,/兒子測試留言/);
  await render(4);assert.equal(host.querySelector('textarea'),null);
});

test('an in-flight message poll prevents an overlapping interval refresh',async()=>{
  await render();calls=[];holdMessageReads=true;
  await poll();assert.equal(messageReadReleases.length,3);assert.equal(matchingCalls('/messages?').length,3);
  await poll();assert.equal(messageReadReleases.length,3);assert.equal(matchingCalls('/messages?').length,3);
  holdMessageReads=false;await act(async()=>messageReadReleases.splice(0).forEach(resolve=>resolve()));
});
test('five-second polling refreshes only known messages, not participants or permissions',async()=>{
  await render();calls=[];await poll();await settle();
  assert.equal(matchingCalls('/messages?').length,3);
  assert.equal(matchingCalls('/family-members?').length,0);
  assert.equal(matchingCalls('/family-links/').length,0);
});
test('transient message failure retains rooms and messages, then clears notice on success',async()=>{
  await render();await click('測試甲');failMessageIds.add(8);calls=[];await poll();await settle();
  assert.equal(host.querySelectorAll('.family-chat-person').length,3);
  assert.match(host.querySelector('ol').textContent,/兒子測試留言/);
  assert.match(host.textContent,/部分留言暫時無法更新/);
  failMessageIds.clear();messages[8].push({id:5,senior_id:3,family_member_id:8,sender_role:'family',content:'重試後的新留言',created_at:'2026-10-01T04:00:00Z'});
  await poll();await settle();
  assert.match(host.querySelector('ol').textContent,/重試後的新留言/);
  assert.doesNotMatch(host.textContent,/部分留言暫時無法更新/);
});
test('initial participant or permission failure shows the full load failure',async()=>{
  failParticipants=true;await render();
  assert.match(host.textContent,/暫時無法載入家人留言/);
  assert.equal(host.querySelector('.family-chat-person'),null);
});
test('slow messages from an unmounted identity cannot restore the previous room data',async()=>{
  await render();holdMessageReads=true;await poll();assert.equal(messageReadReleases.length,3);
  holdMessageReads=false;await render(4);
  await act(async()=>messageReadReleases.splice(0).forEach(resolve=>resolve()));await settle();
  assert.doesNotMatch(host.textContent,/兒子測試留言|女兒測試留言|另一位兒子測試留言/);
});

test('four dashboard sections keep family invitation, contact management and honest unavailable modes distinct',async()=>{
  await render();
  assert.ok(host.querySelector('.family-family-card'));
  assert.ok(host.querySelector('.family-quick-actions'));
  assert.ok(host.querySelector('.family-chat-list'));
  assert.match(host.querySelector('.family-chat-stage').textContent,/家人快照.*示意/s);
  await click('邀請家人');assert.equal(invites,1);assert.equal(manages,0);
  await act(async()=>host.querySelector('.family-chat-add-contact').click());assert.equal(manages,1);assert.equal(invites,1);
  await act(async()=>[...host.querySelectorAll('.family-quick-actions button')].find(button=>button.textContent.includes('撥打電話')).click());
  assert.equal(callsStarted,1);
  // A click event must never reach the call flow as a contact search query ("text.replace is not a function").
  assert.deepEqual(handlerArgs,[[],[]]);
  await act(async()=>[...host.querySelectorAll('.family-quick-actions button')].find(button=>button.textContent.includes('視訊通話')).click());
  // 11-28: video is a labelled simulation (like the simulated phone call): it needs a chosen family member, never reaches them,
  // writes nothing, and closes cleanly.
  assert.match(host.querySelector('.family-contact-guidance').textContent,/請先選擇家人.*模擬視訊.*不會真的連到家人/s);
  assert.equal([...host.querySelectorAll('.family-contact-guidance button')].length,0);
  await act(async()=>host.querySelector('.family-chat-quick-person').click());
  assert.match(host.querySelector('.family-contact-guidance').textContent,/已選擇兒子測試甲/);
  assert.equal(host.querySelector('textarea'),null);
  const writesBefore=calls.filter(c=>c.options?.method&&c.options.method!=='GET').length;
  await click('開始視訊');
  const video=document.querySelector('.demo-video-dialog');
  assert.ok(video);
  assert.match(video.textContent,/模擬視訊，不會真的連到家人.*兒子測試甲.*響鈴中/s);
  assert.match(video.textContent,/這台裝置沒有可用的鏡頭/);
  await act(async()=>[...video.querySelectorAll('button')].find(b=>b.textContent.includes('模擬接通')).click());
  assert.match(document.querySelector('.demo-video-status').textContent,/通話中 00:00/);
  await act(async()=>[...document.querySelectorAll('.demo-video-dialog button')].find(b=>b.textContent.trim()==='掛斷').click());
  assert.match(document.querySelector('.demo-video-dialog').textContent,/沒有留下通話紀錄/);
  await act(async()=>[...document.querySelectorAll('.demo-video-dialog button')].find(b=>b.textContent.trim()==='完成').click());
  assert.equal(document.querySelector('.demo-video-dialog'),null);
  assert.equal(calls.filter(c=>c.options?.method&&c.options.method!=='GET').length,writesBefore);
  await act(async()=>[...host.querySelectorAll('.family-quick-actions button')].find(button=>button.textContent.includes('傳送訊息')).click());
  await act(async()=>host.querySelector('.family-chat-quick-person').click());
  assert.ok(host.querySelector('textarea'));
  await click('返回家人快照');
  assert.match(host.querySelector('.family-chat-stage').textContent,/家人快照.*示意/s);
});

test('family replies share the incoming bubble styling with separate source labels', async () => {
  const sources = ['human', 'ai_generated', 'ai_assisted', 'template', 'unknown', undefined];
  messages[8] = sources.map((source, index) => ({
    id: index + 10, senior_id: 3, family_member_id: 8, sender_role: 'family',
    content: '今天的花開得很漂亮。', created_at: '2026-11-02T02:30:00Z', source,
  }));
  messages[8].push({ id: 20, senior_id: 3, family_member_id: 8, sender_role: 'senior',
    content: '我剛剛也去看了。', created_at: '2026-11-02T02:31:00Z', source: 'human' });
  await render();
  await settle();
  await click('測試甲');
  const bubbles = [...host.querySelectorAll('.family-chat-messages li')];
  assert.deepEqual(bubbles.map(bubble => bubble.querySelector('.family-chat-message-source')?.textContent),
    [undefined, 'AI 代理', 'AI 輔助回覆', '系統回覆', undefined, undefined, undefined]);
  assert.ok(bubbles.slice(0, 6).every(bubble => bubble.className === 'family-chat-incoming'));
  assert.equal(bubbles[6].className, 'family-chat-own');
  assert.equal(bubbles[1].querySelector('time').textContent, bubbles[0].querySelector('time').textContent);
  assert.equal(posts().length, 0);
});
