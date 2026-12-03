import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';
const window = new Window({url:'http://localhost/'});
Object.assign(globalThis,{window,document:window.document,sessionStorage:window.sessionStorage,
  HTMLElement:window.HTMLElement,Node:window.Node,IS_REACT_ACT_ENVIRONMENT:true});
const {act,createElement,StrictMode}=await import('react');
const {createRoot}=await import('react-dom/client');
const {AgentVoiceDialog}=await import(await clientModuleUrl('../app/agent-voice-dialog.tsx'));
const {AgentMemoryDialog}=await import(await clientModuleUrl('../app/agent-memory-dialog.tsx'));
const replyVoice=await import(await clientModuleUrl('../app/reply-voice.ts'));
const session={accessToken:'synthetic-token',profileId:3,role:'senior'};
let root,host,calls,held,fail,nothingDone,updates,medication,stopped,companionFails,sdkChunks,transcript,asksFirst;
const button=label=>[...host.querySelectorAll('button')].find(item=>item.textContent===label);
const click=label=>act(async()=>button(label).click());
async function type(text) {
  const field=host.querySelector('textarea');
  await act(async()=>{
    Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype,'value').set.call(field,text);
    field.dispatchEvent(new window.Event('input',{bubbles:true}));
    field.dispatchEvent(new window.Event('change',{bubbles:true}));
  });
}
const props=()=>({session,seniorId:3,microphoneEnabled:true,autoRecord:false,onClose:()=>{},
 onUpdated:()=>updates++,onCall:()=>{},onMedication:()=>medication++,onHelp:()=>{},onActivity:()=>{}});
const mount=()=>act(async()=>root.render(createElement(AgentVoiceDialog,props())));
test.beforeEach(()=>{
 host=document.createElement('div');document.body.append(host);root=createRoot(host);
 calls=[];held=null;fail=false;nothingDone=false;companionFails=false;sdkChunks=[];updates=0;medication=0;stopped=0;sessionStorage.clear();
 transcript=['明天下午三點提醒我吃藥'];asksFirst=false;delete globalThis.AudioContext;
 globalThis.Audio=class {pause(){} async play(){}};
 globalThis.URL.createObjectURL=()=> 'blob:synthetic';globalThis.URL.revokeObjectURL=()=>{};
 globalThis.fetch=async(url,options={})=>{
  calls.push({url:String(url),options});
  if(held && String(url).endsWith('/assistant/respond'))await held();
  if(fail && String(url).endsWith('/assistant/respond'))throw new TypeError('synthetic connection failure');
  const payload=options.body && typeof options.body==='string'?JSON.parse(options.body):{};
  const answer={reply:'已建立提醒',spoken_text:'已建立提醒',request_id:payload.request_id??'11111111-1111-4111-8111-111111111111',status:'completed',route:'action',sources:[{number:1,source_id:'test',title:'測試來源',url:'https://example.com/source'}]};
  if(asksFirst && payload.confirm_reminders && String(url).endsWith('/assistant/respond')){const question=`要幫您設定這個提醒嗎？我聽到的是：「${payload.message}」。對的話請說「好」，不對請說「不要」。`;return Response.json({...answer,reply:question,spoken_text:question,status:'needs_confirmation',sources:[]});}
  if(nothingDone && String(url).endsWith('/assistant/respond')){nothingDone=false;return Response.json({...answer,reply:'這次沒有執行任何操作。請再說一次。',status:'failed',route:null,sources:[]});}
  if(String(url).includes('/assistant/requests/'))return Response.json({state:'completed',result:answer});
  if(String(url).includes('/assistant/transcribe'))return Response.json({text:transcript.length>1?transcript.shift():transcript[0]});
  if(String(url).endsWith('/assistant/speech'))return new Response(new Blob(['RIFF'],{type:'audio/wav'}));
  if(String(url).endsWith('/assistant/companion/session')){if(companionFails)return Response.json({detail:'no'},{status:503});return Response.json({session_token:'synthetic-session'});}
  if(String(url).endsWith('/assistant/companion/speech')){const index=JSON.parse(options.body).part;return Response.json({audio:Buffer.alloc(800).toString('base64'),seconds:0.001,part:index,parts:2,text:`第${index+1}句`});}
  if(String(url).includes('/assistant/memories'))return Response.json({entries:[],total:0,enabled:true,pending_count:0,offset:0,limit:50});
  return Response.json(answer);
 };
});
test.afterEach(async()=>{await act(async()=>root.unmount());host.remove();});

test('medication reminder sentence reaches Agent and renders real sources',async()=>{
 await mount();await type('明天下午三點提醒我吃藥');await click('送出');
 const post=calls.find(call=>call.url.endsWith('/assistant/respond'));
 assert.ok(post);assert.equal(JSON.parse(post.options.body).senior_id,3);
 assert.match(JSON.parse(post.options.body).request_id,/^[a-f0-9-]{36}$/);
 assert.equal(medication,0);assert.equal(updates,1);
 assert.match(host.textContent,/已建立提醒/);
 assert.equal(host.querySelector('a').href,'https://example.com/source');
});

test('rapid submits execute one request while a result is pending',async()=>{
 let release;held=()=>new Promise(resolve=>release=resolve);
 await mount();await type('提醒我散步');
 await act(async()=>{button('送出').click();button('送出').click();});
 assert.equal(calls.filter(call=>call.url.endsWith('/assistant/respond')).length,1);
 await act(async()=>release());
});

test('uncertain result is recovered with GET rather than replaying the action',async()=>{
 fail=true;await mount();await type('提醒我散步');await click('送出');
 assert.ok(sessionStorage.getItem('vocare-agent-pending:3'));
 await click('查詢原結果');
 assert.equal(calls.filter(call=>call.url.endsWith('/assistant/respond')).length,1);
 assert.equal(calls.find(call=>call.url.includes('/assistant/requests/')).options.method,undefined);
 assert.equal(sessionStorage.getItem('vocare-agent-pending:3'),null);
});

test('a turn the Agent closed without running anything keeps the sentence for one more press',async()=>{
 nothingDone=true;await mount();await type('我女兒叫什麼名字？');await click('送出');
 assert.match(host.textContent,/這次沒有執行任何操作/);
 assert.equal(host.querySelector('textarea').value,'我女兒叫什麼名字？');
 assert.equal(sessionStorage.getItem('vocare-agent-pending:3'),null);
 await click('送出');
 const posts=calls.filter(call=>call.url.endsWith('/assistant/respond')).map(call=>JSON.parse(call.options.body));
 assert.equal(posts.length,2);assert.notEqual(posts[0].request_id,posts[1].request_id);
 assert.equal(host.querySelector('textarea').value,'');assert.match(host.textContent,/已建立提醒/);
});

test('a photo chat sends the photo id and says the photo itself is not seen',async()=>{
 const photo={id:7,title:'日月潭全家福',imageUrl:'blob:photo',altText:'日月潭全家福'};
 await act(async()=>root.render(createElement(AgentVoiceDialog,{...props(),photo})));
 assert.match(host.textContent,/一起聊這張照片/);assert.match(host.textContent,/日月潭全家福/);
 assert.match(host.textContent,/看不到照片本身/);
 assert.equal(host.querySelector('.agent-photo-context img').getAttribute('src'),'blob:photo');
 await type('這是過年拍的');await click('送出');
 const body=JSON.parse(calls.find(call=>call.url.endsWith('/assistant/respond')).options.body);
 assert.equal(body.photo_id,7);assert.equal(body.message,'這是過年拍的');
});

test('a general chat sends no photo id',async()=>{
 await mount();await type('今天天氣好');await click('送出');
 const body=JSON.parse(calls.find(call=>call.url.endsWith('/assistant/respond')).options.body);
 assert.equal('photo_id' in body,false);
});

test('an unconfirmed turn left in the browser is shown for recovery when the dialog opens',async()=>{
 sessionStorage.setItem('vocare-agent-pending:3',JSON.stringify({id:'22222222-2222-4222-8222-222222222222',message:'提醒我散步'}));
 await mount();
 assert.equal(host.querySelector('textarea').value,'提醒我散步');assert.match(host.textContent,/上次對話尚未確認/);
 await click('查詢原結果');
 assert.ok(calls.some(call=>call.url.includes('/assistant/requests/22222222-2222-4222-8222-222222222222')));
 assert.equal(calls.some(call=>call.url.endsWith('/assistant/respond')),false);
});

function installSdk({waitForVideo=false}={}){
 const video={show:()=>{},id:null,closed:0};
 globalThis.anam={createClient(token){const listeners={};return{addListener(event,listener){(listeners[event]??=[]).push(listener);},
  async streamToVideoElement(id){
   video.id=id;video.show=()=>listeners.VIDEO_PLAY_STARTED?.forEach(fn=>fn());
   if(!waitForVideo)setTimeout(video.show,5);
  },
  createAgentAudioInputStream(){return{sendAudioChunk:chunk=>sdkChunks.push(chunk.length),endSequence(){}};},stopStreaming(){video.closed++;return Promise.resolve();}};}};
 return video;
}
const companion={key:'hana',label:'女生・橘色毛衣',posterUrl:'blob:poster'};
const settle=()=>act(async()=>{await new Promise(resolve=>setTimeout(resolve,30));});

test('with the 陪伴員 face the reply is said by the face, sentence by sentence, not by this computer',async()=>{
 installSdk();
 await act(async()=>root.render(createElement(AgentVoiceDialog,{...props(),companion})));await settle();
 // Anam counts connected seconds: opening the dialog connects nothing.
 assert.match(host.textContent,/VoCare 陪伴員.*回答時會連上/s);
 assert.equal(calls.some(call=>call.url.endsWith('/assistant/companion/session')),false);
 assert.equal(host.querySelector('.agent-companion img').getAttribute('src'),'blob:poster');
 assert.ok(host.querySelector('video#vocare-companion-video'));
 await type('你好');
 await act(async()=>{button('送出').click();await new Promise(resolve=>setTimeout(resolve,2300));});
 const parts=calls.filter(call=>call.url.endsWith('/assistant/companion/speech')).map(call=>JSON.parse(call.options.body).part);
 assert.deepEqual(parts,[0,1]);assert.deepEqual(sdkChunks,[800,800]);
 assert.equal(calls.filter(call=>call.url.endsWith('/assistant/companion/session')).length,1);
 assert.match(host.textContent,/已連上/);
 assert.equal(calls.some(call=>call.url.endsWith('/assistant/speech')),false);
 delete globalThis.anam;
});

test('replies are read in the voice chosen in 設定, by this computer and by the face',async()=>{
 window.localStorage.clear();
 await mount();await type('你好');await click('送出');await settle();
 let speech=calls.filter(call=>call.url.endsWith('/assistant/speech'));
 assert.equal(JSON.parse(speech.at(-1).options.body).voice,'zf_xiaoxiao');
 replyVoice.saveReplyVoice('zm_yunyang');
 await type('再說一次');await click('送出');await settle();
 speech=calls.filter(call=>call.url.endsWith('/assistant/speech'));
 assert.equal(JSON.parse(speech.at(-1).options.body).voice,'zm_yunyang');
 await act(async()=>root.unmount());root=createRoot(host);
 installSdk();replyVoice.saveReplyVoice('zf_xiaoyi');
 await act(async()=>root.render(createElement(AgentVoiceDialog,{...props(),companion})));await settle();
 await type('你好');
 await act(async()=>{button('送出').click();await new Promise(resolve=>setTimeout(resolve,2300));});
 const face=calls.filter(call=>call.url.endsWith('/assistant/companion/speech')).map(call=>JSON.parse(call.options.body).voice);
 assert.deepEqual(face,['zf_xiaoyi','zf_xiaoyi']);
 delete globalThis.anam;window.localStorage.clear();
});

test('when the face cannot connect the reply is read on this computer',async()=>{
 installSdk();companionFails=true;
 await act(async()=>root.render(createElement(AgentVoiceDialog,{...props(),companion})));await settle();
 await type('你好');await click('送出');await settle();
 assert.match(host.textContent,/沒連上，先用這台電腦朗讀/);
 assert.ok(calls.some(call=>call.url.endsWith('/assistant/speech')));
 assert.equal(calls.some(call=>call.url.endsWith('/assistant/companion/speech')),false);
 // A face that could not connect (no minutes left, no network) is not tried again in this dialog.
 await type('再說一次');await click('送出');await settle();
 assert.equal(calls.filter(call=>call.url.endsWith('/assistant/companion/session')).length,1);
 assert.equal(calls.filter(call=>call.url.endsWith('/assistant/speech')).length,2);
 delete globalThis.anam;
});

test('a face still connecting when the reply is ready gets a few seconds, then the reply is read here',async()=>{
 installSdk({waitForVideo:true});
 await act(async()=>root.render(createElement(AgentVoiceDialog,{...props(),companion})));await settle();
 await type('你好');await click('送出');
 assert.equal(calls.some(call=>call.url.endsWith('/assistant/speech')),false);
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,6300));});
 assert.ok(calls.some(call=>call.url.endsWith('/assistant/speech')));
 assert.equal(calls.some(call=>call.url.endsWith('/assistant/companion/speech')),false);
 delete globalThis.anam;
});

test('a photo chat never brings in the face',async()=>{
 installSdk();
 await act(async()=>root.render(createElement(AgentVoiceDialog,{...props(),companion,photo:{id:7,title:'日月潭',imageUrl:null,altText:'日月潭'}})));await settle();
 assert.equal(host.querySelector('.agent-companion'),null);
 assert.equal(calls.some(call=>call.url.includes('/assistant/companion')),false);
 delete globalThis.anam;
});

function installMicrophone(){
 let attempts=0;
 const media={getTracks:()=>[{stop(){stopped++;}}]};
 Object.defineProperty(window.navigator,'mediaDevices',{configurable:true,value:{getUserMedia:async()=>{attempts++;return media;}}});
 Object.defineProperty(globalThis,'navigator',{configurable:true,value:window.navigator});
 globalThis.MediaRecorder=class {
  static isTypeSupported(){return true;}
  state='inactive';mimeType='audio/webm';
  start(){this.state='recording';}
  stop(){this.state='inactive';this.ondataavailable({data:new Blob(['audio'])});void this.onstop();}
 };
 return ()=>attempts;
}

test('home direct chat records immediately, plays the first reply on the home face, and closes its stream',async()=>{
 const stage=document.createElement('div');document.body.append(stage);
 const video=installSdk({waitForVideo:true});
 const recordingAttempts=installMicrophone();
 try {
  await act(async()=>root.render(createElement(StrictMode,null,
    createElement(AgentVoiceDialog,{...props(),companion,companionStage:stage,autoRecord:true}))));
  assert.equal(recordingAttempts(),1);
  assert.equal(calls.filter(call=>call.url.endsWith('/assistant/companion/session')).length,0);
  assert.ok(stage.querySelector('video'));
  assert.equal(host.querySelector('video'),null);
  const controls = [...host.querySelectorAll('.home-call-controls button')];
  assert.deepEqual(controls.map(control=>control.textContent), ['麥克風','字幕','結束對話','音量','輸入文字']);
  assert.equal(button('麥克風').getAttribute('aria-pressed'),'true');
  assert.equal(host.querySelector('textarea'),null);
  await click('麥克風');
  assert.equal(calls.filter(call=>call.url.endsWith('/assistant/companion/session')).length,1);
  assert.equal(stage.querySelector('video').id,video.id);
  const sent=calls.filter(call=>call.url.endsWith('/assistant/respond')).map(call=>JSON.parse(call.options.body));
  assert.deepEqual(sent.map(body=>[body.message,body.confirm_reminders]),[['明天下午三點提醒我吃藥',true]]);
  assert.match(host.textContent,/您說：「明天下午三點提醒我吃藥」/);
  assert.match(host.textContent,/已建立提醒/);
  assert.equal(calls.some(call=>call.url.endsWith('/speech')),false);
  await act(async()=>video.show());await settle();
  assert.ok(stage.querySelector('video.is-ready'));
  assert.deepEqual(sdkChunks,[800,800]);
  assert.equal(calls.some(call=>call.url.endsWith('/assistant/speech')),false);
  await click('字幕');
  assert.equal(host.querySelector('.assistant-reply'),null);
  await click('字幕');
  assert.match(host.querySelector('.assistant-reply').textContent,/已建立提醒/);
  await click('音量');
  const slider = host.querySelector('input[type="range"]');
  assert.equal(document.activeElement,slider);
  await act(async()=>{
   Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype,'value').set.call(slider,'35');
   slider.dispatchEvent(new window.Event('input',{bubbles:true}));
   slider.dispatchEvent(new window.Event('change',{bubbles:true}));
  });
  assert.equal(stage.querySelector('video').volume,.35);
  await click('輸入文字');
  const chat = host.querySelector('.home-call-chat');
  assert.ok(chat);
  assert.equal(document.activeElement,chat.querySelector('textarea'));
  assert.equal(host.querySelector('input[type="range"]'),null);
  assert.match(chat.querySelector('[role="log"]').textContent,/明天下午三點提醒我吃藥.*已建立提醒/);
  await type('今天出去走走');
  await act(async()=>chat.querySelector('[aria-label="送出"]').click());
  assert.deepEqual(respondBodies().map(body=>body.message),['明天下午三點提醒我吃藥','今天出去走走']);
  assert.deepEqual([...chat.querySelectorAll('.is-user .home-chat-bubble')].map(item=>item.textContent),
   ['明天下午三點提醒我吃藥','今天出去走走']);
  await act(async()=>chat.querySelector('[aria-label="關閉文字對話"]').click());
  assert.equal(host.querySelector('.home-call-chat'),null);
  assert.equal(document.activeElement,button('輸入文字'));
  await click('輸入文字');
  assert.match(host.querySelector('.home-call-chat [role="log"]').textContent,/今天出去走走/);
  await act(async()=>root.render(null));
  assert.equal(stage.querySelector('video'),null);
  assert.equal(video.closed,1);
 } finally {delete globalThis.anam;stage.remove();}
});

const respondBodies=()=>calls.filter(call=>call.url.endsWith('/assistant/respond')).map(call=>JSON.parse(call.options.body));

test('a spoken sentence is sent at once; a reminder change is only asked about until the senior presses yes',async()=>{
 installMicrophone();asksFirst=true;
 await mount();await click('開始說話');await click('說完了，開始辨識');
 assert.ok(stopped>0);
 assert.deepEqual(respondBodies().map(body=>[body.message,body.confirm_reminders]),[['明天下午三點提醒我吃藥',true]]);
 assert.match(host.textContent,/要幫您設定這個提醒嗎？我聽到的是：「明天下午三點提醒我吃藥」/);
 assert.equal(updates,1);
 await click('好，就這樣');
 const [asked,confirmed]=respondBodies();
 assert.equal(confirmed.message,asked.message);assert.equal(confirmed.confirm_reminders,undefined);
 assert.notEqual(confirmed.request_id,asked.request_id);
 assert.match(host.textContent,/已建立提醒/);assert.equal(button('好，就這樣'),undefined);
});

test('pressing no sends nothing more, and the conversation listens for the next sentence',async()=>{
 const attempts=installMicrophone();asksFirst=true;transcript=['明天下午三點提醒我吃藥。'];
 await mount();await click('開始說話');await click('說完了，開始辨識');
 assert.match(host.textContent,/您說：「明天下午三點提醒我吃藥」/);
 await click('不要');
 assert.equal(respondBodies().length,1);
 assert.match(host.textContent,/好，沒有設定/);assert.doesNotMatch(host.textContent,/要幫您設定這個提醒嗎/);
 await wait(700);
 assert.equal(attempts(),2);assert.ok(button('說完了，開始辨識'));
});

test('typed text is sent as it reads, even while a reminder question waits',async()=>{
 installMicrophone();asksFirst=true;
 await mount();await click('開始說話');await click('說完了，開始辨識');
 assert.ok(button('好，就這樣'));
 await type('後天早上九點提醒我量血壓');await click('送出');
 assert.deepEqual(respondBodies().at(-1).confirm_reminders,undefined);
});

test('the yes to a reminder question can be said, and anything else is the next sentence',async()=>{
 installMicrophone();asksFirst=true;transcript=['明天下午三點提醒我吃藥','好的，謝謝','明天下午三點提醒我吃藥','我想先聊天氣',''];
 await mount();await click('開始說話');await click('說完了，開始辨識');
 // the question has been said: the answer is listened for (here started by hand), and 「好的，謝謝」 is a yes
 await click('開始說話');await click('說完了，開始辨識');
 assert.deepEqual(respondBodies().map(body=>[body.message,body.confirm_reminders]),
   [['明天下午三點提醒我吃藥',true],['明天下午三點提醒我吃藥',undefined]]);
 await click('開始說話');await click('說完了，開始辨識');
 await click('開始說話');await click('說完了，開始辨識');
 assert.deepEqual(respondBodies().slice(2).map(body=>[body.message,body.confirm_reminders]),
   [['明天下午三點提醒我吃藥',true],['我想先聊天氣',true]]);
});

function installLevels(levels){
 // Web Audio stand-in: each 0.1 s frame reads the next microphone level (RMS).
 let index=0;
 globalThis.AudioContext=class{state='running';resume(){return Promise.resolve();}close(){this.state='closed';return Promise.resolve();}
  createMediaStreamSource(){return {connect(){},disconnect(){}};}
  createAnalyser(){return {fftSize:2048,getFloatTimeDomainData(buffer){buffer.fill(levels[index++]??0.004);}};}};
}
const wait=ms=>act(async()=>{await new Promise(resolve=>setTimeout(resolve,ms));});

test('a pause after speaking ends the sentence and sends it without any press',async()=>{
 installMicrophone();
 installLevels([0.004,0.005,0.004,0.12,0.15,0.1,0.13,0.11,0.09]);  // quiet room, then a short sentence, then quiet
 await mount();await click('開始說話');
 assert.match(host.textContent,/說完停一下，我就會回答/);
 assert.equal(respondBodies().length,0);
 await wait(2600);
 assert.deepEqual(respondBodies().map(body=>body.confirm_reminders),[true]);
 assert.match(host.textContent,/已建立提醒/);
});

test('in a spoken conversation the next sentence is listened for once the reply has been said',async()=>{
 const attempts=installMicrophone();const players=[];
 globalThis.Audio=class{constructor(){players.push(this);}pause(){} async play(){}};
 transcript=['今天天氣好嗎','我胸口好痛，喘不過氣'];
 const original=globalThis.fetch;
 globalThis.fetch=async(url,options={})=>{
  const payload=options.body && typeof options.body==='string'?JSON.parse(options.body):{};
  if(String(url).endsWith('/assistant/respond') && payload.message==='我胸口好痛，喘不過氣'){
   calls.push({url:String(url),options});
   return Response.json({reply:'請立刻撥打 119',spoken_text:'請立刻撥打 119',request_id:payload.request_id,status:'blocked_by_safety',route:null,sources:[]});
  }
  return original(url,options);
 };
 await mount();await click('開始說話');await click('說完了，開始辨識');await settle();
 assert.equal(attempts(),1);assert.equal(players.length,1);
 await act(async()=>players[0].onended());await wait(700);
 assert.equal(attempts(),2);assert.ok(button('說完了，開始辨識'));
 await click('說完了，開始辨識');await settle();
 assert.match(host.textContent,/請立刻撥打 119/);assert.ok(button('我需要幫助'));
 // An emergency reply ends the conversation: nothing listens after it.
 await act(async()=>players.at(-1).onended());await wait(700);
 assert.equal(attempts(),2);
});

test('typed text does not start listening after the reply',async()=>{
 const attempts=installMicrophone();const players=[];
 globalThis.Audio=class{constructor(){players.push(this);}pause(){} async play(){}};
 await mount();await type('你好');await click('送出');await settle();
 await act(async()=>players[0].onended());await wait(700);
 assert.equal(attempts(),0);
});

test('with the microphone setting off, direct chat offers one press that turns it on and starts listening',async()=>{
 const attempts=installMicrophone();let enabled=0;
 await act(async()=>root.render(createElement(AgentVoiceDialog,{...props(),microphoneEnabled:false,autoRecord:true,
   onEnableMicrophone:async()=>{enabled++;return true;}})));
 assert.equal(attempts(),0);assert.equal(button('開始說話'),undefined);
 assert.match(host.textContent,/麥克風目前是關的/);
 await click('開啟麥克風，開始說話');
 assert.equal(enabled,1);assert.equal(attempts(),1);assert.ok(button('說完了，開始辨識'));
});

test('when the microphone setting cannot be saved nothing listens and typing still works',async()=>{
 const attempts=installMicrophone();
 await act(async()=>root.render(createElement(AgentVoiceDialog,{...props(),microphoneEnabled:false,autoRecord:true,
   onEnableMicrophone:async()=>false})));
 await click('開啟麥克風，開始說話');
 assert.equal(attempts(),0);assert.match(host.textContent,/麥克風沒有開成功/);
 await type('你好');await click('送出');
 assert.deepEqual(respondBodies().map(body=>body.message),['你好']);
});

test('typing while VoCare listens closes the microphone without uploading anything',async()=>{
 const attempts=installMicrophone();
 await act(async()=>root.render(createElement(AgentVoiceDialog,{...props(),autoRecord:true})));
 assert.equal(attempts(),1);assert.ok(button('說完了，開始辨識'));
 await type('我想出去走走');
 assert.ok(stopped>0);assert.ok(button('開始說話'));
 assert.equal(calls.some(call=>call.url.includes('/assistant/transcribe')),false);
 await click('送出');
 assert.deepEqual(respondBodies().map(body=>[body.message,body.confirm_reminders]),[['我想出去走走',undefined]]);
});

test('Enter sends the typed text, but not while 注音 characters are still being chosen',async()=>{
 await mount();await type('今天天氣很好');
 const field=host.querySelector('textarea');
 const press=init=>act(async()=>{field.dispatchEvent(new window.KeyboardEvent('keydown',{key:'Enter',bubbles:true,cancelable:true,...init}));});
 await press({isComposing:true});await press({shiftKey:true});
 assert.equal(respondBodies().length,0);
 await press({});
 assert.deepEqual(respondBodies().map(body=>body.message),['今天天氣很好']);
});

test('late microphone permission after unmount releases the stream without uploading',async()=>{
 let resolve;Object.defineProperty(window.navigator,'mediaDevices',{configurable:true,value:{getUserMedia:()=>new Promise(done=>resolve=done)}});
 Object.defineProperty(globalThis,'navigator',{configurable:true,value:window.navigator});globalThis.MediaRecorder=class{static isTypeSupported(){return true;}};
 await mount();await click('開始說話');await act(async()=>root.render(null));
 await act(async()=>resolve({getTracks:()=>[{stop(){stopped++;}}]}));
 assert.equal(stopped,1);assert.equal(calls.length,0);
});

test('personal memory view loads the owner-scoped PostgreSQL endpoint',async()=>{
 await act(async()=>root.render(createElement(AgentMemoryDialog,{session,seniorId:3,onClose:()=>{}})));
 assert.ok(calls.some(call=>call.url.includes('/assistant/memories?senior_id=3')));
 assert.match(host.textContent,/目前還沒有整理好的記憶/);
});

test('speaking during playback triggers hands-free barge-in, pauses audio, and starts recording at once',async()=>{
 const attempts=installMicrophone();
 const players=[];let paused=0;
 globalThis.Audio=class{constructor(){players.push(this);}pause(){paused++;} async play(){}};
 // First 3 frames calibrate (~0.3s) during playback, next 3 frames (>=0.08) trigger barge-in (~0.3s), then stay quiet while recording.
 installLevels([0.005,0.005,0.005,0.12,0.13,0.14,0.004,0.004,0.004]);
 transcript=['明天下午三點提醒我吃藥','等等，我想改成四點'];
 await mount();await click('開始說話');await click('說完了，開始辨識');await settle();
 assert.equal(players.length,1);
 await wait(900);
 assert.ok(paused>=1,'playback should pause immediately on sustained user speech');
 assert.ok(button('說完了，開始辨識'),'recording should start immediately after barge-in');
 // 2026-12-01: the interrupted reply is reported, so its care question and strategy are not counted as heard.
 const firstRequest=JSON.parse(calls.find(call=>call.url.endsWith('/assistant/respond')).options.body).request_id;
 assert.ok(calls.some(call=>call.url.includes(`/assistant/requests/${firstRequest}/interrupted?senior_id=`)&&call.options?.method==='POST'),'barge-in should report the interrupted reply');
 // Stream handoff reuses the monitor stream instead of opening a third mic stream.
 assert.equal(attempts(),2);
 await click('說完了，開始辨識');await settle();
 assert.deepEqual(respondBodies().map(body=>body.message),['明天下午三點提醒我吃藥','等等，我想改成四點']);
});
