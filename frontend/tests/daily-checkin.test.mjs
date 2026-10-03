import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
Object.assign(globalThis,{window,document:window.document,HTMLElement:window.HTMLElement,Node:window.Node,IS_REACT_ACT_ENVIRONMENT:true});
const {act,createElement}=await import('react');
const {createRoot}=await import('react-dom/client');
const {DailyCheckin}=await import(await clientModuleUrl('../app/daily-checkin.tsx'));
const session={accessToken:'synthetic-token',profileId:3,role:'senior'};
let host,root,data,calls,status,held,readRelease;
const button=label=>[...host.querySelectorAll('button')].find(b=>b.textContent===label);
const choose=async label=>act(async()=>button(label).click());
const mount=async()=>act(async()=>root.render(createElement(DailyCheckin,{session,seniorId:3})));
test.beforeEach(()=>{
 host=document.createElement('div');document.body.append(host);root=createRoot(host);
 data={senior_id:3,report_date:'2026-10-02',day_ends_at:new Date(Date.now()+3600000).toISOString(),sleep_status:null,physical_status:null,has_eaten:null};
 calls=[];status=200;held=null;readRelease=null;
 globalThis.fetch=async(url,options)=>{
  calls.push({url:String(url),options});
  if(options.method==='PATCH') {
   const changes=JSON.parse(options.body);const snapshot={...data,...changes};
   if(held) await held(changes);
   if(status!==200)return Response.json({private:'sensitive raw failure'},{status});
   data={...data,...changes};return Response.json(snapshot);
  }
  const snapshot={...data};
  if(readRelease)await new Promise(resolve=>{readRelease.resolve=resolve;});
  return Response.json(snapshot);
 };
});
test.afterEach(async()=>{await act(async()=>root.unmount());host.remove();});
test('all eight options render with no invented choices; owner URL and partial body are correct',async()=>{
 await mount();assert.equal(host.querySelectorAll('fieldset').length,3);assert.equal(host.querySelectorAll('button[aria-pressed]').length,8);
 assert.equal(host.querySelectorAll('[aria-pressed=true]').length,0);
 await choose('很好');await choose('舒服');await choose('還沒吃');
 assert.equal(host.querySelectorAll('[aria-pressed=true]').length,3);
 assert.equal(button('還沒吃').getAttribute('aria-pressed'),'true');
 const patches=calls.filter(c=>c.options.method==='PATCH');
 assert.deepEqual(patches.map(c=>JSON.parse(c.options.body)),[{sleep_status:'good'},{physical_status:'good'},{has_eaten:false}]);
 assert.ok(patches.every(c=>c.url==='/api/v1/seniors/3/daily-self-report'&&c.options.headers.Authorization==='Bearer synthetic-token'));
 await choose('普通');assert.equal(button('很好').getAttribute('aria-pressed'),'false');assert.equal(button('舒服').getAttribute('aria-pressed'),'true');
 assert.ok(button('普通').querySelector('svg[aria-hidden=true]'));
});
test('saved answers load; failure preserves last success, displays safe error and permits retry',async()=>{
 data.sleep_status='good';await mount();assert.equal(button('很好').getAttribute('aria-pressed'),'true');
 status=503;await choose('不好');assert.equal(button('很好').getAttribute('aria-pressed'),'true');assert.equal(button('不好').getAttribute('aria-pressed'),'false');
 assert.match(host.textContent,/儲存失敗，請再試一次/);assert.doesNotMatch(host.textContent,/sensitive|raw failure/);
 status=200;await choose('不好');assert.equal(button('不好').getAttribute('aria-pressed'),'true');
});
test('one row prevents duplicate writes; out-of-order other-row response cannot replace saved choices',async()=>{
 await mount();let release;held=changes=>changes.sleep_status?new Promise(resolve=>{release=resolve;}):Promise.resolve();
 await act(async()=>{button('很好').click();button('很好').click();});
 assert.equal(calls.filter(c=>c.options.method==='PATCH').length,1);assert.match(host.textContent,/儲存中/);
 await choose('舒服');await choose('有吃飯');await act(async()=>release());
 assert.equal(button('很好').getAttribute('aria-pressed'),'true');assert.equal(button('舒服').getAttribute('aria-pressed'),'true');assert.equal(button('有吃飯').getAttribute('aria-pressed'),'true');
});
test('slow earlier GET cannot replace a later successful selection',async()=>{
 await mount();readRelease={};await act(async()=>window.dispatchEvent(new window.Event('focus')));assert.ok(readRelease.resolve);
 await choose('普通');await act(async()=>readRelease.resolve());assert.equal(button('普通').getAttribute('aria-pressed'),'true');
});
test('day rollover clears yesterday before loading new day; unmount discards outstanding response',async()=>{
 data.sleep_status='good';await mount();const now=Date.now;const future=Date.parse(data.day_ends_at)+1;
 try {
  Date.now=()=>future;data={...data,report_date:'2026-10-03',day_ends_at:new Date(future+86400000).toISOString(),sleep_status:null};
  await act(async()=>window.dispatchEvent(new window.Event('focus')));
  assert.equal(host.querySelectorAll('[aria-pressed=true]').length,0);
  let release;held=()=>new Promise(resolve=>{release=resolve;});await choose('很好');
  await act(async()=>root.render(null));await act(async()=>release());assert.equal(host.textContent,'');
 }finally{Date.now=now;}
});

test('token refresh preserves an in-flight write and releases its row when complete',async()=>{
 await mount();let release;held=()=>new Promise(resolve=>{release=resolve;});
 await choose('很好');
 await act(async()=>root.render(createElement(DailyCheckin,{session:{...session,accessToken:'rotated-synthetic-token'},seniorId:3})));
 await act(async()=>release());
 assert.equal(button('很好').getAttribute('aria-pressed'),'true');
 assert.equal(button('很好').closest('fieldset').disabled,false);
 held=null;await choose('舒服');
 assert.equal(calls.filter(c=>c.options.method==='PATCH').at(-1).options.headers.Authorization,'Bearer rotated-synthetic-token');
});
