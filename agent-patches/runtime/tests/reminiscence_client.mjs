// Pure client-state regression checks. No browser, DOM engine or microphone.
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import {webcrypto} from "node:crypto";

class Element {
  constructor() { this.listeners = new Map(); this.value = ""; this.hidden = false; this.checked = false; this.innerHTML = ""; this.playCount = 0; const classes = new Set(); this.classList = {toggle(name,on) {on ? classes.add(name) : classes.delete(name);}, add(name) {classes.add(name);}, remove(name) {classes.delete(name);}, contains(name) {return classes.has(name);}}; }
  addEventListener(name, listener) { this.listeners.set(name, listener); }
  setAttribute(name, value) { this[name] = value; }
  getAttribute(name) { return this[name] ?? null; }
  scrollBy(options) { this.lastScroll = options; }
  scrollIntoView(options) { this.lastScroll = options; this.scrollCount = (this.scrollCount || 0) + 1; }
  removeAttribute(name) { delete this[name]; }
  load() {} pause() {} focus() {} close() { this.open = false; } showModal() { this.open = true; }
  async play() { this.playCount++; }
}
function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}
const elements = new Map();
const element = id => { if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
// Real HTMLFormElement.elements exists even while the dialog is closed. The
// photo controls now lock only the fields owned by a submitting dialog.
element("photo-form").elements = Object.fromEntries(["title", "people", "place", "period", "notes"].map(name => [name,
  name === "title" ? element("upload-name") : new Element()]));
const requests = new Map();
const capturedRequests = [];
const clientSource = fs.readFileSync(new URL("../app/reminiscence/web/app.js", import.meta.url), "utf8");
const html = fs.readFileSync(new URL("../app/reminiscence/web/index.html", import.meta.url), "utf8");
const markupIds = [...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]);
assert.equal(new Set(markupIds).size, markupIds.length, "HTML IDs must be unique");
for (const [,id] of clientSource.matchAll(/\$\("([^"]+)"\)/g)) assert.ok(markupIds.includes(id), `Missing actual HTML element: ${id}`);
const photo = id => ({photo:{id, title:`照片 ${id}`, image_url:`/photos/${id}.jpg`}, exchanges:[], stories:[]});
const context = vm.createContext({
  document: {getElementById:element, querySelector:selector => selector === "dialog[open]" ? [...elements].find(([id,value]) => id.endsWith("-dialog") && value.open)?.[1] || null : element(selector), querySelectorAll:() => [], addEventListener() {}, body:element('body')},
  window:{addEventListener() {}}, navigator:{}, crypto:webcrypto, TextDecoder,
  AbortController, setTimeout, clearTimeout, setInterval:() => 0, clearInterval, URL,
  fetch: async (path, options) => {
    capturedRequests.push({path, options});
    if (path === "/api/bootstrap") return {ok:true, json:async () => ({token:"test", photos:[], voice_enabled:false,cloud_consent_version:"2026-10-17-v1"})};
    if (path === "/api/conversation" && !requests.has(path)) return {ok:true, json:async () => ({exchanges:[]})};
    if (path === "/api/contacts" && !requests.has(path)) return {ok:true, json:async () => ({contacts:[],remembered:[]})};
    if (path === "/api/anam" && !requests.has(path)) return {ok:true, json:async () => ({configured:false,avatars:[],default:""})};
    if (path === "/api/readiness" && !requests.has(path)) return {ok:true, json:async () => ({version:1,cloud_consent_version:"2026-10-17-v1",cloud_key_state:"missing",health_index_present:false,voice_enabled:false,ffmpeg_available:false,recognizer_loaded:false,speech_loaded:false,notifications:{enabled:false,running:false}})};
    if (path === "/api/today" && !requests.has(path)) return {ok:true, json:async () => ({
      reminders:[{id:1, title:"<b>吃血壓藥</b>", time:"08:00", day:"今天", today:true, medication:true}],
      today_reminders:1, today_medication:1, health_days:14, health_count:1, memory_count:3, photo_count:0, story_count:0,
      health:[{category:"sleep", label:"睡眠", content:"<i>半夜醒來</i>", state:"提到", day:"昨天"}], recent_photos:[]})};
    const request = requests.get(path);
    if (!request) throw new Error(`Unexpected request ${path}`);
    const data = await request.promise;
    return {ok:!data.__error, status:data.__error ? data.status || 500 : 200, json:async () => data};
  },
});
vm.runInContext(clientSource, context);
const run = code => vm.runInContext(code, context);
await new Promise(done => setImmediate(done));
// The page opens on 今日總覽, showing recorded data as text, never markup.
assert.equal(run("state.mode"), "home");
assert.equal(element("home").hidden, false);
assert.equal(element("main-workspace").hidden, true);
assert.equal(element("album").hidden, true);
assert.ok(element("reminder-list").innerHTML.includes("&lt;b&gt;吃血壓藥"));
assert.ok(element("reminder-list").innerHTML.includes("pill.svg"), "Medication reminders are marked");
assert.ok(element("health-list").innerHTML.includes("&lt;i&gt;半夜醒來"));
assert.ok(!element("health-list").innerHTML.includes("<i>"));
assert.ok(element("memory-lines").innerHTML.includes("查看與修正記憶（3）"), "Remembered facts are counted, not invented");
assert.ok(element("memory-lines").innerHTML.includes('data-goto="memories"'), "美好回憶 leads to memory management");
// 生活摘要: one card per topic, the number heading its own details; no second summary strip repeats them.
const homeCards = html.slice(html.indexOf('id="home"'), html.indexOf('id="family"'));
assert.deepEqual([...homeCards.matchAll(/<section id="([a-z-]+)" class="home-card summary-card(?: home-(?:reminder|health))?"/g)].map(match => match[1]), ["reminder-card", "health-card", "memory-card"], "今日生活、健康關懷、美好回憶是三個一致摘要，家人聯絡另保留精簡入口");
assert.ok(homeCards.indexOf('id="reminder-card"') < homeCards.indexOf('id="health-card"'));
for (const [id, button] of [["reminder-card", "manage-reminders"], ["health-card", "manage-health"], ["memory-card", "home-album"], ["home-family-card", "home-family"]]) {
  const card = homeCards.slice(homeCards.indexOf(`id="${id}"`)); assert.ok(card.includes(`id="${button}"`), `${id} has its own way in`);
}
assert.equal(element("reminder-count").innerHTML, `${run("state.today.today_reminders")}<small>個</small>`, "The card heads its own number");
assert.equal(element("album-count").innerHTML, "把珍貴時光留在這裡");
assert.ok(!/下一個|查看全部提醒/.test(clientSource), "The reminder card's list already marks 接下來; no repeated line or button");
// The entry promises navigation, not automatic recording, in either mode.
const voiceWas = run("state.voice");
run(`state.voice = false; renderHome();`);
assert.ok(element("start-chat").innerHTML.includes("開始文字聊天"), "Text-only mode must not promise voice availability");
run(`state.voice = true; window.MediaRecorder = function () {}; navigator.mediaDevices = {}; renderHome();`);
assert.ok(element("start-chat").innerHTML.includes("開始語音聊天") && element("start-chat").innerHTML.includes("microphone.svg"));
assert.ok(element("start-chat-note").textContent.includes("按下麥克風"));
run(`delete window.MediaRecorder; delete navigator.mediaDevices; state.voice = ${JSON.stringify(voiceWas ?? false)}; renderHome();`);
assert.ok(element("home-album").textContent.includes("加入第一張照片"));
assert.ok(element("reminder-list").innerHTML.includes('reminder-day">今天'), "Reminders are grouped by day");
assert.ok(element("reminder-list").innerHTML.includes(">用藥</span>"), "Medication is labelled in words too");
assert.ok(element("health-summary").innerHTML.includes("<strong>1</strong> 筆紀錄"));
assert.ok(!element("health-summary").innerHTML.includes("多次提到"), "No trend is claimed from a single record");
run(`state.today = {...state.today, reminders:[{id:9, title:"早上散步", time:"07:00", day:"今天", today:true, medication:false, remind_at:"2000-01-01T07:00:00+08:00"}, {id:10, title:"晚上量血壓", time:"21:00", day:"今天", today:true, medication:false, remind_at:"2999-01-01T21:00:00+08:00"}], health:[{label:"睡眠", content:"a", day:"今天", state:""}, {label:"睡眠", content:"b", day:"昨天", state:""}], health_count:2}; renderHome();`);
assert.ok(element("reminder-list").innerHTML.includes("待完成"));
assert.ok(element("reminder-list").innerHTML.includes("晚上量血壓"), "The home preview shows up to three actual reminders; full management remains available");
assert.ok(element("health-summary").innerHTML.includes("最近多次提到<strong>睡眠</strong> 2 次"));
assert.match(element("greeting").textContent, /^(早安|午安|晚安)，今天過得好嗎？$/);
await run("selectGeneral()");
assert.equal(run("state.mode"), "general");
assert.equal(element("home").hidden, true);
assert.equal(element("message").disabled, false, "No photo is required to chat");
assert.equal(element("send").disabled, true, "Blank messages cannot be submitted");
assert.equal(element("message-label").textContent, "想聊的內容");
assert.equal(element("save-bar").hidden, true);
assert.equal(element("album").hidden, true);

// Each conversation keeps its own unsent draft when the person switches modes.
element("message").value = "還沒送出的日常近況";
element("message").listeners.get("input")();
assert.equal(element("send").disabled, false);
requests.set("/api/photos/draft-photo", deferred());
const openDraftPhoto = run("selectPhoto('draft-photo')");
requests.get("/api/photos/draft-photo").resolve(photo("draft-photo"));
await openDraftPhoto;
assert.equal(element("message").value, "");
assert.equal(element("message-label").textContent, "想分享的故事");
element("message").value = "還沒送出的照片回憶";
element("message").listeners.get("input")();
await run("selectGeneral()");
assert.equal(element("message").value, "還沒送出的日常近況");
assert.equal(element("send").disabled, false);
await run("selectPhoto('draft-photo')");
assert.equal(element("message").value, "還沒送出的照片回憶");
element("message").value = "";
element("message").listeners.get("input")();
await run("selectGeneral()");

// Returning while a reply is still in flight keeps the pending state visible.
requests.set("/api/chat", deferred());
element("message").value = "切換後仍在處理";
const returningReply = element("chat-form").listeners.get("submit")({preventDefault() {}});
await run("selectPhoto('draft-photo')");
await run("selectGeneral()");
assert.ok(element("conversation").innerHTML.includes("切換後仍在處理"));
assert.equal(element("conversation")["aria-busy"], "true");
requests.get("/api/chat").resolve({exchange:{id:"returned"}});
await returningReply;
assert.equal(element("conversation")["aria-busy"], "false");

// A failed reply restores the draft and its local error even after switching away.
requests.set("/api/chat", deferred());
element("message").value = "失敗後請保留我";
const failedAway = element("chat-form").listeners.get("submit")({preventDefault() {}});
await run("selectPhoto('draft-photo')");
requests.get("/api/chat").resolve({__error:true, error:"暫時無法回覆"});
await failedAway;
const generalRetryId = run("state.retries.get('general').requestId");
requests.set("/api/photos/draft-photo/chat", deferred());
element("message").value = "照片裡的另一件事";
const photoAfterFailure = element("chat-form").listeners.get("submit")({preventDefault() {}});
requests.get("/api/photos/draft-photo/chat").resolve({exchange:{id:"photo-after-failure"}});
await photoAfterFailure;
assert.equal(run("state.retries.get('general').requestId"), generalRetryId, "Another conversation cannot overwrite this retry ID");
await run("selectGeneral()");
assert.equal(element("message").value, "失敗後請保留我");
assert.equal(element("composer-status").textContent, "暫時無法回覆");
assert.equal(element("composer-status").hidden, false);
element("message").value = "";
element("message").listeners.get("input")();

// General chat submits to its own route and never sends a photo ID.
requests.set("/api/chat", deferred());
element("message").value = "今天想聊種花。";
const generalReply = element("chat-form").listeners.get("submit")({preventDefault() {}});
requests.get("/api/chat").resolve({exchange:{id:"general-one"}});
await generalReply;
assert.equal(run("state.mode"), "general");
assert.equal(element("message").disabled, false);
assert.equal(run("state.retries.has('general')"), false);

// A slow previous selection must not replace the latest photo or its history.
requests.set("/api/photos/a", deferred());
requests.set("/api/photos/b", deferred());
const openA = run("selectPhoto('a')");
const openB = run("selectPhoto('b')");
requests.get("/api/photos/b").resolve(photo("b"));
await openB;
requests.get("/api/photos/a").resolve(photo("a"));
await openA;
assert.equal(run("state.detail.photo.id"), "b");
assert.equal(run("state.photoId"), "b");
assert.equal(element("message").disabled, false);

// A completed reply from the old photo may persist server-side, but it must
// never draw or auto-play on the photo the person switched to.
requests.set("/api/photos/b/chat", deferred());
element("message").value = "B 的故事";
const oldReply = element("chat-form").listeners.get("submit")({preventDefault() {}});
requests.set("/api/photos/c", deferred());
const openC = run("selectPhoto('c')");
requests.get("/api/photos/c").resolve(photo("c"));
await openC;
requests.get("/api/photos/b/chat").resolve({exchange:{id:"old", assistant_text:"舊的回覆"}});
await oldReply;
assert.equal(run("state.detail.photo.id"), "c");
assert.equal(element("reply-audio").playCount, 0);
assert.ok(!element("conversation").innerHTML.includes("舊的回覆"));

// Stop/switch guards remain effective even if a transport ignores abort.
requests.set("/api/speech", deferred());
const oldSpeech = run("speak('old', state.epoch)");
requests.set("/api/photos/d", deferred());
const openD = run("selectPhoto('d')");
requests.get("/api/photos/d").resolve(photo("d"));
await openD;
requests.get("/api/speech").resolve({audio_url:"/audio/old.wav"});
await oldSpeech;
assert.equal(element("reply-audio").playCount, 0);
assert.equal(element("reply-audio").hidden, true);

// Stored user text and captions must be rendered as data, not active markup.
run(`state.detail.exchanges = [{id:'safe', status:'completed', user_text:'<img src=x onerror=alert(1)>', assistant_text:'<script>bad()</script>'}]; conversation();`);
assert.ok(element("conversation").innerHTML.includes("&lt;img"));
assert.ok(!element("conversation").innerHTML.includes("<script>"));
run(`state.detail.exchanges = [{id:'missing', status:'completed', route:'health_education', user_text:'測試問題', assistant_text:'缺乏資料', sources:[]}]; conversation();`);
assert.ok(element("conversation").innerHTML.includes("沒有可供查閱的衛教來源"));
assert.ok(!element("conversation").innerHTML.includes("<a href="));

// Recording and reel controls remain real controls, rather than baked-in imagery.
run(`recordingControl(true);`);
assert.equal(element("record")["aria-pressed"], "true");
assert.equal(element("record-label").textContent, "結束錄音");
assert.ok(element("record").innerHTML.includes("microphone-off.svg"));
run(`releaseRecording();`);
assert.equal(element("record")["aria-pressed"], "false");
run(`state.photos = [{id:'d', title:'<img src=x onerror=alert(1)>', period:'大約 1976 年', place:'嘉義', people:'', notes:'<b>家屬補充</b>', image_url:'/photos/d.jpg', thumb_url:'/thumbs/d.jpg', display_url:'/display/d.jpg', story_count:1}]; flow.index = 0; gallery(); renderDetail();`);
assert.equal(element("photo-facts").textContent, "大約 1976 年 · 嘉義", "When and where, in one quiet line");
assert.equal(element("photo-notes").textContent, "<b>家屬補充</b>", "The family's note is shown as text, not markup");
assert.equal(element("photo-notes").hidden, false);
assert.ok(element("gallery").innerHTML.includes('src="/display/d.jpg"'), "The coverflow shows the sharp 1600 px copy, not the thumbnail");
assert.ok(element("gallery").innerHTML.includes('alt="&lt;img'), "Titles are text, not markup");
assert.equal(element("photo-count").hidden, true, "One photo needs no page number");
assert.equal(element("previous-photos").hidden, true, "…and no arrows");
assert.equal(element("photo-announce").textContent, "<img src=x onerror=alert(1)>，第 1 張，共 1 張");
assert.equal(element("previous-photos").disabled, true, "One photo has nowhere to move");
assert.equal(element("next-photos").disabled, true);

// Safe sources are persisted API metadata, escaped and shown by their original
// index. Malicious URL schemes/credentials are never made into clickable links.
run(`state.detail.exchanges = [{id:'sources', status:'completed', route:'health_education', user_text:'測試衛教', assistant_text:'測試回覆 [2]', sources:[{index:2,title:'<img src=x>',organization:'<script>bad()</script>',url:'https://example.org/education?a=1&b=2'},{index:3,title:'unsafe',url:'javascript:alert(1)'},{index:4,title:'credential',url:'https://secret@example.org/'}]}]; conversation();`);
assert.ok(element("conversation").innerHTML.includes('href="https://example.org/education?a=1&amp;b=2"'));
assert.ok(element("conversation").innerHTML.includes("[2] &lt;img"));
assert.ok(!element("conversation").innerHTML.includes('href="javascript:'));
assert.ok(!element("conversation").innerHTML.includes('href="https://secret'));
assert.ok(element("conversation").innerHTML.includes('rel="noopener noreferrer"'));
assert.ok(!element("conversation").innerHTML.includes("<script>"));

// Mode switches must also guard a late general reply or an old photo reply.
await run("selectGeneral()");
assert.equal(element("save-bar").hidden, true);
requests.set("/api/chat", deferred());
element("message").value = "遲到的一般回覆";
const lateGeneral = element("chat-form").listeners.get("submit")({preventDefault() {}});
await run("selectPhoto('d')");
requests.get("/api/chat").resolve({exchange:{id:"late-general"}});
await lateGeneral;
assert.equal(run("state.mode"), "photo");
assert.equal(run("state.detail.photo.id"), "d");
requests.set("/api/photos/d/chat", deferred());
element("message").value = "遲到的照片回覆";
const latePhoto = element("chat-form").listeners.get("submit")({preventDefault() {}});
await run("selectGeneral()");
requests.get("/api/photos/d/chat").resolve({exchange:{id:"late-photo"}});
await latePhoto;
assert.equal(run("state.mode"), "general");
assert.equal(element("reply-audio").playCount, 0);
assert.equal(element("save-story").disabled, true);
// Entering 回憶時光 shows the coverflow standing still and calls no API; moving it
// changes only the caption. The AI panel opens when the person presses 開始回憶.
run(`state.photos = [{id:'p1', title:'<b>結婚照</b>', period:'1970 年', place:'', people:'', notes:'', image_url:'/photos/p1.jpg', display_url:'/display/p1.jpg', story_count:0}, {id:'p2', title:'老家門口', period:'', place:'嘉義', people:'', notes:'', image_url:'/photos/p2.jpg', display_url:'/display/p2.jpg', story_count:2}]; flow.index = 0;`);
const beforeAlbum = capturedRequests.length;
await run("selectAlbum()");
assert.equal(run("state.mode"), "photo");
assert.equal(run("state.photoId"), null);
assert.equal(run("flow.open"), false, "No AI panel until the person asks for it");
assert.equal(element("album").hidden, false);
assert.ok(element("gallery").innerHTML.includes('data-photo="p2"'));
assert.equal(element("photo-title").textContent, "<b>結婚照</b>");
assert.equal(element("photo-count").textContent, "01 / 02");
assert.equal(element("photo-count").hidden, false); assert.equal(element("next-photos").hidden, false);
assert.equal(element("photo-notes").hidden, true, "No note, no empty line");
assert.equal(element("photo-story-state").textContent, "尚未留下回憶故事", "A short state by the caption, not a banner");
assert.ok(element("start-reminisce").innerHTML.includes("/icons/microphone.svg"), "開始回憶 carries a microphone");
assert.equal(element("photo-announce").textContent, "<b>結婚照</b>，第 1 張，共 2 張", "Screen readers hear the name and position");
element("next-photos").listeners.get("click")();
assert.equal(run("flow.index"), 1);
assert.equal(element("photo-title").textContent, "老家門口");
assert.equal(element("photo-facts").textContent, "嘉義");
assert.equal(element("photo-announce").textContent, "老家門口，第 2 張，共 2 張");
element("next-photos").listeners.get("click")();
assert.equal(run("flow.index"), 0, "The coverflow keeps going round");
element("previous-photos").listeners.get("click")();
assert.equal(run("flow.index"), 1);
element("previous-photos").listeners.get("click")();
assert.equal(capturedRequests.length, beforeAlbum, "Browsing photos calls no API");
assert.equal(element("story-panel").hidden, true);
requests.set("/api/photos/p1", deferred());
const starting = element("start-reminisce").listeners.get("click")();
assert.equal(run("flow.open"), true);
assert.equal(element("start-reminisce").disabled, true);
assert.equal(element("next-photos").disabled, true, "The photos hold still while talking");
requests.get("/api/photos/p1").resolve({photo:{id:"p1", title:"<b>結婚照</b>", period:"1970 年", place:"", people:"", notes:"", image_url:"/photos/p1.jpg"}, exchanges:[], stories:[]});
await starting;
assert.equal(run("state.detail.photo.id"), "p1", "開始回憶 opens the photo in the middle");
assert.ok(element("conversation").innerHTML.includes("我們來看這張「&lt;b&gt;結婚照&lt;/b&gt;」"), "The opener is built from the escaped title");
assert.ok(!element("conversation").innerHTML.includes("<b>"));
assert.equal(element("story-panel").hidden, false);
assert.equal(element("message").disabled, false);
const openedChat = element("conversation").innerHTML;
element("close-reminisce").listeners.get("click")();
assert.equal(run("flow.open"), false);
assert.equal(run("state.photoId"), "p1", "回到照片 keeps the conversation for later");
assert.equal(element("next-photos").disabled, false);
requests.delete("/api/photos/p1");
await element("start-reminisce").listeners.get("click")();
assert.equal(run("flow.open"), true);
assert.equal(element("conversation").innerHTML, openedChat, "Reopening the same photo keeps its chat without reloading");
assert.equal(run("state.busy"), false);
// A reply that arrives after the panel was closed is kept, but not read aloud.
run("state.voice = true"); element("auto-read").checked = true;
requests.set("/api/photos/p1/chat", deferred());
const requestsBeforeClosedReply = capturedRequests.length;
element("message").value = "那天大家都來了";
const closedReply = element("chat-form").listeners.get("submit")({preventDefault() {}});
element("change-photo").listeners.get("click")();
assert.equal(run("flow.open"), false, "換一張照片 goes back to choosing");
requests.set("/api/photos/p1", deferred());
requests.get("/api/photos/p1/chat").resolve({exchange:{id:"after-close"}});
requests.get("/api/photos/p1").resolve({photo:{id:"p1", title:"<b>結婚照</b>", period:"1970 年", place:"", people:"", notes:"", image_url:"/photos/p1.jpg"}, exchanges:[{id:"after-close", status:"completed", user_text:"那天大家都來了", assistant_text:"好熱鬧。"}], stories:[]});
await closedReply;
assert.ok(!capturedRequests.slice(requestsBeforeClosedReply).some(request => request.path === "/api/speech"), "Nothing is read aloud with the panel closed");
assert.ok(element("conversation").innerHTML.includes("好熱鬧。"));
run("state.voice = false"); element("auto-read").checked = false; requests.delete("/api/photos/p1");
element("next-photos").listeners.get("click")();
assert.equal(element("story-panel").hidden, true, "Another photo's caption shows; the first photo's stories step aside");
assert.equal(run("state.photoId"), "p1");
await run("selectAlbum()");
assert.equal(run("state.photoId"), "p1", "Pressing 回憶時光 again does not drop the current photo");
await run("selectGeneral()");
assert.equal(run("flow.open"), false);
// A suggestion becomes an editable draft, never a submitted question.
element("setup-dialog").close();
element("message").value = ""; element("message").listeners.get("input")();
const beforeSuggestionPosts = capturedRequests.filter(request => request.options.method === "POST").length;
const asked = run(`askVoCare("今天有什麼行程？")`);
await new Promise(done => setImmediate(done));
assert.equal(run("state.mode"), "general");
assert.equal(run("state.pendingChats.get('general')"), undefined, "A topic selection does not submit");
assert.equal(element("message").value, "今天有什麼行程？");
await asked;
assert.equal(capturedRequests.filter(request => request.options.method === "POST").length, beforeSuggestionPosts);
await run("selectHome()");
assert.equal(run("state.mode"), "home");
assert.equal(run("state.photoId"), null);
assert.equal(element("main-workspace").hidden, true);
// Reminder management uses explicit confirmation and the displayed version.
const reminder = {id:91, title:"<img src=x onerror=alert(1)>", remind_at:"2026-10-16T10:00:00+08:00",
  status:"active", state_label:"等待提醒", can_complete:true, can_cancel:true, can_retry:false};
requests.set("/api/reminders?scope=pending&offset=0", deferred());
// 今日提醒 card: 查看與管理所有提醒 opens the management list.
element("manage-reminders").listeners.get("click")();
requests.get("/api/reminders?scope=pending&offset=0").resolve({rows:[reminder], total:1, notifications:{enabled:true,running:true}});
await new Promise(done => setImmediate(done));
assert.equal(element("reminder-dialog").open, true);
assert.ok(element("reminder-management-list").innerHTML.includes("&lt;img src=x"));
assert.ok(!element("reminder-management-list").innerHTML.includes("<img src=x"));
assert.ok(element("reminder-notice").textContent.includes("VoCare 服務開啟期間"));
const chooseCancel = () => element("reminder-management-list").listeners.get("click")({target:{closest:() => ({dataset:{reminderId:"91",reminderOperation:"cancel"}})}});
chooseCancel();
assert.equal(element("reminder-confirm-dialog").open, true);
assert.equal(capturedRequests.filter(row => row.path === "/api/reminders/91").length, 0, "Opening confirmation never cancels");
requests.set("/api/reminders/91", deferred());
const confirming = element("reminder-confirm-form").listeners.get("submit")({preventDefault() {}});
const duplicate = element("reminder-confirm-form").listeners.get("submit")({preventDefault() {}});
await duplicate;
assert.equal(capturedRequests.filter(row => row.path === "/api/reminders/91").length, 1, "Double click submits once");
const body = JSON.parse(capturedRequests.find(row => row.path === "/api/reminders/91").options.body);
assert.equal(body.confirm, true);
assert.equal(body.expected_remind_at, reminder.remind_at);
assert.equal(body.expected_title, reminder.title);
requests.get("/api/reminders/91").resolve({__error:true,error:"提醒已變更，請重新整理"});
await confirming;
assert.equal(element("reminder-confirm-dialog").open, true);
assert.equal(element("reminder-confirm-error").textContent, "提醒已變更，請重新整理");
assert.equal(run("reminderPage.busy"), false);

// A failed refresh after a committed operation never reports cancellation failed.
requests.set("/api/reminders/91", deferred());
requests.set("/api/today", deferred());
requests.get("/api/today").resolve({__error:true,error:"synthetic refresh failure"});
const committed = element("reminder-confirm-form").listeners.get("submit")({preventDefault() {}});
requests.get("/api/reminders/91").resolve({reminder:{...reminder,status:"cancelled"}});
await committed;
assert.equal(element("reminder-confirm-dialog").open, false);
assert.equal(run("reminderPage.target"), null);
assert.ok(element("status").textContent.includes("提醒操作已儲存"));
requests.delete("/api/today");

// Switching categories ignores a late response from the previous category.
requests.set("/api/reminders?scope=pending&offset=0", deferred());
requests.set("/api/reminders?scope=history&offset=0", deferred());
const pendingPage = run("loadReminders('pending')");
const historyPage = run("loadReminders('history')");
requests.get("/api/reminders?scope=history&offset=0").resolve({rows:[{...reminder,status:"cancelled",state_label:"已取消",can_complete:false,can_cancel:false}],total:1});
await historyPage;
requests.get("/api/reminders?scope=pending&offset=0").resolve({rows:[reminder],total:1});
await pendingPage;
assert.equal(run("reminderPage.scope"), "history");
assert.ok(element("reminder-management-list").innerHTML.includes("已取消"));
assert.ok(!element("reminder-management-list").innerHTML.includes("data-reminder-operation"));

// An action belongs to the list the person clicked, not another list's cache.
element("reminder-dialog").close();
await run("selectHome()");
for (const operation of ["complete", "cancel", "retry"]) {
  const fresh = {...reminder, title:"已改期的合成提醒", remind_at:"2026-10-16T14:00:00+08:00",
    status:operation === "retry" ? "failed" : "active", can_retry:operation === "retry"};
  context.oldReminder = reminder; context.freshReminder = fresh;
  run("reminderPage.rows = [oldReminder]; state.today.reminders = [freshReminder]; renderHome();");
  const event = {target:{closest:() => ({dataset:{reminderId:"91",reminderOperation:operation}})}};
  element("reminder-list").listeners.get("click")(event);
  assert.equal(element("reminder-confirm-dialog").open, true);
  assert.equal(run("reminderPage.target.remind_at"), fresh.remind_at, "Home must use its displayed schedule");
  assert.equal(run("reminderPage.target.status"), fresh.status);
  assert.equal(run("reminderPage.target.title"), fresh.title);
  element("reminder-confirm-dialog").close(); run("reminderPage.target = null");

  // The reverse direction must also keep the management list's own snapshot.
  run("reminderPage.rows = [freshReminder]; state.today.reminders = [oldReminder]; renderReminderManagement();");
  element("reminder-management-list").listeners.get("click")(event);
  assert.equal(run("reminderPage.target.remind_at"), fresh.remind_at);
  assert.equal(run("reminderPage.target.status"), fresh.status);
  element("reminder-confirm-dialog").close(); run("reminderPage.target = null");
}
run("reminderPage.rows = [{...oldReminder, status:'cancelled', can_complete:false, can_cancel:false}]; state.today.reminders = [freshReminder]; renderHome();");
element("reminder-list").listeners.get("click")({target:{closest:() => ({dataset:{reminderId:"91",reminderOperation:"complete"}})}});
assert.equal(element("reminder-confirm-dialog").open, true, "A stale history cache cannot disable a current home action");
element("reminder-confirm-dialog").close(); run("reminderPage.target = null; state.today.reminders = []");
element("reminder-list").listeners.get("click")({target:{closest:() => ({dataset:{reminderId:"91",reminderOperation:"complete"}})}});
assert.equal(element("reminder-confirm-dialog").open, false, "Never fall back to an entry absent from the clicked list");
assert.equal(run("reminderPage.target"), null);

// The global bell reveals reminders from chat or a photo and preserves drafts.
for (const mode of ["general", "photo"]) {
  const openConversation = () => run(mode === "general" ? "selectGeneral()" : "selectPhoto('bell-photo')");
  if (mode === "photo") {
    requests.set("/api/photos/bell-photo", deferred());
    requests.get("/api/photos/bell-photo").resolve(photo("bell-photo"));
  }
  await openConversation();
  const draft = `${mode} 尚未送出的合成草稿`;
  element("message").value = draft; element("message").listeners.get("input")();
  const scrolls = element("reminder-card").scrollCount || 0;
  await element("bell").listeners.get("click")();
  assert.equal(run("state.mode"), "home");
  assert.equal(element("home").hidden, false);
  assert.equal(element("reminder-card").scrollCount, scrolls + 1);
  await openConversation();
  assert.equal(element("message").value, draft, "Opening reminders must not discard the conversation draft");
}
// A slow overview response must not scroll a hidden card after navigating away.
await run("selectGeneral()");
requests.set("/api/today", deferred());
const bellScrolls = element("reminder-card").scrollCount;
const openingReminders = element("bell").listeners.get("click")();
assert.equal(run("state.mode"), "home");
await run("selectGeneral()");
requests.get("/api/today").resolve({reminders:[], health:[]});
await openingReminders;
assert.equal(run("state.mode"), "general");
assert.equal(element("reminder-card").scrollCount, bellScrolls);
requests.delete("/api/today");
// 家人聯絡 shows typed contacts as text, hands calls to the device's own apps
// and keeps conversation drafts where they were.
await run("selectGeneral()");
element("message").value = "合成聊天草稿"; element("message").listeners.get("input")();
requests.set("/api/contacts", deferred());
const openingFamily = run("selectFamily()");
assert.equal(run("state.mode"), "family");
assert.equal(element("family").hidden, false);
assert.equal(element("family-heading").hidden, false);
assert.equal(element("main-workspace").hidden, true, "No chat or photo stage behind the family page");
assert.equal(element("home").hidden, true);
assert.ok(element("contact-panel").innerHTML.includes("正在讀取"), "No contact is shown before the list arrives");
const daughter = "a".repeat(32), son = "b".repeat(32);
requests.get("/api/contacts").resolve({contacts:[
  {id:daughter, relation:"<b>女兒</b>", name:"雅婷", phone:"0912-345-678", dial:"0912345678", photo_url:""},
  {id:son, relation:"兒子", name:"", phone:"", dial:"", photo_url:`/contacts/${son}.jpg?v=1`}],
  remembered:[{id:1, content:"<i>雅婷住台中</i>"}, {id:2, content:"孫女在讀國小"}]});
await openingFamily;
const familyPanel = element("contact-panel").innerHTML;
for (const scheme of ["tel", "facetime", "sms"]) assert.ok(familyPanel.includes(`href="${scheme}:0912345678"`), `${scheme} link uses only the digits`);
assert.ok(familyPanel.includes("打電話給&lt;b&gt;女兒") && !familyPanel.includes("<b>女兒"), "Typed names are text, not markup");
assert.ok(element("contact-row").innerHTML.includes(`data-contact="${daughter}" aria-pressed="true"`), "The first person is chosen");
assert.equal(element("contact-add").hidden, false, "Adding someone sits in the card heading");
assert.ok(!element("contact-row").innerHTML.includes("data-contact-add"), "The list holds only people");
for (const missing of ["上次聯絡", "留言", "通話紀錄"]) assert.ok(!familyPanel.includes(missing), `No made-up ${missing}`);
assert.ok(element("remembered-list").innerHTML.includes("&lt;i&gt;雅婷住台中"), "Memories naming the chosen person, as text");
assert.ok(!element("remembered-list").innerHTML.includes("孫女在讀國小"), "Only memories about the chosen person");
element("contact-row").listeners.get("click")({target:{closest:selector => selector === "[data-contact]" ? {dataset:{contact:son}} : null}});
assert.equal(run("familyPage.selected"), son);
assert.ok(element("remembered-list").innerHTML.includes("目前還沒有與這位家人相關的記憶") && !element("remembered-list").innerHTML.includes("雅婷"),
  "Choosing someone else shows what is remembered about them, or says there is nothing");
assert.ok(!element("contact-panel").innerHTML.includes("tel:") && element("contact-panel").innerHTML.includes("補上電話號碼"),
  "Without a number there is nothing to dial, only a way to add one");
await run("selectGeneral()");
assert.equal(element("message").value, "合成聊天草稿");
await run("selectFamily()");
await run("selectAlbum()");
assert.notEqual(element("message").value, "合成聊天草稿", "Passing through 家人聯絡 must not copy the chat draft into the album");
requests.delete("/api/contacts");
// 機器人狀態 is an empty shell until a robot is connected: it requests nothing,
// shows no readings and offers no control that can be pressed.
await run("selectGeneral()");
element("message").value = "合成聊天草稿"; element("message").listeners.get("input")();
const requestsBeforeRobot = capturedRequests.length;
element("robot-nav").listeners.get("click")();
assert.equal(run("state.mode"), "robot");
assert.equal(element("robot").hidden, false);
assert.equal(element("robot-heading").hidden, false);
assert.equal(element("family").hidden, true);
assert.equal(element("main-workspace").hidden, true);
assert.equal(capturedRequests.length, requestsBeforeRobot, "No robot data is requested");
const robotMarkup = html.slice(html.indexOf('<section id="robot"'), html.indexOf('<section id="story-library"'));
assert.ok(robotMarkup.includes("尚未連接機器人"));
assert.ok(!/\d+(?:\.\d+)?\s*(?:%|m\b|Hz|°)/.test(robotMarkup), "The shell shows no distances, rates, angles or battery levels");
const robotButtons = robotMarkup.match(/<button[^>]*>/g) || [];
const robotDisclosures = robotButtons.filter(button => /aria-expanded=/.test(button));
assert.equal(robotDisclosures.length, 3, "Only the three folded details can be opened");
assert.ok(robotButtons.some(button => button.includes('aria-describedby="pause-note"')), "Pausing is offered but not pressable");
assert.ok(robotButtons.filter(button => !robotDisclosures.includes(button)).every(button => /\bdisabled\b/.test(button)), "Pause and movement controls cannot be pressed");
assert.ok(/<template id="robot-manual-control">[\s\S]*class="dpad"[\s\S]*<\/template>/.test(robotMarkup), "The manual pad is kept but not rendered");
// A heard sound is not a call: call recognition is shown as its own, unfinished feature.
assert.ok(robotMarkup.includes('<span>呼喚辨識</span><strong id="call-state">開發中</strong>'));
assert.ok(!robotMarkup.includes("已偵測到長者呼喚"), "No call is shown before call recognition confirms one");
assert.ok(!/id="robot-log-toggle"[^>]*disabled/.test(robotMarkup), "The activity log stays readable while the robot is offline");
// With no robot source the page renders the real state; numbers only ever come from a report.
assert.equal(element("robot-state").textContent, "尚未連線");
assert.equal(element("robot-activity").textContent, "尚未連線");
assert.equal(element("sound-state").textContent, "尚未連線");
assert.equal(element("call-state").textContent, "開發中");
assert.ok(element("robot-last-call").innerHTML.includes("尚無資料"), "No last call while call recognition is unfinished");
assert.ok(robotMarkup.includes("環境掃描") && robotMarkup.includes("<span>目前活動</span>"));
assert.equal(element("auto-task").textContent, "等待連線");
assert.ok(element("robot-battery").innerHTML.includes("尚無資料") && element("sound-bearing").innerHTML.includes("尚無資料"));
assert.equal(element("sound-ray").hidden, "", "No bearing is drawn without sound data");
run(`renderRobot({connected:true, activity:"listening", battery_percent:80, sound:{state:"heard", bearing_deg:-35, heard_at:new Date().toISOString()}, call:{available:true, active:false}})`);
assert.equal(element("robot-state").textContent, "正在聆聽");
assert.equal(element("robot-battery").textContent, "80%");
assert.equal(element("sound-state").textContent, "偵測到聲音");
assert.equal(element("sound-bearing").textContent, "左前方 35°");
assert.equal(element("sound-ray").transform, "rotate(-35 100 100)");
assert.equal(element("sound-ray").hidden, undefined);
assert.equal(element("call-state").textContent, "等待呼喚", "A heard sound alone is never a call");
assert.equal(element("robot-last-call").textContent, "尚無紀錄");
assert.notEqual(element("scan-empty").hidden, true, "Robot status alone never claims a live scan");
run(`renderRobot({connected:true, sound:{state:"heard", bearing_deg:120}, call:{available:false, active:true}})`);
assert.equal(element("call-state").textContent, "開發中", "Only working call recognition can report a call");
assert.ok(element("robot-last-call").innerHTML.includes("尚無資料"));
assert.equal(element("sound-bearing").textContent, "右後方 120°");
run(`renderRobot({connected:true, activity:"confirming_call", sound:{state:"listening", bearing_deg:0}, call:{available:true, active:true, last_at:new Date().toISOString()}, autonomy:{ready:true, task:"approaching"}})`);
assert.equal(element("robot-state").textContent, "正在確認呼喚");
assert.equal(element("call-state").textContent, "已偵測到長者呼喚");
assert.match(element("robot-last-call").textContent, /^\d{2}:\d{2}$/);
assert.equal(element("sound-bearing").textContent, "正前方");
assert.equal(element("auto-mode").textContent, "已啟用");
assert.equal(element("auto-task").textContent, "正在靠近");
run(`renderRobot({connected:true})`);
assert.equal(element("robot-connection").textContent, "已連線");
assert.ok(element("robot-state").innerHTML.includes("尚無資料") && element("robot-activity").innerHTML.includes("尚無資料"), "Being connected alone says nothing about what the robot is doing");
assert.equal(element("sound-state").textContent, "尚未連線", "A connected robot without a microphone report is not listening");
assert.equal(element("auto-mode").textContent, "尚未啟用");
assert.ok(element("auto-task").innerHTML.includes("尚無資料"));
run(`renderRobot({connected:false, call:{available:true, last_at:"2026-10-01T10:30:00+08:00"}})`);
assert.equal(element("call-state").textContent, "尚未連線");
assert.equal(element("robot-last-call").textContent, "10/1 10:30", "An earlier call stays visible while the robot is offline");
assert.equal(element("auto-task").textContent, "等待連線");
run(`renderRobot({connected:false, connection_lost:true})`);
assert.equal(element("robot-connection").textContent, "連線中斷");
assert.equal(element("robot-state").textContent, "連線中斷");
run("renderRobot(null)");
assert.equal(element("robot-state").textContent, "尚未連線");
assert.equal(element("robot-connection").textContent, "尚未連線");
// Opening the activity log or the device details fetches nothing and invents no events.
for (const [toggle, panel] of [["robot-log-toggle", "robot-log-panel"], ["robot-parts-toggle", "robot-parts-panel"], ["robot-tech-toggle", "robot-tech-panel"]]) {
  element(panel).hidden = true;
  element(toggle).listeners.get("click")();
  assert.equal(element(panel).hidden, false);
  assert.equal(element(toggle)["aria-expanded"], "true");
  element(toggle).listeners.get("click")();
  assert.equal(element(panel).hidden, true);
  assert.equal(element(toggle)["aria-expanded"], "false");
}
assert.ok(robotMarkup.includes("目前尚無活動紀錄"));
assert.equal(capturedRequests.length, requestsBeforeRobot, "Opening robot details requests nothing");
// 環境即時掃描 subscribes to the robot's Foxglove Bridge only when the server names one. The scan
// below is synthetic test input, built byte by byte as ROS 2 CDR; the page itself never makes points.
assert.equal(element("scan-state").textContent, "尚未連線");
assert.equal(element("robot-scan-status").textContent, "尚未設定連線位置");
class FakeSocket {
  constructor(url, protocols) { Object.assign(this, {url, protocols, protocol:"", sent:[], closed:false}); FakeSocket.all.push(this); }
  send(data) { this.sent.push(JSON.parse(data)); }
  close() { this.closed = true; this.onclose?.(); }
}
FakeSocket.all = [];
context.WebSocket = FakeSocket;
function laserScanMessage(subscription, {frameId = "laser", angleMin = 0, angleIncrement = Math.PI / 2, rangeMin = 0.15, rangeMax = 12, ranges}) {
  const name = new TextEncoder().encode(frameId), frameLength = name.length + 1, floats = 4 + Math.ceil((12 + frameLength) / 4) * 4;
  const buffer = new ArrayBuffer(13 + floats + 7 * 4 + 4 + ranges.length * 4 + 4), view = new DataView(buffer);
  view.setUint8(0, 1); view.setUint32(1, subscription, true); view.setBigUint64(5, 0n, true);  // Foxglove message data
  view.setUint16(13, 0x0001); view.setInt32(17, 1760000000, true); view.setUint32(21, 0, true); view.setUint32(25, frameLength, true);
  new Uint8Array(buffer, 29, name.length).set(name);
  let at = 13 + floats;
  for (const value of [angleMin, angleMin + angleIncrement * (ranges.length - 1), angleIncrement, 0, 0.14, rangeMin, rangeMax]) { view.setFloat32(at, value, true); at += 4; }
  view.setUint32(at, ranges.length, true); at += 4;
  for (const value of ranges) { view.setFloat32(at, value, true); at += 4; }
  return buffer;
}
run(`configureRobotScan({url:"ws://robot-pi:8765", topic:"/scan", yaw_deg:0})`);
let scanSocket = FakeSocket.all.at(-1);
assert.equal(scanSocket.url, "ws://robot-pi:8765");
assert.deepEqual([...scanSocket.protocols], ["foxglove.websocket.v1"]);
assert.equal(element("scan-state").textContent, "正在連線");
scanSocket.protocol = "foxglove.websocket.v1"; scanSocket.onopen();
assert.equal(element("scan-state").textContent, "正在連線", "An open socket is not yet a scan");
assert.equal(element("robot-connection").textContent, "已連線");
assert.ok(element("robot-state").innerHTML.includes("尚無資料"), "A working link says nothing about what the robot is doing");
assert.equal(element("part-esp32").textContent, "尚未連線", "The LiDAR link never vouches for the ESP32");
scanSocket.onmessage({data:JSON.stringify({op:"serverInfo", name:"foxglove_bridge", capabilities:[]})});
assert.equal(element("part-ros").textContent, "已連線");
scanSocket.onmessage({data:JSON.stringify({op:"advertise", channels:[{id:4, topic:"/tf", encoding:"cdr", schemaName:"tf2_msgs/msg/TFMessage"}, {id:9, topic:"/scan", encoding:"cdr", schemaName:"sensor_msgs/msg/LaserScan"}]})});
assert.deepEqual(scanSocket.sent, [{op:"subscribe", subscriptions:[{id:1, channelId:9}]}], "Only /scan is subscribed");
scanSocket.onmessage({data:new ArrayBuffer(10)});
assert.equal(element("scan-state").textContent, "正在連線", "A broken frame is skipped, not drawn");
// Ahead 2 m, left 1 m, then no return (NaN), past range_max and closer than range_min.
scanSocket.onmessage({data:laserScanMessage(1, {ranges:[2, 1, NaN, 20, 0.05]})});
assert.equal(element("scan-state").textContent, "掃描中");
assert.equal(element("scan-points").d, "M200.0 75.3h0M137.7 200.0h0", "Ahead is drawn up, left is drawn left, invalid returns are dropped");
assert.equal(element("robot-scan-points").textContent, "2 / 5");
assert.equal(element("scan-range").textContent, "外圈 3 公尺");
assert.equal(element("robot-scan-range").textContent, "0.15–12 公尺");
assert.equal(element("robot-source").textContent, "/scan（laser）");
assert.equal(element("scan-empty").hidden, true);
assert.equal(element("part-lidar").textContent, "掃描中");
assert.equal(element("robot-sensing").textContent, "運作中");
run("robotScan.arrivals = [1000, 1137, 1274, 1411]; showScan()");
assert.equal(element("robot-scan-rate").textContent, "7.3 Hz", "The rate is measured from arrivals");
run(`configureRobotScan({url:"ws://robot-pi:8765", topic:"/scan", yaw_deg:90})`);
scanSocket = FakeSocket.all.at(-1); scanSocket.protocol = "foxglove.websocket.v1"; scanSocket.onopen();
scanSocket.onmessage({data:JSON.stringify({op:"advertise", channels:[{id:9, topic:"/scan", encoding:"cdr", schemaName:"sensor_msgs/msg/LaserScan"}]})});
const subscribed = () => scanSocket.sent.at(-1).subscriptions[0].id;
scanSocket.onmessage({data:laserScanMessage(subscribed(), {ranges:[2]})});
assert.equal(element("scan-points").d, "M75.3 200.0h0", "A LiDAR turned 90° left sees its own front on the robot's left");
// No new scan: the old points are taken down, not left looking live.
run("scanStale()");
assert.equal(element("scan-state").textContent, "資料中斷");
assert.equal(element("scan-points").d, "");
assert.equal(element("scan-empty").hidden, false);
assert.equal(element("scan-empty-title").textContent, "LiDAR 資料中斷");
assert.ok(element("robot-scan-rate").innerHTML.includes("尚無資料"));
scanSocket.onmessage({data:laserScanMessage(subscribed(), {ranges:[2]})});
assert.equal(element("scan-state").textContent, "掃描中");
assert.equal(run("robotScan.arrivals.length"), 1, "Arrivals from before a break never count toward the rate");
scanSocket.onmessage({data:JSON.stringify({op:"unadvertise", channelIds:[9]})});
assert.equal(element("scan-state").textContent, "資料中斷", "A withdrawn /scan is a break, not a frozen scan");
const oldSubscription = subscribed();
scanSocket.onmessage({data:JSON.stringify({op:"advertise", channels:[{id:12, topic:"/scan", encoding:"cdr", schemaName:"sensor_msgs/msg/LaserScan"}]})});
assert.deepEqual(scanSocket.sent.at(-1), {op:"subscribe", subscriptions:[{id:oldSubscription + 1, channelId:12}]});
scanSocket.onmessage({data:laserScanMessage(oldSubscription, {ranges:[2]})});
assert.equal(element("scan-state").textContent, "資料中斷", "Messages for an old subscription are ignored");
scanSocket.onclose();
assert.equal(element("robot-connection").textContent, "連線中斷");
assert.equal(element("part-pi").textContent, "連線中斷");
assert.equal(element("scan-state").textContent, "資料中斷");
// A wrong message type or a server that is not a Foxglove Bridge fails plainly.
run("scanConnect()");
scanSocket = FakeSocket.all.at(-1); scanSocket.protocol = "foxglove.websocket.v1"; scanSocket.onopen();
scanSocket.onmessage({data:JSON.stringify({op:"advertise", channels:[{id:3, topic:"/scan", encoding:"json", schemaName:"std_msgs/msg/String"}]})});
assert.equal(element("scan-state").textContent, "連線失敗");
assert.match(element("scan-empty-text").textContent, /不是 LaserScan/);
run(`configureRobotScan({url:"ws://robot-pi:8766", topic:"/scan", yaw_deg:0})`);
scanSocket = FakeSocket.all.at(-1); scanSocket.onopen();
assert.equal(element("scan-state").textContent, "連線失敗");
assert.equal(scanSocket.closed, true);
assert.equal(capturedRequests.length, requestsBeforeRobot, "The scan stream never goes through the VoCare server");
// Leaving the page lets go of the socket, timers and the last scan.
run(`configureRobotScan({url:"ws://robot-pi:8765", topic:"/scan", yaw_deg:0})`);
scanSocket = FakeSocket.all.at(-1); scanSocket.protocol = "foxglove.websocket.v1"; scanSocket.onopen();
await run("selectAlbum()");
assert.equal(scanSocket.closed, true);
assert.equal(run("robotScan.socket"), null);
assert.equal(element("scan-state").textContent, "尚未連線");
assert.equal(element("robot-connection").textContent, "尚未連線");
const socketsBeforeReturn = FakeSocket.all.length;
element("robot-nav").listeners.get("click")();
assert.equal(FakeSocket.all.length, socketsBeforeReturn + 1, "Coming back connects again, once");
await run("selectGeneral()");
run("configureRobotScan(null)");
await run("selectAlbum()");
assert.notEqual(element("message").value, "合成聊天草稿", "Passing through 機器人狀態 must not copy the chat draft into the album");
await run("selectGeneral()");
assert.equal(element("message").value, "合成聊天草稿");
// A camera file name never shows as the title; the server's display name does.
run(`state.photos = [{id:'pf', title:'178914257731207_P30769521', display_title:'未命名的照片', period:'', place:'', people:'', story_count:0, display_url:'/display/pf.jpg', rotation:0}]; flow.index = 0; flow.key = ""; gallery();`);
assert.equal(element("photo-title").textContent, "未命名的照片");
assert.ok(element("gallery").innerHTML.includes('alt="未命名的照片"') && !element("gallery").innerHTML.includes("178914257731207"));
assert.equal(run("photoName({title:'出去玩'})"), "出去玩");
run("photoTurn.saved = 90; photoTurn.value = 90; turnPhoto(90)");
assert.equal(run("photoTurn.value"), 180);
run("turnPhoto(-90); turnPhoto(-90); turnPhoto(-90)");
assert.equal(run("photoTurn.value"), 270, "Quarter turns wrap around");
// The date line is what the camera or the family recorded; nothing is guessed.
run(`state.photos = [{id:'pd', title:'IMG_1', display_title:'2023 年 9 月的回憶', date_label:'2023 年 9 月 15 日', period:'', place:'台中', people:'', story_count:0, display_url:'/display/pd.jpg'}]; flow.index = 0; flow.key = ""; gallery();`);
assert.equal(element("photo-title").textContent, "2023 年 9 月的回憶");
assert.equal(element("photo-facts").textContent, "2023 年 9 月 15 日 · 台中");
assert.equal(run("photoName({})"), "珍貴的回憶");
// Success is a toast that leaves the page in place; the privacy note opens on request.
run(`toast("照片已成功儲存")`);
assert.equal(element("toast-message").textContent, "照片已成功儲存");
element("privacy-open").listeners.get("click")();
assert.equal(element("privacy-dialog").open, true); element("privacy-dialog").close();
// Deleting asks first in its own dialog; nothing is sent until 確定刪除.
run(`state.photos = [{id:'pa', title:'甲', story_count:0, display_url:'/display/pa.jpg'}, {id:'pb', title:'<b>乙</b>', story_count:2, display_url:'/display/pb.jpg'}, {id:'pc', title:'丙', story_count:0, display_url:'/display/pc.jpg'}]; flow.index = 2; flow.key = "";`);
requests.set("/api/photos/pb", deferred());
const openingB = run("selectPhoto('pb')");
requests.get("/api/photos/pb").resolve({photo:{id:"pb", title:"<b>乙</b>", period:"", place:"", people:"", notes:""}, exchanges:[{id:"x1", status:"completed", user_text:"乙的原話", assistant_text:"好", saved:true}], stories:[{id:"s1", title:"第一段", content:"乙的原話", created_at:"2026-10-16T00:00:00+00:00", turn_ids:["x1"]}, {id:"s2", title:"第二段", content:"另一段", created_at:"2026-10-16T00:00:00+00:00", turn_ids:["x2"]}]});
await openingB; requests.delete("/api/photos/pb");
assert.equal(run("flow.index"), 1, "Opening a photo puts it in the middle");
assert.equal(element("photo-story-state").textContent, `已留下 ${run("state.detail.stories.length")} 段回憶故事`, "The opened photo counts its loaded stories");
assert.ok(element("stories").innerHTML.includes('data-delete-story="s1"'));
run("editingId = 'pb'");
const beforeDelete = capturedRequests.length;
element("photo-delete").listeners.get("click")();
assert.equal(element("delete-dialog").open, true);
assert.equal(capturedRequests.length, beforeDelete, "The first tap only asks");
assert.equal(element("delete-title").textContent, "刪除「<b>乙</b>」這張照片？");
assert.ok(element("delete-text").textContent.includes("2 段留下的故事") && element("delete-text").textContent.includes("VoCare 記得的事"));
// A failure keeps everything and says why in the dialog.
requests.set("/api/photos/pb/delete", deferred());
const failing = element("delete-form").listeners.get("submit")({preventDefault() {}});
requests.get("/api/photos/pb/delete").resolve({__error:true, error:"暫時無法刪除"});
await failing;
assert.equal(run("state.photos.length"), 3); assert.equal(element("delete-dialog").open, true);
assert.equal(element("delete-error").textContent, "暫時無法刪除"); assert.equal(element("delete-error").hidden, false);
requests.set("/api/photos/pb/delete", deferred());
const deleting = element("delete-form").listeners.get("submit")({preventDefault() {}});
assert.ok(JSON.parse(capturedRequests.at(-1).options.body).confirm === true);
requests.get("/api/photos/pb/delete").resolve({deleted:"pb", exchanges:1, stories:2});
await deleting;
assert.deepEqual(JSON.parse(run("JSON.stringify(state.photos.map(photo => photo.id))")), ["pa", "pc"]);
assert.equal(run("state.photoId"), null, "The deleted photo's chat is closed");
assert.equal(run("state.drafts.has('photo:pb')"), false);
assert.equal(run("flow.index"), 1, "The next photo moves into the middle");
assert.equal(element("photo-title").textContent, "丙");
assert.equal(element("delete-dialog").open, false);
assert.ok(element("toast-message").textContent.includes("已刪除"), "A finished deletion is a toast, not a banner");
requests.delete("/api/photos/pb/delete");
// Already deleted elsewhere (404) counts as deleted.
run("askDelete({photo:state.photos[0]})");
requests.set("/api/photos/pa/delete", deferred());
const gone = element("delete-form").listeners.get("submit")({preventDefault() {}});
requests.get("/api/photos/pa/delete").resolve({__error:true, error:"找不到這張照片或這段對話。", status:404});
await gone;
assert.deepEqual(JSON.parse(run("JSON.stringify(state.photos.map(photo => photo.id))")), ["pc"], "A photo already gone is removed here too");
assert.equal(element("delete-dialog").open, false);
// Deleting one story keeps the photo and re-reads its list.
requests.set("/api/photos/pc", deferred());
const openingC = run("selectPhoto('pc')");
requests.get("/api/photos/pc").resolve({photo:{id:"pc", title:"丙", period:"", place:"", people:"", notes:""}, exchanges:[], stories:[{id:"s9", title:"<i>丙的故事</i>", content:"原話", created_at:"2026-10-16T00:00:00+00:00", turn_ids:[]}]});
await openingC;
element("stories").listeners.get("click")({target:{closest:() => ({dataset:{deleteStory:"s9"}})}});
assert.equal(element("delete-title").textContent, "刪除「<i>丙的故事</i>」這段故事？");
requests.set("/api/photos/pc/stories/s9/delete", deferred());
requests.set("/api/photos/pc", deferred());
const deletingStory = element("delete-form").listeners.get("submit")({preventDefault() {}});
requests.get("/api/photos/pc/stories/s9/delete").resolve({deleted:"s9"});
requests.get("/api/photos/pc").resolve({photo:{id:"pc", title:"丙", period:"", place:"", people:"", notes:""}, exchanges:[], stories:[]});
await deletingStory;
assert.equal(run("state.photoId"), "pc"); assert.equal(run("state.detail.stories.length"), 0);
assert.ok(element("stories").innerHTML.includes("聊完後，選擇想留下的段落"));
requests.delete("/api/photos/pc"); requests.delete("/api/photos/pc/stories/s9/delete"); requests.delete("/api/photos/pa/delete");
await run("selectGeneral()");
// Film-style caption: one line at a time, led by the voice's own clock; a stop keeps the line on screen.
assert.equal(run(`firstCaptionLine("好的。巷口的雜貨店一定有很多回憶。那時候你最常去買什麼？[1]\\n\\n參考來源：[1]")`), "好的。巷口的雜貨店一定有很多回憶。");
assert.equal(run(`firstCaptionLine("先休息一下，或許喝點溫水、放鬆一下頭部也會有幫助，如果疼痛一直持續或越來越厲害，建議儘快就醫。")`), "先休息一下，或許喝點溫水、放鬆一下頭部也會有幫助，");
assert.equal(run(`captionPlain("吃藥前先問醫師。[1]\\n\\n參考來源：[1]")`), "吃藥前先問醫師。");
const captionSegments = JSON.stringify([{text:"第一句。", start:0, end:1.2}, {text:"第二句。", start:1.32, end:2.5}]);
assert.equal(run(`captionAt(${captionSegments}, 0)`), "第一句。");
assert.equal(run(`captionAt(${captionSegments}, 1.0)`), "第一句。");
assert.equal(run(`captionAt(${captionSegments}, 1.3)`), "第二句。");
run(`captionBegin("caption-test", "第一句。"); caption.audio = {segments:${captionSegments}, run:caption.run}`);
assert.equal(element("caption-text")["aria-live"], "off");  // the voice says it; the caption is not announced again
element("reply-audio").currentTime = 2; element("reply-audio").paused = true;
element("reply-audio").listeners.get("timeupdate")();
assert.equal(run("caption.text"), "第二句。");
run("stopAudio()");
assert.equal(run("caption.syncing"), false); assert.equal(run("caption.text"), "第二句。");
assert.equal(element("caption-text")["aria-live"], "polite");
element("reply-audio").currentTime = 0; element("reply-audio").listeners.get("timeupdate")();
assert.equal(run("caption.text"), "第二句。");  // the stopped sync no longer moves it
console.log("PASS home / client races / sources / chat / mode isolation / coverflow and AI panel / reminder confirmation, list snapshots, bell navigation, refresh recovery, photo and story deletion, family contacts and the robot shell");
