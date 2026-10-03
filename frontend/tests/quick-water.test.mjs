import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window();
Object.assign(globalThis,{window,document:window.document,HTMLElement:window.HTMLElement,Node:window.Node,IS_REACT_ACT_ENVIRONMENT:true});
const {act,createElement}=await import('react');
const {createRoot}=await import('react-dom/client');
const {QuickWater}=await import(await clientModuleUrl('../app/quick-water.tsx'));
const {cups,cupSize,validCup}=await import(await clientModuleUrl('../app/water-cups.ts'));
const session={accessToken:'synthetic-water',profileId:3,role:'senior'};
let host,root,total,rows,calls,fail,hold,holdRead;
const button=label=>[...host.querySelectorAll('button')].find(b=>b.textContent===label);
const choose=async label=>act(async()=>button(label).click());
const snapshot=()=>({senior_id:3,total_ml:total,undo_id:rows.at(-1)?.id??null,report_date:'2026-10-02',day_ends_at:new Date(Date.now()+3600000).toISOString()});
const mount=async(size=200)=>act(async()=>root.render(createElement(QuickWater,{session,size,render:(amount,controls)=>createElement('section',null,createElement('output',null,String(amount)),controls)})));
test.beforeEach(()=>{
 host=document.createElement('div');document.body.append(host);root=createRoot(host);total=0;rows=[];calls=[];fail=0;hold=null;holdRead=null;
 globalThis.fetch=async(url,options)=>{
  calls.push({url:String(url),options});
  if(options.method==='POST') {
   const body=JSON.parse(options.body);if(hold)await hold();
   if(fail)return Response.json({secret:'raw-private'},{status:fail});
   let row=rows.find(r=>r.quick_event_id===body.quick_event_id);
   if(!row){row={...body,id:rows.length+1};rows.push(row);total+=body.amount_ml;}
   return Response.json(row,{status:201});
  }
  if(options.method==='DELETE'){total-=rows.pop().amount_ml;return Response.json(snapshot());}
  const value=snapshot();if(holdRead)await holdRead();return Response.json(value);
 };
});
test.afterEach(async()=>{await act(async()=>root.unmount());host.remove();});
test('cup conversion preserves ml and rejects unsupported sizes',()=>{
 assert.equal(cupSize(undefined),200);assert.equal(cups(400,200),'2');assert.equal(cups(500,200),'2.5');assert.equal(cups(333,200),'1.7');assert.equal(cups(333,300),'1.1');
 for(const v of [0,-1,201,'200',true,NaN])assert.equal(validCup(v),false);
 for(const v of [150,200,240,250,300])assert.equal(validCup(v),true);
});
test('full and half cup use existing owner API, update server ml and undo latest record',async()=>{
 await mount();assert.equal(button('撤銷上一筆').disabled,true);
 await choose('＋ 喝一杯');await choose('＋ 喝半杯');assert.equal(host.querySelector('output').textContent,'300');
 const posts=calls.filter(c=>c.options.method==='POST');assert.deepEqual(posts.map(c=>JSON.parse(c.options.body).amount_ml),[200,100]);
 assert.ok(posts.every(c=>c.url==='/api/v1/life-statuses'&&c.options.headers.Authorization==='Bearer synthetic-water'));
 await choose('撤銷上一筆');assert.equal(host.querySelector('output').textContent,'200');assert.equal(calls.find(c=>c.options.method==='DELETE').url,'/api/v1/seniors/3/water-intake/2');
 await mount(300);assert.equal(host.querySelector('output').textContent,'200');await choose('＋ 喝半杯');assert.equal(host.querySelector('output').textContent,'350');
});
test('duplicate clicks blocked; failed write retains success and retry uses exact event and amount',async()=>{
 await mount();await choose('＋ 喝一杯');let release;hold=()=>new Promise(r=>{release=r;});fail=503;
 await act(async()=>{button('＋ 喝半杯').click();button('＋ 喝半杯').click();});assert.equal(calls.filter(c=>c.options.method==='POST').length,2);
 await act(async()=>release());assert.equal(host.querySelector('output').textContent,'200');assert.doesNotMatch(host.textContent,/raw-private/);
 const previous=JSON.parse(calls.filter(c=>c.options.method==='POST').at(-1).options.body);fail=0;hold=null;await mount(300);await choose('重試上一筆');
 assert.deepEqual(JSON.parse(calls.filter(c=>c.options.method==='POST').at(-1).options.body),previous);assert.equal(host.querySelector('output').textContent,'300');
});
test('slow pre-write read cannot overwrite saved amount; unmount discards response',async()=>{
 await mount();let release;holdRead=()=>new Promise(r=>{release=r;});await act(async()=>window.dispatchEvent(new window.Event('focus')));
 holdRead=null;await choose('＋ 喝一杯');await act(async()=>release());assert.equal(host.querySelector('output').textContent,'200');
});
test('permission failure clears sensitive totals and pending event',async()=>{
 await mount();await choose('＋ 喝一杯');fail=403;await choose('＋ 喝半杯');assert.equal(host.querySelector('output').textContent,'null');assert.equal(button('＋ 喝一杯').disabled,true);assert.equal(button('重試上一筆'),undefined);
});
