import test from 'node:test';
import assert from 'node:assert/strict';
import {Window} from 'happy-dom';
import {clientModuleUrl} from './client-modules.mjs';
const window=new Window();Object.assign(globalThis,{window,document:window.document,HTMLElement:window.HTMLElement,Node:window.Node,IS_REACT_ACT_ENVIRONMENT:true});
const {act,createElement}=await import('react');const {createRoot}=await import('react-dom/client');
const {FamilyContactSettings}=await import(await clientModuleUrl('../app/family-contact-settings.tsx'));
const {FamilyHelpRequest}=await import(await clientModuleUrl('../app/family-help-request.tsx'));
const {vocareApi}=await import(await clientModuleUrl('../app/vocare-api.ts'));
const session={role:'senior',profileId:3,accessToken:'synthetic'};
let root,host,links,calls,patchFail,messageFail,recordFail,held,release;
const members=[{id:8,name:'合成甲',relationship_label:'兒子'},{id:9,name:'合成乙',relationship_label:'女兒'},{id:10,name:'合成丙',relationship_label:'兒子'}];
test.beforeEach(()=>{
 host=document.createElement('div');document.body.append(host);root=createRoot(host);
 links=Object.fromEntries(members.map(m=>[m.id,{senior_id:3,family_member_id:m.id,can_use_messages:true,can_view_health:false,emergency_priority:null}]));calls=[];patchFail=false;messageFail=false;recordFail=false;held=false;release=null;
 globalThis.fetch=async(url,options)=>{calls.push({url,options});
  if(url.includes('family-members?'))return Response.json(members);
  if(url.includes('family-links/')){const id=Number(url.split('/').at(-1));if(options?.method==='PATCH'){
    if(patchFail)return Response.json({}, {status:503});const changes=JSON.parse(options.body);
    if(changes.emergency_priority)for(const link of Object.values(links))if(link.emergency_priority===changes.emergency_priority)link.emergency_priority=null;
    links[id]={...links[id],...changes};
  }return Response.json({...links[id]});}
  if(url.endsWith('/check-ins')){if(recordFail)return Response.json({}, {status:503});return Response.json({id:1});}
  if(url.endsWith('/messages')){if(held)await new Promise(r=>release=r);return Response.json({id:1},{status:messageFail?503:201});}
  return Response.json([]);
 };
});
test.afterEach(async()=>{await act(async()=>root.unmount());host.remove();await window.happyDOM.abort();});
async function renderSettings(){await act(async()=>root.render(createElement(FamilyContactSettings,{session,seniorId:3,options:[{key:'can_view_health',title:'健康與用藥',copy:'查看用藥'}],groups:[{id:'daily',title:'日常照護',keys:['can_view_health']}],onSave:(id,changes)=>vocareApi.updateFamilyLink(session,3,id,changes),onInvite:()=>{}})));}
async function select(element,value){await act(async()=>{element.value=value;element.dispatchEvent(new window.Event('change',{bubbles:true}));});}
async function click(name){const b=[...host.querySelectorAll('button')].find(b=>b.textContent.includes(name));assert.ok(b,name);await act(async()=>b.click());}
async function help(){await act(async()=>root.render(createElement(FamilyHelpRequest,{session,seniorId:3,onBack:()=>{}})));}
const posts=()=>calls.filter(c=>c.options?.method==='POST');
test('master-detail switches families; permissions persist and rank replacement clears conflicts only',async()=>{
 await renderSettings();
 const detail=()=>host.querySelector('.family-settings-person');
 const choose=async name=>{const button=[...host.querySelectorAll('.family-settings-list button')].find(item=>item.textContent.includes(name));assert.ok(button,name);await act(async()=>button.click());};
 assert.equal(host.querySelectorAll('.family-settings-person').length,1);
 await act(async()=>detail().querySelector('.permission-group-toggle').click());
 await act(async()=>detail().querySelector('[aria-pressed]').click());
 assert.equal(links[8].can_view_health,true);assert.equal(links[9].can_view_health,false);assert.equal(links[10].can_view_health,false);
 await select(detail().querySelector('select'),'1');
 await choose('合成乙');await select(detail().querySelector('select'),'2');
 await choose('合成丙');await select(detail().querySelector('select'),'1');
 assert.deepEqual([links[8].emergency_priority,links[9].emergency_priority,links[10].emergency_priority],[null,2,1]);
 await select(detail().querySelector('select'),'2');
 assert.deepEqual([links[8].emergency_priority,links[9].emergency_priority,links[10].emergency_priority],[null,null,2]);
 await act(async()=>root.render(null));await renderSettings();await choose('合成丙');assert.equal(detail().querySelector('select').value,'2');
});
test('failed rank save preserves saved selection and explains no change',async()=>{
 links[8].emergency_priority=1;await renderSettings();patchFail=true;
 await select(host.querySelector('select'),'2');assert.equal(host.querySelector('select').value,'1');assert.match(host.textContent,/設定沒有變更/);
});
test('primary selection sends one safety record and only its specified message after confirmation',async()=>{
 links[9].emergency_priority=1;links[8].emergency_priority=2;await help();assert.equal(host.querySelector('select').value,'9');assert.equal(posts().length,0);assert.match(host.textContent,/主要緊急聯絡人：合成乙（女兒）/);
 held=true;await click('確認通知家人');await click('確認通知家人');assert.doesNotMatch(host.textContent,/已通知/);
 await act(async()=>{held=false;release();});
 assert.equal(posts().length,2);assert.equal(JSON.parse(posts()[1].options.body).family_member_id,9);assert.match(host.textContent,/已記錄求助，並已傳送訊息給合成乙/);
});
test('backup alone is explicit and no priority never defaults to first family',async()=>{
 links[10].emergency_priority=2;await help();assert.equal(host.querySelector('select').value,'10');assert.match(host.textContent,/備用緊急聯絡人/);
 await act(async()=>root.render(null));links[10].emergency_priority=null;await help();assert.equal(host.querySelector('select').value,'');assert.equal(host.querySelector('button').disabled,true);
 await select(host.querySelector('select'),'8');await click('確認通知家人');assert.equal(JSON.parse(posts()[1].options.body).family_member_id,8);
});
test('partial failure never claims notified and does not repeat successful safety record',async()=>{
 links[8].emergency_priority=1;messageFail=true;await help();await click('確認通知家人');assert.match(host.textContent,/求助已記錄，但無法確認家人是否收到，請直接聯絡身邊的人/);assert.doesNotMatch(host.textContent,/已通知/);await click('確認通知家人');assert.equal(posts().length,2);
});
test('safety and message results are independent; denied messaging still records safety',async()=>{
 links[8].emergency_priority=1;recordFail=true;await help();await click('確認通知家人');assert.equal(posts().length,2);assert.match(host.textContent,/訊息已傳送.*無法確認求助紀錄/);
 await act(async()=>root.render(null));recordFail=false;links[8].can_use_messages=false;calls=[];await help();await click('確認通知家人');assert.equal(posts().length,1);assert.ok(posts()[0].url.endsWith('/check-ins'));assert.match(host.textContent,/求助已記錄，但目前無法傳送訊息給合成甲/);
});

test('unmount during safety write prevents later message and stale success', async()=>{
 links[8].emergency_priority=1;
 const original=globalThis.fetch;let finish;
 globalThis.fetch=async(url,options)=>{if(url.endsWith('/check-ins')){calls.push({url,options});await new Promise(resolve=>finish=resolve);return Response.json({id:1});}return original(url,options);};
 await help();await click('確認通知家人');assert.ok(finish);
 await act(async()=>root.render(null));
 await act(async()=>finish());
 assert.equal(posts().length,1);assert.equal(host.textContent,'');
});

test('old family load cannot replace a different senior session',async()=>{
 const original=globalThis.fetch;let finish;
 globalThis.fetch=async(url,options)=>{if(url.includes('family-members?senior_id=3')){await new Promise(resolve=>finish=resolve);return Response.json(members);}if(url.includes('family-members?senior_id=4'))return Response.json([]);return original(url,options);};
 await help();
 await act(async()=>root.render(createElement(FamilyHelpRequest,{session:{...session,profileId:4},seniorId:4,onBack:()=>{}})));
 await act(async()=>finish());
 assert.match(host.textContent,/目前沒有已連結的家人/);assert.doesNotMatch(host.textContent,/合成甲|合成乙|合成丙/);
});

test('failed permission lookup cannot prevent safety recording',async()=>{
 links[8].emergency_priority=1;await help();const original=globalThis.fetch;
 globalThis.fetch=async(url,options)=>url.includes('family-links/')?Response.json({}, {status:403}):original(url,options);
 await click('確認通知家人');assert.equal(posts().length,1);assert.ok(posts()[0].url.endsWith('/check-ins'));
 assert.match(host.textContent,/求助已記錄，但無法確認家人是否收到/);
});
