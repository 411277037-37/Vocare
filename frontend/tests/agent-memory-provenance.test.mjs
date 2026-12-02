import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window({url:'http://localhost/'});
Object.assign(globalThis,{window,document:window.document,HTMLElement:window.HTMLElement,
  Node:window.Node,IS_REACT_ACT_ENVIRONMENT:true});
const {act,createElement}=await import('react');
const {createRoot}=await import('react-dom/client');
const {AgentMemoryDialog}=await import(await clientModuleUrl('../app/agent-memory-dialog.tsx'));
const session={accessToken:'synthetic-token',profileId:3,role:'senior'};

test('memory management distinguishes original speech, confirmation and event time',async()=>{
 const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 const original='明天下午兩點朋友會來';
 globalThis.fetch=async()=>Response.json({entries:[{id:1,content:'使用者朋友明天探望',status:'active',
   updated_at:'2026-11-17T02:00:00+00:00',memory_category:'episodic',source_kind:'user_statement',
   confirmation_status:'reported',observed_at:'2026-11-17T02:00:00+00:00',event_time:'2026-11-18T06:00:00+00:00',
   source_text:JSON.stringify({format:'memory_turns_v1',turns:[{user_text:original,assistant_context:'AI 推測不應顯示為本人原話'}]})}],
   total:1,enabled:true,pending_count:0,offset:0,limit:50});
 try {
   await act(async()=>root.render(createElement(AgentMemoryDialog,{session,seniorId:3,onClose:()=>{}})));
   for(const label of ['生活事件','本人對話','本人提及','提及時間','事件時間',original])assert.ok(host.textContent.includes(label),label);
   assert.ok(!host.textContent.includes('AI 推測'));
   assert.ok(host.querySelector('details summary'));
 } finally {await act(async()=>root.unmount());host.remove();}
});

test('legacy memory without source times stays unknown instead of using its creation time',async()=>{
 const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 globalThis.fetch=async()=>Response.json({entries:[{id:2,content:'舊的合成記憶',status:'active',
   updated_at:'2020-01-01T00:00:00+00:00',created_at:'2020-01-01T00:00:00+00:00',
   memory_category:'core',source_kind:'legacy',confirmation_status:'unconfirmed',
   observed_at:null,event_time:null,source_text:'舊的合成原話'}],
   total:1,enabled:true,pending_count:0,offset:0,limit:50});
 try {
   await act(async()=>root.render(createElement(AgentMemoryDialog,{session,seniorId:3,onClose:()=>{}})));
   assert.ok(host.textContent.includes('來源待核對'));
   assert.ok(host.textContent.includes('尚待確認'));
   assert.ok(host.textContent.includes('提及時間：未記錄'));
   assert.ok(!host.textContent.includes('2020'));
 } finally {await act(async()=>root.unmount());host.remove();}
});

async function managedDialog(run, {enabled=true, failWrite=false, failReload=false, supportsPause=true, canBlock=false}={}) {
 const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 let entries=[{id:3,content:'合成偏好',status:'active',updated_at:'2026-11-18T00:00:00+00:00',can_block_resaving:canBlock}];
 let saveBlocks=[];
 const patches=[];
 globalThis.fetch=async(url,options={})=>{
   if(options.method==='PATCH') {
     const payload=JSON.parse(options.body);patches.push(payload);
     if(failWrite)return Response.json({detail:'synthetic failure'},{status:503});
     if(payload.delete){entries=[];if(payload.pause_after_delete && supportsPause)enabled=false;}
     if(typeof payload.enabled==='boolean')enabled=payload.enabled;
     if(payload.block_resaving)saveBlocks=[{id:'a'.repeat(64),created_at:'2026-12-02T00:00:00Z'}];
     if(payload.release_save_block_id)saveBlocks=saveBlocks.filter(rule=>rule.id!==payload.release_save_block_id);
     return Response.json({committed:true,block_applied:payload.block_resaving===true,
       save_block_released:!!payload.release_save_block_id,...(supportsPause?{pause_applied:Boolean(payload.delete && payload.pause_after_delete)}:{})});
   }
   if(failReload && patches.length)return Response.json({detail:'synthetic read failure'},{status:503});
   return Response.json({entries,total:entries.length,enabled,pending_count:0,offset:0,limit:50,save_blocks:saveBlocks});
 };
 const click=label=>act(async()=>[...host.querySelectorAll('button')].find(button=>button.textContent===label).click());
 const checkbox=label=>[...host.querySelectorAll('label')].find(item=>item.textContent.includes(label))?.querySelector('input[type=checkbox]');
 try {
   await act(async()=>root.render(createElement(AgentMemoryDialog,{session,seniorId:3,onClose:()=>{}})));
   await run({host,patches,click,checkbox});
 } finally {await act(async()=>root.unmount());host.remove();}
}

test('delete defaults to one atomic pause request and saving can be re-enabled',async()=>{
 await managedDialog(async({host,patches,click,checkbox})=>{
   await click('刪除');assert.equal(checkbox('刪除後暫停保存').checked,true);
   await click('確定刪除');
   assert.equal(patches.length,1);assert.equal(patches[0].pause_after_delete,true);assert.equal(patches[0].delete,true);
   assert.equal(checkbox('記住之後的對話').checked,false);
   assert.ok(host.textContent.includes('已刪除並暫停保存'));
   await act(async()=>checkbox('記住之後的對話').click());
   assert.equal(patches[1].enabled,true);assert.equal(checkbox('記住之後的對話').checked,true);
 });
});

test('unchecking pause preserves the saving setting and explains the paraphrase limit',async()=>{
 await managedDialog(async({host,patches,click,checkbox})=>{
   await click('刪除');await act(async()=>checkbox('刪除後暫停保存').click());
   assert.ok(host.textContent.includes('換個說法'));
   await click('確定刪除');
   assert.equal(patches[0].pause_after_delete,false);assert.equal(checkbox('記住之後的對話').checked,true);
 });
});

test('per-preference resaving restriction is explicit, independent of pause, and releasable',async()=>{
 await managedDialog(async({host,patches,click,checkbox})=>{
   await click('刪除');
   assert.equal(checkbox('不再記住這件事').checked,false);
   await act(async()=>checkbox('刪除後暫停保存').click());
   await act(async()=>checkbox('不再記住這件事').click());
   await click('確定刪除');
   assert.equal(patches[0].block_resaving,true);
   assert.equal(patches[0].pause_after_delete,false);
   assert.equal(checkbox('記住之後的對話').checked,true);
   assert.ok(host.textContent.includes('已禁止再次保存這項偏好'));
   assert.ok(!host.textContent.includes('合成偏好'));
   await click('解除');
   assert.equal(patches[1].release_save_block_id,'a'.repeat(64));
   assert.ok(host.textContent.includes('已解除禁止保存'));
 },{canBlock:true});
});

test('cancelling deletion sends nothing and the next confirmation defaults to pause',async()=>{
 await managedDialog(async({patches,click,checkbox})=>{
   await click('刪除');await act(async()=>checkbox('刪除後暫停保存').click());await click('保留');
   assert.equal(patches.length,0);await click('刪除');assert.equal(checkbox('刪除後暫停保存').checked,true);
 });
});

test('unchecking delete pause cannot resume saving that was already paused',async()=>{
 await managedDialog(async({click,checkbox})=>{
   await click('刪除');await act(async()=>checkbox('刪除後暫停保存').click());await click('確定刪除');
   assert.equal(checkbox('記住之後的對話').checked,false);
 },{enabled:false});
});

test('a failed follow-up read still shows the committed deletion and pause',async()=>{
 await managedDialog(async({host,click,checkbox})=>{
   await click('刪除');await click('確定刪除');
   assert.equal(checkbox('記住之後的對話').checked,false);assert.ok(!host.textContent.includes('合成偏好'));
   assert.ok(host.textContent.includes('暫時無法讀取記憶'));
 },{failReload:true});
});

test('a failed deletion does not claim success, pause saving or automatically retry',async()=>{
 await managedDialog(async({host,patches,click,checkbox})=>{
   await click('刪除');await click('確定刪除');
   assert.equal(patches.length,1);assert.equal(checkbox('記住之後的對話').checked,true);
   assert.ok(host.textContent.includes('合成偏好'));assert.ok(host.textContent.includes('未能確認儲存結果'));
 },{failWrite:true});
});

test('an older agent response cannot make the page falsely claim saving was paused',async()=>{
 await managedDialog(async({host,patches,click,checkbox})=>{
   await click('刪除');await click('確定刪除');
   assert.equal(patches.length,1);assert.equal(checkbox('記住之後的對話').checked,true);
   assert.ok(host.textContent.includes('暫停狀態尚未確認'));
   assert.ok(!host.textContent.includes('已刪除並暫停保存'));
 },{supportsPause:false});
});

test('a late response from the previous account cannot replace the current account memory',async()=>{
 const host=document.createElement('div');document.body.append(host);const root=createRoot(host);
 let finishFirst;
 const first=new Promise(resolve=>finishFirst=resolve);
 const page=content=>({entries:[{id:1,content,status:'active',updated_at:'2026-11-18T00:00:00+00:00'}],total:1,enabled:true,pending_count:0,offset:0,limit:50});
 globalThis.fetch=async url=>String(url).includes('senior_id=3')?first:Response.json(page('帳號 B 的合成記憶'));
 try {
   await act(async()=>root.render(createElement(AgentMemoryDialog,{session,seniorId:3,onClose:()=>{}})));
   const second={...session,profileId:4,accessToken:'synthetic-token-b'};
   await act(async()=>root.render(createElement(AgentMemoryDialog,{session:second,seniorId:4,onClose:()=>{}})));
   await act(async()=>finishFirst(Response.json(page('帳號 A 的合成記憶'))));
   assert.ok(host.textContent.includes('帳號 B 的合成記憶'));
   assert.ok(!host.textContent.includes('帳號 A 的合成記憶'));
 } finally {await act(async()=>root.unmount());host.remove();}
});
