// Real client code with isolated HTTP fixtures and a fake recorder, never a browser/microphone.
import assert from "node:assert/strict";
import {test} from "node:test";
import fs from "node:fs";
import vm from "node:vm";
import {webcrypto} from "node:crypto";

const source = fs.readFileSync(new URL("../app/reminiscence/web/app.js", import.meta.url), "utf8");
const html = fs.readFileSync(new URL("../app/reminiscence/web/index.html", import.meta.url), "utf8");
const ids = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]));
const styles = fs.readFileSync(new URL("../app/reminiscence/web/style.css", import.meta.url), "utf8");
const tick = () => new Promise(done => setImmediate(done));
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return {promise, resolve}; };
const exchange = (id = "saved", text = "合成測試文字") => ({id, user_text:text, assistant_text:"已完成的合成回覆", status:"completed", sources:[]});
const detail = id => ({photo:{id, title:`合成照片 ${id}`, people:"", place:"", period:"", notes:"", visual_description:"", rotation:0, updated_at:"version-one", image_url:`/photos/${id}.jpg`, thumb_url:`/thumbs/${id}.jpg`}, exchanges:[exchange("turn1"), exchange("turn2")], stories:[]});
const paged = (rows, {more = false, cursor = rows[0]?.id || null, head = rows.at(-1)?.id || null, until = head} = {}) =>
  ({exchanges:rows, history:{has_more:more, next_cursor:more ? cursor : null, latest_cursor:head, until}});

async function openPaged(c, photo, rows, options = {}) {
  const route = photo ? "/api/photos/p" : "/api/conversation";
  c.queue(route, {...(photo ? detail("p") : {}), ...paged(rows, options)});
  await c.run(photo ? "selectPhoto('p')" : "selectGeneral()");
  return route;
}

for (const photo of [false, true]) {
  test(`${photo ? "photo" : "general"} older history prepends once and preserves draft, scroll and selection`, async () => {
    const c = await client();
    const route = await openPaged(c, photo, [exchange("new1"), exchange("new2")], {more:true});
    c.input("未送出的合成草稿");
    if (photo) c.run("state.selected.add('new2')");
    const log = c.el("conversation");
    Object.defineProperty(log, "scrollHeight", {get:() => (log.innerHTML.match(/class="message user"/g) || []).length * 100});
    log.scrollTop = 35;
    c.run("document.activeElement = $('load-chat-history')");
    c.queue(`${route}?before=new1`, {...(photo ? detail("p") : {}), ...paged([exchange("old1"), exchange("old2"), exchange("new1")])});
    await c.click("load-chat-history");
    assert.deepEqual(Array.from(c.run("state.detail.exchanges"), row => row.id), ["old1", "old2", "new1", "new2"]);
    assert.equal(log.scrollTop, 235, "Height delta anchors the old visible content");
    assert.equal(c.el("message").value, "未送出的合成草稿");
    assert.equal(c.run("state.detail.history.latest_cursor"), "new2", "Older pages cannot advance the server head");
    assert.equal(c.el("load-chat-history").hidden, true);
    assert.equal(log.focusCount, 1, "Exhausted paging transfers button focus without scrolling");
    assert.ok(c.el("chat-history-status").textContent.includes("所有對話"));
    if (photo) {
      assert.equal(c.run("state.selected.has('new2')"), true);
      c.run("state.selected.add('old1')"); await c.click("save-story");
      assert.equal(c.el("story-preview").textContent.split("\n\n").length, 2);
    }
    assert.equal(c.calls.filter(call => call.options.method === "POST").length, 0);
  });

  test(`${photo ? "photo" : "general"} older-page failure preserves cursor and retries only a read`, async () => {
    const c = await client(), route = await openPaged(c, photo, [exchange("new")], {more:true});
    c.input("保留草稿"); c.queue(`${route}?before=new`, {__error:true,error:"synthetic read failure"}, paged([exchange("old")]));
    await c.click("load-chat-history");
    assert.equal(c.run("state.detail.history.next_cursor"), "new");
    assert.equal(c.run("state.detail.exchanges.length"), 1);
    assert.equal(c.el("message").value, "保留草稿");
    assert.ok(c.el("chat-history-status").textContent.includes("再試一次"));
    assert.equal(c.el("load-chat-history").disabled, false);
    await c.click("load-chat-history");
    assert.equal(c.calls.filter(call => call.path === `${route}?before=new`).length, 2);
    assert.equal(c.calls.filter(call => call.options.method === "POST").length, 0);
  });

  test(`${photo ? "photo" : "general"} duplicate older-page clicks are guarded without disabling draft editing`, async () => {
    const c = await client(), route = await openPaged(c, photo, [exchange("new")], {more:true}), read = deferred();
    c.queue(`${route}?before=new`, read.promise);
    const loading = c.click("load-chat-history"); await c.click("load-chat-history");
    assert.equal(c.calls.filter(call => call.path === `${route}?before=new`).length, 1);
    assert.equal(c.el("message").disabled, false);
    assert.equal(c.el("conversation")["aria-busy"], "true");
    c.input("載入中編輯的草稿"); read.resolve(paged([exchange("old")])); await loading;
    assert.equal(c.el("message").value, "載入中編輯的草稿");
    assert.equal(c.el("conversation")["aria-busy"], "false");
  });

  test(`${photo ? "photo" : "general"} incremental multi-page refresh retains older history and deduplicates the POST acknowledgment`, async () => {
    const c = await client(), route = await openPaged(c, photo, [exchange("head")], {more:true});
    c.queue(`${route}?before=head`, paged([exchange("old")], {more:true,cursor:"old",head:"head"}));
    await c.click("load-chat-history");
    c.queue(photo ? "/api/photos/p/chat" : "/api/chat", {exchange:exchange("ack")});
    c.queue(`${route}?after=head`, {...(photo ? detail("p") : {}), ...paged([exchange("middle")], {more:true,cursor:"middle",head:"middle",until:"ack"})});
    c.queue(`${route}?after=middle&until=ack`, {...(photo ? detail("p") : {}), ...paged([exchange("ack")], {head:"ack",until:"ack"})});
    c.input("合成新訊息"); await c.submit("chat-form");
    assert.deepEqual(Array.from(c.run("state.detail.exchanges"), row => row.id), ["old", "head", "middle", "ack"]);
    assert.equal(c.run("state.detail.history.next_cursor"), "old");
    assert.equal(c.run("state.detail.history.latest_cursor"), "ack");
    assert.equal(c.el("message").value, "");
    assert.equal(c.run("state.busy"), false);
  });

  test(`${photo ? "photo" : "general"} partial incremental read failure retains acknowledged chat and retries from the confirmed head`, async () => {
    const c = await client(), route = await openPaged(c, photo, [exchange("head")], {more:true});
    const first = {...(photo ? detail("p") : {}), ...paged([exchange("middle")], {more:true,cursor:"middle",head:"middle",until:"ack"})};
    c.queue(photo ? "/api/photos/p/chat" : "/api/chat", {exchange:exchange("ack")});
    c.queue(`${route}?after=head`, first, first);
    c.queue(`${route}?after=middle&until=ack`, {__error:true,error:"read interrupted"}, {...(photo ? detail("p") : {}), ...paged([exchange("ack")])});
    c.input("已確認送出的合成文字"); await c.submit("chat-form");
    assert.equal(c.run("state.detail.history.latest_cursor"), "head");
    assert.ok(c.el("conversation").innerHTML.includes("已完成的合成回覆"));
    c.input("下一段草稿"); await c.click("refresh-conversation");
    assert.deepEqual(Array.from(c.run("state.detail.exchanges"), row => row.id), ["head", "middle", "ack"]);
    assert.equal(c.el("message").value, "下一段草稿");
    assert.equal(c.posts(photo ? "/api/photos/p/chat" : "/api/chat").length, 1);
  });
}

for (const fail of [false, true]) {
  test(`late older-page ${fail ? "failure" : "success"} cannot change a different conversation`, async () => {
    const c = await client(), read = deferred();
    await openPaged(c, true, [exchange("head")], {more:true});
    c.queue("/api/photos/p?before=head", read.promise); const loading = c.click("load-chat-history");
    await openPaged(c, false, [exchange("general-head")], {more:true}); c.input("新的陪聊草稿");
    read.resolve(fail ? {__error:true,error:"old failure"} : paged([exchange("old-photo")])); await loading;
    assert.equal(c.run("state.mode"), "general");
    assert.deepEqual(Array.from(c.run("state.detail.exchanges"), row => row.id), ["general-head"]);
    assert.equal(c.el("message").value, "新的陪聊草稿");
    assert.equal(c.el("chat-history-status").textContent, "");
    assert.equal(c.el("load-chat-history").disabled, false);
  });
}

test("new refresh retires a pending older read without losing its loaded turns or locking the composer", async () => {
  const c = await client(), read = deferred();
  await openPaged(c, false, [exchange("head")], {more:true});
  c.queue("/api/conversation?before=head", read.promise); const loading = c.click("load-chat-history");
  c.queue("/api/conversation?after=head", paged([exchange("new")]));
  await c.click("refresh-conversation");
  assert.equal(c.run("chatHistory.loading"), false);
  read.resolve(paged([exchange("stale-old")])); await loading;
  assert.deepEqual(Array.from(c.run("state.detail.exchanges"), row => row.id), ["head", "new"]);
  assert.equal(c.el("message").disabled, false);
});

test("empty incremental photo refresh keeps loaded selections and refreshes saved flags after story deletion", async () => {
  const c = await client();
  await openPaged(c, true, [exchange("old"), exchange("head")], {more:true});
  c.run("state.detail.stories = [{id:'story', turn_ids:['old']}]; updateSavedFlags(state.detail); state.selected.add('head')");
  c.input("草稿保持原狀");
  c.queue("/api/photos/p?after=head", {...detail("p"), ...paged([], {head:"head"})});
  await c.run("refreshStories('p')");
  assert.equal(c.run("state.detail.exchanges[0].saved"), false);
  assert.equal(c.run("state.selected.has('head')"), true);
  assert.equal(c.run("state.detail.exchanges.length"), 2);
  assert.equal(c.el("message").value, "草稿保持原狀");
  assert.equal(c.run("state.detail.history.has_more"), true);
});

test("story save can quote an earlier page and a newer page without discarding other selections", async () => {
  const c = await client();
  await openPaged(c, true, [exchange("head")], {more:true});
  c.queue("/api/photos/p?before=head", paged([exchange("old")])); await c.click("load-chat-history");
  c.run("state.selected.add('old'); state.selected.add('head')");
  await c.click("save-story");
  c.queue("/api/photos/p/stories", {story:{id:"story",title:"合成故事",content:"合成原話",turn_ids:["old","head"]}});
  c.queue("/api/photos/p?after=head", {...detail("p"),stories:[{id:"story",title:"合成故事",content:"合成原話",turn_ids:["old","head"]}], ...paged([], {head:"head"})});
  await c.submit("story-form");
  assert.deepEqual(JSON.parse(c.posts("/api/photos/p/stories")[0].options.body).turn_ids, ["old", "head"]);
  assert.equal(c.run("state.detail.exchanges.every(row => row.saved)"), true);
  assert.equal(c.run("state.detail.exchanges.length"), 2);
  assert.equal(c.run("state.selected.size"), 0);
});

test("older-page malformed responses preserve history and permit a read-only retry", async () => {
  const c = await client(); await openPaged(c, false, [exchange("head")], {more:true});
  c.queue("/api/conversation?before=head", paged([exchange("old")], {more:true,cursor:"head"}));
  await c.click("load-chat-history");
  assert.equal(c.run("state.detail.exchanges.length"), 1);
  assert.equal(c.run("state.detail.history.next_cursor"), "head");
  assert.ok(c.el("chat-history-status").textContent.includes("再試一次"));
});

test("incremental cursor that does not advance fails once rather than looping", async () => {
  const c = await client(); await openPaged(c, false, [exchange("head")], {more:true});
  c.queue("/api/conversation?after=head", paged([exchange("new")], {more:true,cursor:"head"}));
  await c.click("refresh-conversation");
  assert.equal(c.calls.filter(call => call.path === "/api/conversation?after=head").length, 1);
  assert.equal(c.run("state.busy"), false);
  assert.equal(c.run("state.detail.history.latest_cursor"), "head");
});

test("history paging is unavailable while a POST is unconfirmed and keeps the retry operation ID", async () => {
  const c = await client(), post = deferred(); await openPaged(c, false, [exchange("head")], {more:true});
  c.queue("/api/chat", post.promise, {exchange:exchange("ack")});
  c.input("合成待確認訊息"); const sending = c.submit("chat-form");
  const before = c.calls.length; await c.click("load-chat-history");
  assert.equal(c.calls.length, before);
  post.resolve({__error:true,error:"unknown commit"}); await sending;
  c.queue("/api/conversation?before=head", paged([exchange("old")])); await c.click("load-chat-history");
  c.queue("/api/conversation?after=head", paged([exchange("ack")])); await c.submit("chat-form");
  const [a,b] = c.posts("/api/chat").map(call => JSON.parse(call.options.body));
  assert.equal(a.request_id, b.request_id);
  assert.equal(c.run("state.detail.exchanges[0].id"), "old");
});

test("incremental refresh rejects a changed upper boundary without replacing the confirmed history", async () => {
  const c = await client(); await openPaged(c, false, [exchange("head")], {more:true});
  c.queue("/api/conversation?after=head", paged([exchange("middle")], {more:true,cursor:"middle",until:"end"}));
  c.queue("/api/conversation?after=middle&until=end", paged([exchange("wrong")], {until:"different"}));
  await c.click("refresh-conversation");
  assert.deepEqual(Array.from(c.run("state.detail.exchanges"), row => row.id), ["head"]);
  assert.equal(c.run("state.busy"), false);
  assert.equal(c.el("refresh-conversation").hidden, false);
});

test("cyclic incremental cursors cannot keep refresh running", async () => {
  const c = await client(); await openPaged(c, false, [exchange("head")], {more:true});
  c.queue("/api/conversation?after=head", paged([exchange("a")], {more:true,cursor:"a",until:"end"}));
  c.queue("/api/conversation?after=a&until=end", paged([exchange("b")], {more:true,cursor:"b",until:"end"}));
  c.queue("/api/conversation?after=b&until=end", paged([exchange("a")], {more:true,cursor:"a",until:"end"}));
  await c.click("refresh-conversation");
  assert.equal(c.run("state.busy"), false);
  assert.equal(c.calls.filter(call => call.path.includes("?after=")).length, 3);
  assert.equal(c.run("state.detail.exchanges.length"), 1);
});

test("a retired history read cannot clear the loading flag of a newer page request", async () => {
  const c = await client(), old = deferred(), current = deferred();
  await openPaged(c, false, [exchange("head")], {more:true});
  c.queue("/api/conversation?before=head", old.promise, current.promise);
  const first = c.click("load-chat-history");
  c.queue("/api/conversation?after=head", paged([], {head:"head"})); await c.click("refresh-conversation");
  const second = c.click("load-chat-history");
  old.resolve(paged([exchange("stale")])); await first;
  assert.equal(c.run("chatHistory.loading"), true);
  const before = c.calls.length; await c.click("load-chat-history"); assert.equal(c.calls.length, before);
  current.resolve(paged([exchange("old")])); await second;
  assert.equal(c.run("chatHistory.loading"), false);
  assert.equal(c.run("state.detail.exchanges[0].id"), "old");
});

test("a story refresh after navigation does not read general chat as photo history", async () => {
  const c = await client(); await openPaged(c, false, [exchange("general-head")]);
  const before = c.calls.length; await c.run("refreshStories('p')");
  assert.equal(c.calls.length, before);
  assert.equal(c.run("state.detail.exchanges[0].id"), "general-head");
});

test("chat history controls are native, labelled and outside the live message log", () => {
  assert.match(html, /<button id="load-chat-history"[^>]+type="button"[^>]+aria-controls="conversation"/);
  assert.ok(html.indexOf('id="chat-history"') < html.indexOf('id="conversation"'));
  assert.match(styles, /body\.album-mode \.chat-history\s*\{\s*grid-area:history/);
});

const scheduledReminder = (overrides = {}) => ({id:71,title:"合成提醒",remind_at:"2090-01-01T09:00:00+08:00",status:"active",revision:0,
  recurrence:"none",recurrence_active:false,series_id:null,resolved_at:null,state_label:"等待提醒",can_complete:true,can_cancel:true,can_edit:true,can_snooze:false,can_stop_series:false,...overrides});
async function reminderEditor(c, recurrence = "none") {
  await c.click("reminder-add");
  c.el("reminder-title-input").value = "合成提醒";
  c.el("reminder-date-input").value = "2090-01-01";
  c.el("reminder-time-input").value = "09:00";
  c.el("reminder-repeat-input").value = recurrence;
}
function reminderAction(c, row, operation) {
  c.run(`reminderPage.rows = ${JSON.stringify([row])}`);
  return c.el("reminder-management-list").listeners.get("click")({target:{closest:() => ({dataset:{reminderId:String(row.id),reminderOperation:operation}})}});
}

for (const recurrence of ["none","daily","weekly"]) {
  test(`direct ${recurrence} reminder previews first and sends explicit Taipei time once`, async () => {
    const c = await client(); c.input("保留聊天草稿"); await reminderEditor(c, recurrence);
    await c.submit("reminder-editor-form");
    assert.equal(c.posts("/api/reminders").length, 0);
    assert.equal(c.el("reminder-confirm-dialog").open, true);
    c.queue("/api/reminders", {reminder:scheduledReminder({recurrence,recurrence_active:recurrence !== "none"})});
    await c.submit("reminder-confirm-form");
    const body = JSON.parse(c.posts("/api/reminders")[0].options.body);
    assert.equal(body.remind_at, "2090-01-01T09:00:00+08:00");
    assert.equal(body.recurrence, recurrence);
    assert.equal(body.confirm, true);
    assert.ok(body.request_id);
    assert.equal(c.el("message").value, "保留聊天草稿");
    assert.equal(c.el("reminder-editor-dialog").open, false);
    assert.equal(c.run("reminderOperation.pending"), null);
  });
}

for (const changes of [{title:""},{title:"x".repeat(201)},{date:"2090-02-30"},{time:"25:30"},{date:"2000-01-01"},{recurrence:"monthly"}]) {
  test(`invalid reminder draft is preserved without a write: ${Object.keys(changes)[0]} ${String(Object.values(changes)[0]).slice(0,20)}`, async () => {
    const c = await client(); await reminderEditor(c);
    for (const [field,value] of Object.entries(changes)) c.el({title:"reminder-title-input",date:"reminder-date-input",time:"reminder-time-input",recurrence:"reminder-repeat-input"}[field]).value = value;
    await c.submit("reminder-editor-form");
    assert.equal(c.el("reminder-editor-error").hidden, false);
    assert.equal(c.el("reminder-editor-dialog").open, true);
    assert.equal(c.posts("/api/reminders").length, 0);
  });
}

for (const failure of ["network","malformed"]) {
  test(`unknown reminder ${failure} result freezes the original operation across close and resume`, async () => {
    const c = await client(); await reminderEditor(c,"daily"); await c.submit("reminder-editor-form");
    c.queue("/api/reminders", failure === "network" ? () => {throw new TypeError("synthetic dropped reply");} : {}, {reminder:scheduledReminder()});
    await c.submit("reminder-confirm-form");
    assert.ok(c.run("reminderOperation.pending"));
    assert.equal(c.el("reminder-add").disabled, true);
    assert.equal(c.el("reminder-confirm-submit").textContent, "重試同一操作");
    c.el("reminder-confirm-dialog").close(); c.el("reminder-confirm-dialog").listeners.get("close")();
    c.el("reminder-title-input").value = "不應偷偷送出的不同內容";
    await c.click("reminder-add"); await c.click("reminder-resume");
    await c.submit("reminder-confirm-form");
    const [a,b] = c.posts("/api/reminders").map(call => JSON.parse(call.options.body));
    assert.deepEqual(a,b);
    assert.equal(c.run("reminderOperation.pending"), null);
    assert.equal(c.el("reminder-add").disabled, false);
  });
}

test("definite reminder validation errors allow correcting the editor rather than locking it", async () => {
  const c = await client(); await reminderEditor(c); await c.submit("reminder-editor-form");
  c.queue("/api/reminders", {__error:true,__status:400,error:"synthetic invalid time"}, {reminder:scheduledReminder()});
  await c.submit("reminder-confirm-form");
  assert.equal(c.run("reminderOperation.pending"), null);
  c.el("reminder-confirm-dialog").close();
  c.el("reminder-time-input").value = "10:00"; await c.submit("reminder-editor-form"); await c.submit("reminder-confirm-form");
  const [a,b] = c.posts("/api/reminders").map(call => JSON.parse(call.options.body));
  assert.notEqual(a.request_id,b.request_id); assert.ok(b.remind_at.includes("10:00"));
});

test("delivery-busy replies keep the original creation request ID during uncertain retries", async () => {
  const c = await client(); await reminderEditor(c); await c.submit("reminder-editor-form");
  c.queue("/api/reminders", {__error:true,__status:503,error:"unknown result"},
    {__error:true,__status:409,code:"delivery_busy",error:"notification worker busy"}, {reminder:scheduledReminder()});
  await c.submit("reminder-confirm-form"); await c.submit("reminder-confirm-form");
  assert.ok(c.run("reminderOperation.pending"));
  await c.submit("reminder-confirm-form");
  const bodies = c.posts("/api/reminders").map(call => JSON.parse(call.options.body));
  assert.equal(new Set(bodies.map(body => body.request_id)).size,1);
});

test("a reminder version conflict preserves the correction draft and permits rereading", async () => {
  const c = await client(), row = scheduledReminder({revision:2}); reminderAction(c,row,"edit");
  c.el("reminder-title-input").value = "尚未儲存的合成修正"; await c.submit("reminder-editor-form");
  c.queue("/api/reminders/71/edit", {__error:true,__status:409,code:"reminder_conflict",error:"請重新讀取提醒版本"});
  await c.submit("reminder-confirm-form");
  assert.equal(c.run("reminderOperation.pending"),null);
  assert.equal(c.el("reminder-title-input").value,"尚未儲存的合成修正");
  assert.equal(c.el("reminder-editor-dialog").open,true);
  assert.equal(c.el("reminder-editor-next").disabled,true);
  c.el("reminder-confirm-dialog").close();
  c.queue("/api/reminders/71", {reminder:{...row,title:"另一個已儲存內容",revision:3}});
  await c.click("reminder-editor-refresh");
  assert.equal(c.el("reminder-title-input").value,"尚未儲存的合成修正");
  assert.ok(c.el("reminder-editor-latest").textContent.includes("另一個已儲存內容"));
  assert.equal(c.el("reminder-editor-next").disabled,false);
  await c.submit("reminder-editor-form");
  c.queue("/api/reminders/71/edit", {reminder:scheduledReminder({revision:4})});
  await c.submit("reminder-confirm-form");
  const body = JSON.parse(c.posts("/api/reminders/71/edit")[1].options.body);
  assert.equal(body.expected_revision,3); assert.equal(body.title,"尚未儲存的合成修正");
});

test("failed latest-reminder reads preserve the draft and do not enable a stale edit", async () => {
  const c = await client(), row = scheduledReminder(); reminderAction(c,row,"edit");
  c.run("reminderOperation.editorStale = true"); c.el("reminder-title-input").value="保留修正草稿";
  c.queue("/api/reminders/71",{__error:true,error:"synthetic read failure"}); await c.click("reminder-editor-refresh");
  assert.equal(c.el("reminder-title-input").value,"保留修正草稿");
  assert.equal(c.el("reminder-editor-next").disabled,true);
  await c.submit("reminder-editor-form"); assert.equal(c.posts("/api/reminders/71/edit").length,0);
});

test("a late latest-reminder read cannot apply a version to a newly opened editor", async () => {
  const c = await client(), read=deferred(); reminderAction(c,scheduledReminder(),"edit");
  c.queue("/api/reminders/71",read.promise); const loading=c.click("reminder-editor-refresh");
  await reminderEditor(c); c.el("reminder-title-input").value="新的提醒草稿";
  read.resolve({reminder:scheduledReminder({revision:9})}); await loading;
  assert.equal(c.run("reminderOperation.editing"),null);
  assert.equal(c.el("reminder-title-input").value,"新的提醒草稿");
  assert.equal(c.el("reminder-editor-latest").hidden,true);
});

test("duplicate reminder confirmations and additions are guarded during a write", async () => {
  const c = await client(), post = deferred(); await reminderEditor(c); await c.submit("reminder-editor-form");
  c.queue("/api/reminders", post.promise);
  const saving = c.submit("reminder-confirm-form"); await c.submit("reminder-confirm-form"); await c.click("reminder-add");
  assert.equal(c.posts("/api/reminders").length,1);
  assert.equal(c.run("reminderPage.busy"),true);
  post.resolve({reminder:scheduledReminder()}); await saving;
  assert.equal(c.run("reminderPage.busy"),false);
});

test("editing a recurring reminder carries its displayed revision and explains future scope", async () => {
  const c = await client(), row = scheduledReminder({revision:7,recurrence:"daily",recurrence_active:true,series_id:3});
  reminderAction(c,row,"edit");
  assert.equal(c.el("reminder-repeat-input").value,"daily");
  c.el("reminder-title-input").value = "合成修改";
  c.el("reminder-repeat-input").value = "weekly"; await c.submit("reminder-editor-form");
  assert.ok(c.el("reminder-confirm-text").textContent.includes("本次及之後"));
  c.queue("/api/reminders/71/edit", {reminder:{...row,title:"合成修改",recurrence:"weekly",revision:8}});
  await c.submit("reminder-confirm-form");
  const body = JSON.parse(c.posts("/api/reminders/71/edit")[0].options.body);
  assert.equal(body.expected_revision,7); assert.equal(body.recurrence,"weekly");
});

for (const minutes of [10,30,60]) {
  test(`snooze ${minutes} minutes is confirmed with a delay, not a browser-computed clock`, async () => {
    const c = await client(), row = scheduledReminder({remind_at:"2000-01-01T09:00:00+08:00",status:"completed",can_edit:false,can_snooze:true});
    reminderAction(c,row,"snooze"); c.el("reminder-snooze").value = String(minutes);
    c.queue("/api/reminders/71/snooze", {reminder:scheduledReminder({id:72}),affected_ids:[71]});
    await c.submit("reminder-confirm-form");
    const body = JSON.parse(c.posts("/api/reminders/71/snooze")[0].options.body);
    assert.equal(body.minutes,minutes); assert.equal(body.expected_revision,0); assert.equal(body.remind_at,undefined);
    assert.deepEqual(Array.from(c.run("reminderPage.rows"), row => row.id), [72]);
  });
}

test("an unconfirmed snooze cannot change its delay while retrying the same request", async () => {
  const c = await client(), row = scheduledReminder({can_snooze:true}); reminderAction(c,row,"snooze");
  c.el("reminder-snooze").value = "30";
  c.queue("/api/reminders/71/snooze", {__error:true,__status:503,error:"unknown"}, {reminder:scheduledReminder({id:72})});
  await c.submit("reminder-confirm-form");
  c.el("reminder-snooze").value = "60"; await c.submit("reminder-confirm-form");
  const bodies = c.posts("/api/reminders/71/snooze").map(call => JSON.parse(call.options.body));
  assert.deepEqual(bodies[0],bodies[1]); assert.equal(bodies[1].minutes,30);
});

test("cancel-one and stop-series have distinct confirmations and endpoints", async () => {
  const c = await client(), row = scheduledReminder({recurrence:"daily",recurrence_active:true,can_stop_series:true});
  reminderAction(c,row,"cancel"); assert.ok(c.el("reminder-confirm-text").textContent.includes("只取消這次"));
  reminderAction(c,row,"stop_series"); assert.ok(c.el("reminder-confirm-text").textContent.includes("之後所有"));
  c.queue("/api/reminders/71/stop_series", {reminder:{...row,status:"cancelled",resolved_at:"2090-01-01T00:00:00+08:00",recurrence_active:false},affected_ids:[71]});
  await c.submit("reminder-confirm-form");
  assert.equal(c.posts("/api/reminders/71/stop_series").length,1);
  assert.equal(c.run("reminderPage.rows.length"),0);
});

test("a committed reminder survives a failed refresh and the recovery button only reads", async () => {
  const c = await client(); await reminderEditor(c); await c.submit("reminder-editor-form");
  c.queue("/api/reminders", {reminder:scheduledReminder()}); c.queue("/api/today", {__error:true,error:"synthetic read failure"});
  await c.submit("reminder-confirm-form");
  assert.ok(c.el("reminder-save-message").textContent.includes("已儲存"));
  assert.equal(c.run("reminderPage.rows[0].id"),71);
  c.queue("/api/reminders?scope=pending&offset=0", {rows:[scheduledReminder()],total:1});
  await c.click("reminder-refresh-result");
  assert.equal(c.posts("/api/reminders").length,1);
});

test("a late reminder commit never reopens a closed editor or changes a new chat draft", async () => {
  const c = await client(), post = deferred(); await reminderEditor(c); await c.submit("reminder-editor-form");
  c.queue("/api/reminders",post.promise); const saving = c.submit("reminder-confirm-form");
  c.el("reminder-confirm-dialog").close(); c.el("reminder-confirm-dialog").listeners.get("close")();
  c.el("reminder-editor-dialog").close(); c.el("reminder-editor-dialog").listeners.get("close")();
  await c.run("selectPhoto('p')"); c.input("照片中的新草稿");
  post.resolve({reminder:scheduledReminder()}); await saving;
  assert.equal(c.el("reminder-editor-dialog").open,false);
  assert.equal(c.run("state.photoId"),"p"); assert.equal(c.el("message").value,"照片中的新草稿");
  assert.ok(c.el("reminder-save-message").textContent.includes("已儲存"));
});

test("a reminder list read started before a commit cannot remove the acknowledged cache", async () => {
  const c = await client(), read = deferred();
  c.queue("/api/reminders?scope=pending&offset=0",read.promise); const loading = c.run("loadReminders()");
  await reminderEditor(c); await c.submit("reminder-editor-form"); c.queue("/api/reminders",{reminder:scheduledReminder()});
  await c.submit("reminder-confirm-form"); read.resolve({rows:[],total:0}); await loading;
  assert.equal(c.run("reminderPage.rows[0].id"),71);
  assert.equal(c.run("reminderPage.loading"),false);
});

test("an old reminder refresh failure cannot replace newer unknown-operation feedback", async () => {
  const c = await client(), oldRead = deferred(); await reminderEditor(c); await c.submit("reminder-editor-form");
  c.queue("/api/reminders",{reminder:scheduledReminder()}, {__error:true,__status:503,error:"new operation unknown"});
  c.queue("/api/today",oldRead.promise); const first = c.submit("reminder-confirm-form"); await tick();
  await reminderEditor(c); await c.submit("reminder-editor-form"); await c.submit("reminder-confirm-form");
  oldRead.resolve({__error:true,error:"old read failure"}); await first;
  assert.ok(c.el("reminder-save-message").textContent.includes("尚未確認"));
  assert.ok(c.run("reminderOperation.pending"));
});

test("reminder editor and snooze use labelled native controls", () => {
  for (const id of ["reminder-title-input","reminder-date-input","reminder-time-input","reminder-repeat-input"]) assert.match(html,new RegExp(`for="${id}"`));
  assert.match(html, /id="reminder-date-input" type="date"/);
  assert.match(html, /id="reminder-time-input" type="time"/);
  assert.match(html, /<select id="reminder-snooze"/);
});

async function openPreferences(c) { await c.click("open-setup"); await tick(); }
const prefRecord = (values={}) => ({version:1,onboardingDone:true,textSize:"normal",playbackRate:1,autoRead:false,cloudConsentVersion:"2026-10-17-v1",...values});

test("first use explains cloud data with no preselected choice or automatic device action", async () => {
  const c=await client({initialRaw:null,stayHome:true});
  assert.equal(c.run("state.mode"),"home"); assert.equal(c.el("setup-dialog").open,true);
  assert.equal(c.el("setup-cloud").checked,false); assert.equal(c.microphoneOpens(),0);
  assert.equal(c.el("setup-audio").playCount || 0,0);
  assert.equal(c.calls.filter(call=>call.options.method === "POST").length,0);
  assert.equal(c.preferenceWrites.length,0);
  assert.ok(c.el("setup-checks").innerHTML.includes("尚未設定"));
  assert.ok(c.el("setup-checks").innerHTML.includes("系統通知") || c.el("setup-checks").innerHTML.includes("不發送系統通知"));
  assert.ok(c.el("setup-readiness-status").textContent.includes("不是"));
});

test("stored reading preferences restore without opening setup or autoplaying", async () => {
  const c=await client({initialRaw:JSON.stringify(prefRecord({textSize:"large",playbackRate:0.8,autoRead:true}))});
  assert.equal(c.el("body").classList.contains("text-large"),true);
  assert.equal(c.el("reply-audio").playbackRate,0.8); assert.equal(c.el("auto-read").checked,true);
  assert.equal(c.el("setup-dialog").open,undefined);
  assert.equal(c.el("reply-audio").playCount || 0,0);
  assert.equal(c.preferenceWrites.length,0);
});

for (const raw of ["broken",JSON.stringify([]),JSON.stringify({version:2}),"x".repeat(2049),JSON.stringify({version:1,cloudConsentVersion:"obsolete",textSize:"<img>",playbackRate:"1.2"})]) {
  test(`invalid or obsolete browser preferences cannot grant current cloud consent: ${raw.slice(0,35)}`,async()=>{
    const c=await client({initialRaw:raw});
    assert.equal(c.run("preferences.cloudConsentVersion"),null);
    assert.equal(c.run("preferences.textSize"),"normal"); assert.equal(c.el("reply-audio").playbackRate,1);
    assert.equal(c.microphoneOpens(),0);
  });
}

test("saving display preferences keeps drafts and persists only the explicit preference fields",async()=>{
  const c=await client(); c.input("不該保存到偏好的健康草稿"); await openPreferences(c);
  c.el("setup-text-size").value="xlarge"; c.el("setup-rate").value="1.2"; c.el("setup-auto-read").checked=true; c.el("setup-cloud").checked=false;
  await c.submit("setup-form");
  const value=JSON.parse(c.savedPreferences.get("vocare.preferences.v1"));
  assert.deepEqual(Object.keys(value).sort(),["version","onboardingDone","textSize","playbackRate","autoRead","cloudConsentVersion"].sort());
  assert.equal(value.cloudConsentVersion,null); assert.equal(value.textSize,"xlarge");
  assert.equal(c.el("body").classList.contains("text-xlarge"),true);
  assert.equal(c.el("reply-audio").playbackRate,1.2);
  assert.equal(c.el("message").value,"不該保存到偏好的健康草稿");
  assert.equal(JSON.stringify(value).includes("健康草稿"),false);
  assert.equal(c.calls.filter(call=>call.options.method === "POST").length,0);
});

test("blocked preference storage applies this session but never claims persistence",async()=>{
  const c=await client({initialRaw:null,readStorageError:true,writeStorageError:true}); await openPreferences(c);
  c.el("setup-text-size").value="large"; c.el("setup-cloud").checked=true;
  await c.submit("setup-form");
  assert.equal(c.run("preferences.textSize"),"large"); assert.equal(c.run("preferences.cloudConsentVersion"),"2026-10-17-v1");
  assert.equal(c.preferenceWrites.length,0);
  assert.ok(c.el("status").textContent.includes("不允許保存"));
});

test("display reset never changes cloud permission and remains unsaved until confirmation",async()=>{
  const c=await client({initialRaw:JSON.stringify(prefRecord({textSize:"xlarge",playbackRate:1.2}))});
  await openPreferences(c); c.el("setup-cloud").checked=false; await c.click("setup-reset-display");
  assert.equal(c.el("setup-cloud").checked,false); assert.equal(c.run("preferences.textSize"),"xlarge");
  assert.equal(c.preferenceWrites.length,0);
  await c.submit("setup-form"); assert.equal(c.run("preferences.textSize"),"normal"); assert.equal(c.run("preferences.cloudConsentVersion"),null);
});

test("closing first-use setup does not silently remember consent or completion",async()=>{
  const c=await client({initialRaw:null});
  c.el("setup-cloud").checked=true; await c.click("setup-close"); c.el("setup-dialog").listeners.get("close")();
  assert.equal(c.run("preferences.onboardingDone"),false); assert.equal(c.run("preferences.cloudConsentVersion"),null);
  assert.equal(c.preferenceWrites.length,0);
});

test("cloud choice is required by the server, retaining the draft and retry ID without an automatic resend",async()=>{
  const c=await client({initialRaw:JSON.stringify(prefRecord({cloudConsentVersion:null}))});
  c.queue("/api/chat",{__error:true,__status:428,code:"cloud_consent_required",error:"本次尚未傳到雲端"},{exchange:exchange("after-choice")});
  c.input("合成待確認聊天"); await c.submit("chat-form");
  assert.equal(c.el("message").value,"合成待確認聊天"); assert.equal(c.el("setup-dialog").open,true);
  assert.equal(c.posts("/api/chat")[0].options.headers["X-VoCare-Cloud-Consent"],undefined);
  c.el("setup-cloud").checked=true; await c.submit("setup-form");
  assert.equal(c.posts("/api/chat").length,1,"Saving permission never sends the preserved draft");
  await c.submit("chat-form");
  const [a,b]=c.posts("/api/chat"); assert.equal(JSON.parse(a.options.body).request_id,JSON.parse(b.options.body).request_id);
  assert.equal(b.options.headers["X-VoCare-Cloud-Consent"],"2026-10-17-v1");
});

test("a stale server without the consent protocol cannot receive a chat from the new UI",async()=>{
  const c=await client({bootstrap:{token:"synthetic",photos:[],voice_enabled:true}});
  c.input("不能送出的合成文字"); await c.submit("chat-form");
  assert.equal(c.posts("/api/chat").length,0);
  assert.equal(c.el("message").value,"不能送出的合成文字"); assert.equal(c.el("setup-dialog").open,true);
  assert.ok(c.el("setup-error").textContent.includes("版本不一致"));
});

test("cloud consent headers are scoped to chat and are revoked for subsequent requests",async()=>{
  const c=await client();
  c.queue("/api/chat",{exchange:exchange()}); c.input("先前已允許的合成文字"); await c.submit("chat-form");
  assert.equal(c.posts("/api/chat")[0].options.headers["X-VoCare-Cloud-Consent"],"2026-10-17-v1");
  assert.equal(c.calls.find(call=>call.path === "/api/conversation").options.headers["X-VoCare-Cloud-Consent"],undefined);
  await openPreferences(c); c.el("setup-cloud").checked=false; await c.submit("setup-form");
  c.queue("/api/chat",{__error:true,__status:428,code:"cloud_consent_required",error:"尚未傳到雲端"});
  c.input("新的合成文字"); await c.submit("chat-form");
  assert.equal(c.posts("/api/chat")[1].options.headers["X-VoCare-Cloud-Consent"],undefined);
});

test("a different tab's revocation wins over a queued old storage event while retaining other settings drafts",async()=>{
  const c=await client(); await openPreferences(c); c.el("setup-text-size").value="xlarge";
  c.savedPreferences.set("vocare.preferences.v1",JSON.stringify(prefRecord({cloudConsentVersion:null,textSize:"large"})));
  c.browserEvents.get("storage")({key:"vocare.preferences.v1",newValue:JSON.stringify(prefRecord())});
  assert.equal(c.run("preferences.cloudConsentVersion"),null); assert.equal(c.el("setup-cloud").checked,false);
  assert.equal(c.el("setup-text-size").value,"xlarge"); assert.equal(c.el("body").classList.contains("text-large"),true);
  assert.ok(c.el("setup-error").textContent.includes("另一個分頁"));
});

test("clearing browser preference storage drops permission without deleting any application records",async()=>{
  const c=await client(); c.input("未送出草稿"); c.savedPreferences.clear(); c.browserEvents.get("storage")({key:null});
  assert.equal(c.run("preferences.cloudConsentVersion"),null); assert.equal(c.el("message").value,"未送出草稿");
  assert.equal(c.calls.filter(call=>call.options.method === "POST").length,0);
});

test("chat auto-read changes persist and speech uses the selected local playback rate",async()=>{
  const c=await client(); c.el("auto-read").checked=true; c.el("auto-read").listeners.get("change")();
  assert.equal(JSON.parse(c.savedPreferences.get("vocare.preferences.v1")).autoRead,true);
  await openPreferences(c); c.el("setup-rate").value="0.8"; await c.submit("setup-form");
  c.queue("/api/speech",{audio_url:"/audio/synthetic.wav"}); await c.run("speak('saved',state.epoch)");
  assert.equal(c.el("reply-audio").playbackRate,0.8);
});

for (const malformed of [{version:99},{version:1,cloud_key_state:"<img>"},{version:1,cloud_consent_version:"old"}]) {
  test(`readiness rejects incomplete or unrecognized diagnostics ${JSON.stringify(malformed)}`,async()=>{
    const c=await client(); await openPreferences(c); c.queue("/api/readiness",malformed); await c.click("setup-readiness");
    assert.equal(c.el("setup-checks").innerHTML,""); assert.ok(c.el("setup-readiness-status").textContent.includes("無法確認"));
    assert.equal(c.el("setup-readiness").disabled,false);
  });
}

test("old readiness failures cannot replace a reopened settings check or its unsaved form",async()=>{
  const c=await client(), read=deferred(); await openPreferences(c);
  c.queue("/api/readiness",read.promise); const loading=c.click("setup-readiness");
  c.el("setup-dialog").close(); c.el("setup-dialog").listeners.get("close")(); await openPreferences(c);
  c.el("setup-rate").value="1.2"; read.resolve({__error:true,error:"old failure"}); await loading;
  assert.ok(c.el("setup-readiness-status").textContent.includes("已讀取")); assert.equal(c.el("setup-rate").value,"1.2");
});

test("microphone permission is explicit, closes every track and never records or transcribes",async()=>{
  const c=await client(); await openPreferences(c); assert.equal(c.microphoneOpens(),0);
  await c.click("setup-microphone");
  assert.equal(c.microphoneOpens(),1); assert.equal(c.trackStops(),1);
  assert.equal(c.run("state.recording"),false); assert.equal(c.run("recorder"),null);
  assert.equal(c.posts("/api/transcribe").length,0); assert.ok(c.el("setup-microphone-status").textContent.includes("未錄音"));
});

test("closing and reopening settings during a permission prompt still closes late tracks without stale feedback",async()=>{
  const permission=deferred(); let stops=0;
  const c=await client({microphone:()=>permission.promise}); await openPreferences(c);
  const checking=c.click("setup-microphone"); await c.click("setup-microphone");
  assert.equal(c.microphoneOpens(),1); assert.equal(c.el("record").disabled,true);
  c.el("setup-dialog").close(); c.el("setup-dialog").listeners.get("close")(); await openPreferences(c);
  permission.resolve({getTracks:()=>[{stop(){stops++;}},{stop(){stops++;}}]}); await checking;
  assert.equal(stops,2); assert.equal(c.el("setup-microphone-status").textContent,"");
  assert.equal(c.run("setupState.microphoneBusy"),false); assert.equal(c.posts("/api/transcribe").length,0);
});

test("microphone denial leaves typing, preferences and drafts available",async()=>{
  const c=await client({microphone:async()=>{throw Object.assign(new Error("synthetic denial"),{name:"NotAllowedError"});}});
  c.input("保留的聊天草稿"); await openPreferences(c); await c.click("setup-microphone");
  assert.equal(c.el("message").value,"保留的聊天草稿"); assert.equal(c.run("state.busy"),false);
  assert.ok(c.el("setup-microphone-status").textContent.includes("使用文字"));
});

test("opening settings cannot interrupt an active recording",async()=>{
  const c=await client(); await c.click("record"); await c.click("open-setup");
  assert.equal(c.run("state.recording"),true); assert.notEqual(c.el("setup-dialog").open,true);
  assert.ok(c.el("status").textContent.includes("先結束錄音")); c.run("releaseRecording()");
});

test("speaker testing is explicit local audio and is stopped when settings closes",async()=>{
  const c=await client(); await openPreferences(c); assert.equal(c.el("setup-audio").playCount || 0,0);
  await c.click("setup-speaker"); assert.equal(c.el("setup-audio").src,"/api/setup-tone.wav");
  assert.equal(c.el("setup-audio").playCount,1); assert.ok(c.el("setup-speaker-status").textContent.includes("自行確認"));
  assert.equal(c.posts("/api/speech").length,0);
  c.el("setup-dialog").close(); c.el("setup-dialog").listeners.get("close")();
  assert.equal(c.el("setup-audio").src,undefined); assert.equal(c.el("setup-stop-tone").disabled,true);
});

test("failed speaker playback is not reported as a working device",async()=>{
  const c=await client(); await openPreferences(c); c.el("setup-audio").play=async()=>{throw new Error("synthetic playback denial");};
  await c.click("setup-speaker"); assert.ok(c.el("setup-speaker-status").textContent.includes("未能播放"));
  assert.equal(c.el("setup-stop-tone").disabled,true);
});

test("a queued close event cannot tear down a newly reopened setup dialog",async()=>{
  const c=await client(); await openPreferences(c); c.el("setup-dialog").close(); await openPreferences(c);
  const epoch=c.run("setupState.epoch"); c.el("setup-dialog").listeners.get("close")();
  assert.equal(c.run("setupState.epoch"),epoch); assert.equal(c.el("setup-dialog").open,true);
});

test("text-only mode keeps the preferred auto-read choice without promising current voice support",async()=>{
  const c=await client({bootstrap:{token:"synthetic",photos:[],voice_enabled:false,cloud_consent_version:"2026-10-17-v1"},initialRaw:JSON.stringify(prefRecord({autoRead:true}))});
  await openPreferences(c); assert.equal(c.el("auto-read").checked,false); assert.equal(c.el("auto-read").disabled,true);
  assert.equal(c.el("setup-auto-read").checked,true); assert.equal(c.el("setup-microphone").disabled,true);
  await c.submit("setup-form"); assert.equal(c.run("preferences.autoRead"),true); assert.equal(c.el("auto-read").checked,false);
});

test("first use can be completed with cloud chat declined and no device action",async()=>{
  const c=await client({initialRaw:null,stayHome:true}); await c.submit("setup-form");
  const value=JSON.parse(c.savedPreferences.get("vocare.preferences.v1"));
  assert.equal(value.onboardingDone,true); assert.equal(value.cloudConsentVersion,null);
  assert.equal(c.el("setup-dialog").open,false); assert.equal(c.microphoneOpens(),0);
  assert.equal(c.calls.filter(call=>call.options.method === "POST").length,0);
});

test("pagehide stops the setup tone and immediately releases microphone tracks granted later",async()=>{
  const permission=deferred(); let stops=0;
  const c=await client({microphone:()=>permission.promise}); await openPreferences(c);
  await c.click("setup-speaker"); const checking=c.click("setup-microphone");
  c.browserEvents.get("pagehide")();
  assert.equal(c.el("setup-audio").src,undefined); assert.equal(c.el("setup-stop-tone").disabled,true);
  permission.resolve({getTracks:()=>[{stop(){stops++;}}]}); await checking;
  assert.equal(stops,1); assert.equal(c.posts("/api/transcribe").length,0);
  assert.equal(c.el("setup-microphone-status").textContent.includes("已取得"),false);
});

test("opening setup prevents a pending reply from starting playback during device checks",async()=>{
  const c=await client(), reply=deferred(); c.queue("/api/speech",reply.promise);
  const speaking=c.run("speak('saved',state.epoch)"); await openPreferences(c);
  reply.resolve({audio_url:"/audio/synthetic.wav"}); await speaking;
  assert.equal(c.el("reply-audio").playCount || 0,0); assert.equal(c.el("reply-audio").src,undefined);
});

test("a slow first homepage cannot reset settings the user has already opened",async()=>{
  const home=deferred(), c=await client({initialRaw:null,stayHome:true,initialToday:home.promise});
  await openPreferences(c); c.el("setup-text-size").value="xlarge"; c.el("setup-cloud").checked=true;
  const epoch=c.run("setupState.epoch");
  home.resolve({reminders:[],health:[],health_count:0,memory_count:0,photo_count:0}); await tick();
  assert.equal(c.run("setupState.epoch"),epoch); assert.equal(c.el("setup-text-size").value,"xlarge");
  assert.equal(c.el("setup-cloud").checked,true); assert.equal(c.run("preferences.cloudConsentVersion"),null);
});

test("a slow first homepage cannot open setup over a later conversation",async()=>{
  const home=deferred(), c=await client({initialRaw:null,stayHome:true,initialToday:home.promise});
  await c.run("selectGeneral()"); c.input("較晚輸入的草稿");
  home.resolve({reminders:[],health:[],health_count:0,memory_count:0,photo_count:0}); await tick();
  assert.equal(c.run("state.mode"),"general"); assert.notEqual(c.el("setup-dialog").open,true);
  assert.equal(c.el("message").value,"較晚輸入的草稿");
});

test("revoking future cloud choice retains an already committed reply without resending",async()=>{
  const c=await client(), reply=deferred(), saved=exchange("before-revocation"); c.queue("/api/chat",reply.promise);
  c.input("先前明確允許的合成文字"); const sending=c.submit("chat-form");
  await openPreferences(c); c.el("setup-cloud").checked=false; await c.submit("setup-form");
  c.queue("/api/conversation",{exchanges:[saved]}); reply.resolve({exchange:saved}); await sending;
  assert.equal(c.run("preferences.cloudConsentVersion"),null); assert.equal(c.posts("/api/chat").length,1);
  assert.equal(c.el("message").value,""); assert.equal(c.run("state.retries.size"),0);
  assert.ok(c.el("conversation").innerHTML.includes("before-revocation"));
});

test("setup labels and readable-size styles target real controls without global zoom",()=>{
  for (const id of ["setup-text-size","setup-rate"]) assert.match(html,new RegExp(`for="${id}"`));
  assert.match(html,/id="setup-cloud" type="checkbox"/); assert.doesNotMatch(html,/id="setup-cloud"[^>]* checked/);
  assert.match(styles,/body\.text-large/); assert.match(styles,/body\.text-xlarge/); assert.doesNotMatch(styles,/\bzoom\s*:/);
});

test("the global reminder bell is not hidden by the non-home stylesheet rule", () => {
  assert.doesNotMatch(styles, /body:not\(\.home-mode\)\s+\.bell\b/);
});

function leaveWarning(c) {
  const event={prevented:false,preventDefault(){this.prevented=true;}};
  c.browserEvents.get("beforeunload")(event); return event;
}
const restarted = (values={}) => ({token:"restarted-synthetic-session",photos:[],voice_enabled:true,cloud_consent_version:"2026-10-17-v1",...values});
function receipt(c,key="general",id="recovered") {
  const requestId=c.run(`state.retries.get(${JSON.stringify(key)}).requestId`), photoId=key.startsWith("photo:") ? key.slice(6) : null;
  const saved={...exchange(id),request_id:requestId,photo_id:photoId};
  return {path:`/api/chat-status?request_id=${encodeURIComponent(requestId)}${photoId ? `&photo_id=${encodeURIComponent(photoId)}` : ""}`,data:{request_id:requestId,photo_id:photoId,state:"completed",exchange:saved}};
}

for (const photo of [false,true]) {
  test(`${photo ? "photo" : "general"} microphone granted after pagehide is closed without starting a recorder`,async()=>{
    const permission=deferred(); let stops=0;
    const c=await client({microphone:()=>permission.promise}); if(photo) await c.run("selectPhoto('p')");
    c.input("未送出草稿"); const opening=c.click("record"); c.browserEvents.get("pagehide")();
    permission.resolve({getTracks:()=>[{stop(){stops++;}},{stop(){stops++;}}]}); await opening;
    assert.equal(stops,2); assert.equal(c.run("recorder"),null); assert.equal(c.run("state.recording"),false);
    assert.equal(c.el("message").value,"未送出草稿"); assert.equal(c.posts("/api/transcribe").length,0);
    await c.click("record"); assert.equal(c.microphoneOpens(),1,"An inactive page cannot request another microphone");
  });
}

test("a restored page ignores an old permission result without stopping its newer recording",async()=>{
  const old=deferred(), next=deferred(); let calls=0,oldStops=0,nextStops=0;
  const c=await client({microphone:()=>++calls === 1 ? old.promise : next.promise});
  const first=c.click("record"); c.browserEvents.get("pagehide")(); c.browserEvents.get("pageshow")();
  const second=c.click("record"); next.resolve({getTracks:()=>[{stop(){nextStops++;}}]}); await second;
  const current=c.run("recorder"); old.resolve({getTracks:()=>[{stop(){oldStops++;}}]}); await first;
  assert.equal(oldStops,1); assert.equal(nextStops,0); assert.equal(c.run("recorder"),current);
  assert.equal(c.run("state.recording"),true); c.browserEvents.get("pagehide")();
  assert.equal(nextStops,1); assert.equal(c.posts("/api/transcribe").length,0);
});

test("a late denied permission cannot overwrite a restored page's newer recording",async()=>{
  let rejectOld,calls=0; const old=new Promise((resolve,reject)=>{rejectOld=reject;});
  const c=await client({microphone:()=>++calls === 1 ? old : {getTracks:()=>[{stop(){}}]}});
  const first=c.click("record"); c.browserEvents.get("pagehide")(); c.browserEvents.get("pageshow")(); await c.click("record");
  rejectOld(Object.assign(new Error("old denial"),{name:"NotAllowedError"})); await first;
  assert.equal(c.run("state.recording"),true); assert.equal(c.run("recorder.state"),"recording");
  assert.equal(c.el("status").textContent.includes("old denial"),false); c.browserEvents.get("pagehide")();
});

test("leaving an active recording stops it without transcribing or reopening on pageshow",async()=>{
  const c=await client(); await c.click("record"); const recording=c.run("recorder");
  assert.equal(leaveWarning(c).prevented,true); c.browserEvents.get("pagehide")(); await recording.done;
  c.browserEvents.get("pageshow")(); assert.equal(c.run("state.recording"),false); assert.equal(c.run("recorder"),null);
  assert.equal(c.posts("/api/transcribe").length,0); assert.equal(c.microphoneOpens(),1);
});

test("cancelling a beforeunload warning does not invalidate the current microphone attempt",async()=>{
  const permission=deferred(),c=await client({microphone:()=>permission.promise}); const opening=c.click("record");
  const attempt=c.run("recordingEpoch"); assert.equal(leaveWarning(c).prevented,true);
  assert.equal(c.run("recordingEpoch"),attempt); permission.resolve({getTracks:()=>[{stop(){}}]}); await opening;
  assert.equal(c.run("recorder.state"),"recording"); c.browserEvents.get("pagehide")();
});

test("clean pages have no leave warning and typing then clearing a draft resets it",async()=>{
  const c=await client(); assert.equal(leaveWarning(c).prevented,false);
  c.input("健康草稿不應寫入瀏覽器儲存"); const event=leaveWarning(c);
  assert.equal(event.prevented,true); assert.equal(event.returnValue,""); assert.equal(c.preferenceWrites.length,0);
  c.input("   "); assert.equal(leaveWarning(c).prevented,false);
});

test("a draft in another conversation and deferred transcription both retain the leave warning",async()=>{
  const c=await client(); c.input("一般聊天草稿"); await c.run("selectPhoto('p')");
  assert.equal(c.el("message").value,""); assert.equal(leaveWarning(c).prevented,true);
  c.run("state.drafts.clear(); state.transcripts.set('photo:p','待確認辨識');");
  assert.equal(leaveWarning(c).prevented,true); c.run("state.transcripts.clear()"); assert.equal(leaveWarning(c).prevented,false);
});

test("pending and uncertain operations warn even with no visible draft",async()=>{
  const c=await client(),pending=deferred(); c.queue("/api/chat",pending.promise);
  c.input("合成待確認請求"); const sending=c.submit("chat-form"); assert.equal(c.el("message").value,"");
  assert.equal(leaveWarning(c).prevented,true);
  pending.resolve({__error:true,__status:503,error:"synthetic unknown result"}); await sending; c.input("");
  assert.equal(leaveWarning(c).prevented,true); assert.equal(c.run("state.retries.get('general').uncertain"),true);
});

test("a definitely rejected chat does not leave a stale warning after its draft is cleared",async()=>{
  const c=await client(); c.queue("/api/chat",{__error:true,__status:400,error:"synthetic rejection"});
  c.input("合成被拒絕請求"); await c.submit("chat-form"); c.input("");
  assert.equal(leaveWarning(c).prevented,false);
});

test("an acknowledged chat no longer warns after its read is confirmed",async()=>{
  const c=await client(),saved=exchange(); c.queue("/api/chat",{exchange:saved}); c.queue("/api/conversation",{exchanges:[saved]});
  c.input("合成已完成請求"); await c.submit("chat-form"); assert.equal(leaveWarning(c).prevented,false);
});

test("expired sessions reconnect without reload and use the new token only on a later explicit send",async()=>{
  const c=await client(); c.input("服務重啟前的草稿");
  c.queue("/api/conversation",{__error:true,__status:403,code:"session_expired",error:"synthetic expired"}); await c.run("selectGeneral()");
  assert.equal(c.el("connection-panel").hidden,false); assert.equal(c.el("message").value,"服務重啟前的草稿");
  c.queue("/api/bootstrap",restarted()); await c.click("reconnect");
  assert.equal(c.run("state.token"),"restarted-synthetic-session"); assert.equal(c.run("state.mode"),"general");
  assert.equal(c.el("message").value,"服務重啟前的草稿"); assert.equal(c.posts("/api/chat").length,0);
  assert.equal(c.el("refresh-conversation").hidden,false); await c.click("refresh-conversation");
  c.queue("/api/chat",{exchange:exchange()}); await c.submit("chat-form");
  assert.equal(c.posts("/api/chat")[0].options.headers["X-Album-Token"],"restarted-synthetic-session");
});

test("reconnect never automatically resends a definitely rejected chat or changes its retry ID",async()=>{
  const c=await client(); c.queue("/api/chat",{__error:true,__status:403,code:"session_expired",error:"expired"});
  c.input("合成未授權請求"); await c.submit("chat-form"); const id=c.run("state.retries.get('general').requestId");
  c.queue("/api/bootstrap",restarted()); await c.click("reconnect");
  assert.equal(c.posts("/api/chat").length,1); assert.equal(c.run("state.retries.get('general').requestId"),id);
  assert.equal(c.calls.filter(call=>call.path.startsWith("/api/chat-status")).length,0);
  assert.equal(c.el("message").value,"合成未授權請求"); assert.equal(c.preferenceWrites.length,0);
});

for (const photo of [false,true]) {
  test(`reconnect recovers an acknowledged ${photo ? "photo" : "general"} chat through GET without sending it again`,async()=>{
    const c=await client(); if(photo) await c.run("selectPhoto('p')");
    const path=photo ? "/api/photos/p/chat" : "/api/chat",key=photo ? "photo:p" : "general";
    c.queue(path,async()=>{throw new TypeError("synthetic lost reply");}); c.input("合成已執行但回應遺失"); await c.submit("chat-form");
    const result=receipt(c,key); c.queue("/api/bootstrap",restarted()); c.queue(result.path,result.data); await c.click("reconnect");
    assert.equal(c.posts(path).length,1); assert.equal(c.el("message").value,""); assert.equal(c.run("state.retries.size"),0);
    assert.ok(c.el("conversation").innerHTML.includes("recovered")); assert.ok(c.el("connection-status").textContent.includes("已找回 1"));
    const query=c.calls.find(call=>call.path===result.path); assert.equal(query.options.method,undefined);
    assert.equal(query.options.headers["X-VoCare-Cloud-Consent"],undefined); assert.equal(c.posts("/api/speech").length,0);
  });
}

test("recovering a previous receipt preserves a newer unsent draft and current settings form",async()=>{
  const c=await client(); c.queue("/api/chat",{__error:true,__status:503,error:"unknown"});
  c.input("先前的合成文字"); await c.submit("chat-form"); c.input("較新的草稿"); await openPreferences(c); c.el("setup-rate").value="1.2";
  const result=receipt(c); c.queue("/api/bootstrap",restarted()); c.queue(result.path,result.data); await c.click("reconnect");
  assert.equal(c.el("message").value,"較新的草稿"); assert.equal(c.el("setup-dialog").open,true); assert.equal(c.el("setup-rate").value,"1.2");
  assert.equal(c.posts("/api/chat").length,1); assert.equal(leaveWarning(c).prevented,true);
});

test("a missing receipt remains unconfirmed rather than claiming the original action did not run",async()=>{
  const c=await client(); c.queue("/api/chat",{__error:true,__status:503,error:"unknown"}); c.input("合成未知結果"); await c.submit("chat-form");
  const result=receipt(c); result.data.state="unconfirmed"; result.data.exchange=null;
  c.queue("/api/bootstrap",restarted()); c.queue(result.path,result.data); await c.click("reconnect");
  assert.equal(c.el("message").value,"合成未知結果"); assert.equal(c.run("state.retries.size"),1); assert.equal(c.posts("/api/chat").length,1);
  assert.ok(c.el("connection-status").textContent.includes("不代表沒有執行"));
});

for (const late of ["success","failure"]) {
  test(`a late original POST ${late} cannot undo a receipt recovered during reconnect or alter a newer pending chat`,async()=>{
    const c=await client(),old=deferred(),next=deferred(); c.queue("/api/chat",old.promise,next.promise);
    c.input("舊的合成操作"); const first=c.submit("chat-form"), result=receipt(c);
    c.queue("/api/bootstrap",restarted()); c.queue(result.path,result.data); await c.click("reconnect");
    assert.equal(c.run("state.busy"),false); c.input("新的合成操作"); const second=c.submit("chat-form");
    const nextId=c.run("state.retries.get('general').requestId");
    old.resolve(late === "success" ? {exchange:result.data.exchange} : {__error:true,__status:403,code:"session_expired",error:"old failure"}); await first;
    assert.equal(c.run("state.retries.get('general').requestId"),nextId); assert.equal(c.run("state.pendingChats.get('general')"),"新的合成操作");
    assert.equal(c.el("message").value,""); assert.ok(c.el("connection-status").textContent.includes("已恢復連線"));
    const saved=exchange("new"); c.queue("/api/conversation",{exchanges:[result.data.exchange,saved]}); next.resolve({exchange:saved}); await second;
    assert.equal(c.posts("/api/chat").length,2); assert.equal(c.run("state.retries.size"),0);
  });
}

for (const kind of ["wrong_request","wrong_scope","missing_exchange"]) {
  test(`malformed receipt ${kind} cannot clear a draft or claim completion`,async()=>{
    const c=await client(); c.queue("/api/chat",{__error:true,__status:503,error:"unknown"}); c.input("合成保留草稿"); await c.submit("chat-form");
    const result=receipt(c);
    if(kind==="wrong_request") result.data.exchange.request_id="not-the-request";
    if(kind==="wrong_scope") result.data.photo_id="other-photo";
    if(kind==="missing_exchange") result.data.exchange=null;
    c.queue("/api/bootstrap",restarted()); c.queue(result.path,result.data); await c.click("reconnect");
    assert.equal(c.el("message").value,"合成保留草稿"); assert.equal(c.run("state.retries.size"),1); assert.ok(c.el("connection-status").textContent.includes("未確認"));
  });
}

test("a slow reconnect deduplicates clicks and does not navigate over a newer page",async()=>{
  const c=await client(),boot=deferred(); c.queue("/api/bootstrap",boot.promise); const connecting=c.click("reconnect"); await c.click("reconnect");
  await c.run("selectPhoto('p')"); c.input("照片的新草稿"); boot.resolve(restarted()); await connecting;
  assert.equal(c.calls.filter(call=>call.path==="/api/bootstrap").length,2); assert.equal(c.run("state.photoId"),"p");
  assert.equal(c.el("message").value,"照片的新草稿"); assert.equal(c.el("reconnect").disabled,false);
});

test("reconnect preserves unconfirmed reminder operation IDs without sending or confirming them",async()=>{
  const c=await client(); c.run("reminderOperation.pending={operation:'create',requestId:'synthetic-reminder-retry',payload:{title:'合成提醒'}};");
  c.el("reminder-editor-dialog").showModal(); c.el("reminder-title-input").value="未完成的提醒草稿";
  c.queue("/api/bootstrap",restarted()); await c.click("reconnect");
  assert.equal(c.run("reminderOperation.pending.requestId"),"synthetic-reminder-retry"); assert.equal(c.el("reminder-title-input").value,"未完成的提醒草稿");
  assert.equal(c.posts("/api/reminders").length,0); assert.equal(leaveWarning(c).prevented,true);
});

test("reconnect is deferred while a microphone is active or its permission check is pending",async()=>{
  const c=await client(); await c.click("record"); await c.click("reconnect");
  assert.equal(c.calls.filter(call=>call.path==="/api/bootstrap").length,1); assert.ok(c.el("connection-status").textContent.includes("先結束"));
  c.browserEvents.get("pagehide")();
});

for (const data of [{token:"bad",photos:null,voice_enabled:true},restarted({cloud_consent_version:"old"})]) {
  test(`invalid or mismatched reconnect bootstrap leaves the old page untouched ${JSON.stringify(data)}`,async()=>{
    const c=await client(); c.input("合成保留內容"); const old=c.run("state.token"); c.queue("/api/bootstrap",data); await c.click("reconnect");
    assert.equal(c.run("state.token"),old); assert.equal(c.el("message").value,"合成保留內容"); assert.equal(c.el("reconnect").disabled,false);
    assert.equal(c.el("connection-panel").classList.contains("error"),true);
  });
}

test("reconnect timeout releases the button and retains the draft and previous session",async()=>{
  const c=await client({respectAbort:true}),boot=deferred(); c.input("逾時仍保留的草稿"); c.queue("/api/bootstrap",boot.promise);
  const old=c.run("state.token"),connecting=c.click("reconnect"); [...c.timers.values()].find(timer=>timer.ms===15000).fn(); await connecting;
  assert.equal(c.run("state.token"),old); assert.equal(c.el("message").value,"逾時仍保留的草稿"); assert.equal(c.el("reconnect").disabled,false);
  assert.ok(c.el("connection-status").textContent.includes("逾時")); assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
});

test("pagehide cancels reconnect and an ignored late bootstrap cannot replace a restored session",async()=>{
  const c=await client(),boot=deferred(); c.queue("/api/bootstrap",boot.promise); const old=c.run("state.token"),connecting=c.click("reconnect");
  c.browserEvents.get("pagehide")(); c.browserEvents.get("pageshow")(); boot.resolve(restarted()); await connecting;
  assert.equal(c.run("state.token"),old); assert.equal(c.run("connection.reconnecting"),false); assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
});

const homeStarters=[
  ["分享今天的一件事","我想分享今天的一件事。","今天有什麼開心或難忘的事？"],
  ["回想以前的生活","我想聊聊學生時代、工作或故鄉。","聊聊學生時代、工作或故鄉。"],
  ["說說最近的家人","我想說說家人的近況與生活點滴。","分享家人的近況與生活點滴。"],
];

test("home starters show the specified calm topics and preserve editable drafts without decorative arrows",async()=>{
  const buttons=[...html.matchAll(/<button class="suggestion" type="button" data-ask="([^"]+)">([\s\S]*?)<\/button>/g)];
  assert.deepEqual(buttons.map(([,ask,body])=>[body.match(/class="suggestion-title">([^<]+)/)[1],ask,body.match(/class="suggestion-description">([^<]+)/)[1]]),homeStarters);
  const c=await client({stayHome:true});
  assert.deepEqual(c.suggestions.map(button=>button.dataset.ask),homeStarters.map(([,draft])=>draft));
  assert.ok(html.includes("選個有興趣的話題，慢慢聊。"));
  for (const old of ["今天有什麼行程？","我最近睡得好嗎？","高血壓的飲食要注意什麼？"]) {
    assert.equal(buttons.some(([,ask])=>ask===old),false);
  }
});

for (const [index,[label,draft]] of homeStarters.entries()) {
  test(`home topic ${index + 1} uses its real button to prepare an editable draft without submitting`,async()=>{
    const c=await client({stayHome:true}); await c.suggestions[index].listeners.get("click")();
    assert.equal(c.run("state.mode"),"general"); assert.equal(c.el("message").value,draft);
    assert.equal(c.run("state.drafts.get('general')"),draft);
    assert.ok(label.length>0);
    assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
    assert.equal(c.el("chat-form").requestSubmitCount || 0,0); assert.equal(c.microphoneOpens(),0);
    assert.ok(c.el("voice-hint").textContent.includes("尚未送出")); assert.equal(leaveWarning(c).prevented,true);
    assert.equal(c.preferenceWrites.length,0);
  });
}

test("topic placement does not require or silently grant cloud consent",async()=>{
  const c=await client({initialRaw:JSON.stringify(prefRecord({cloudConsentVersion:null}))});
  await c.run("askVoCare('合成話題')"); assert.equal(c.el("message").value,"合成話題");
  assert.equal(c.run("preferences.cloudConsentVersion"),null); assert.equal(c.posts("/api/chat").length,0);
});

test("choosing a topic first preserves an existing draft, then appends only after an explicit choice",async()=>{
  const c=await client(); c.input("原本的草稿\n保留原格式"); await c.run("selectHome()"); await c.run("askVoCare('合成話題')");
  assert.equal(c.el("suggestion-dialog").open,true); assert.equal(c.el("message").value,"原本的草稿\n保留原格式");
  assert.equal(c.el("suggestion-original").textContent,"原本的草稿\n保留原格式"); assert.equal(c.el("suggestion-preview").textContent,"合成話題");
  await c.click("suggestion-append"); await c.click("suggestion-append");
  assert.equal(c.el("message").value,"原本的草稿\n保留原格式\n合成話題"); assert.equal(c.el("suggestion-dialog").open,false);
  assert.equal(c.posts("/api/chat").length,0); assert.equal(c.run("state.drafts.get('general')"),c.el("message").value);
});

test("explicitly replacing a draft only changes local text, never sends or clears other conversation drafts",async()=>{
  const c=await client(); c.input("原本的一般草稿"); await c.run("selectPhoto('p')"); c.input("照片草稿仍保留");
  await c.run("askVoCare('合成替換話題')"); await c.click("suggestion-replace");
  assert.equal(c.el("message").value,"合成替換話題"); assert.equal(c.run("state.drafts.get('photo:p')"),"照片草稿仍保留");
  assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
});

for (const button of ["suggestion-cancel","suggestion-close"]) {
  test(`${button} keeps the original draft and does not apply or submit the topic`,async()=>{
    const c=await client(); c.input("不能遺失的草稿"); await c.run("askVoCare('尚未套用的話題')");
    await c.click(button); c.el("suggestion-dialog").listeners.get("close")();
    assert.equal(c.el("message").value,"不能遺失的草稿"); assert.equal(c.run("suggestionState.target"),null);
    assert.equal(c.posts("/api/chat").length,0); assert.equal(leaveWarning(c).prevented,true);
  });
}

test("selecting a topic already in the draft does not duplicate or submit it",async()=>{
  const c=await client(); c.input("同一個合成話題"); await c.run("askVoCare('同一個合成話題')");
  assert.notEqual(c.el("suggestion-dialog").open,true); assert.equal(c.el("message").value,"同一個合成話題");
  assert.equal(c.posts("/api/chat").length,0);
});

test("an overlong append retains both texts and allows a separate explicit replace",async()=>{
  const c=await client(); c.input("x".repeat(3999)); await c.run("askVoCare('合成話題')"); await c.click("suggestion-append");
  assert.equal(c.el("message").value,"x".repeat(3999)); assert.equal(c.el("suggestion-dialog").open,true);
  assert.ok(c.el("suggestion-error").textContent.includes("4000")); assert.equal(c.el("suggestion-preview").textContent,"合成話題");
  await c.click("suggestion-replace"); assert.equal(c.el("message").value,"合成話題"); assert.equal(c.posts("/api/chat").length,0);
});

test("an append exactly at the message limit is neither truncated nor submitted",async()=>{
  const c=await client(); c.input("x".repeat(3995)); await c.run("askVoCare('四個字啊')"); await c.click("suggestion-append");
  assert.equal(c.el("message").value.length,4000); assert.ok(c.el("message").value.endsWith("\n四個字啊")); assert.equal(c.posts("/api/chat").length,0);
});

test("a changed draft must be reviewed again before applying the topic",async()=>{
  const c=await client(); c.input("較早的草稿"); await c.run("askVoCare('合成話題')"); c.input("較新的草稿"); await c.click("suggestion-replace");
  assert.equal(c.el("message").value,"較新的草稿"); assert.equal(c.el("suggestion-original").textContent,"較新的草稿");
  assert.ok(c.el("suggestion-error").textContent.includes("重新確認")); await c.click("suggestion-append");
  assert.equal(c.el("message").value,"較新的草稿\n合成話題"); assert.equal(c.posts("/api/chat").length,0);
});

test("pending transcript text is not consumed or overwritten by a topic choice",async()=>{
  const c=await client(); c.run("state.transcripts.set('general','尚未確認的辨識文字')");
  await c.run("askVoCare('合成話題')"); assert.equal(c.el("message").value,"合成話題");
  assert.equal(c.run("state.transcripts.get('general')"),"尚未確認的辨識文字"); assert.equal(c.el("review-transcript").hidden,false);
  assert.equal(c.posts("/api/transcribe").length,0); assert.equal(c.posts("/api/chat").length,0);
});

test("a pending chat prevents topic replacement or another automatic submit",async()=>{
  const c=await client(),post=deferred(); c.queue("/api/chat",post.promise); c.input("等待結果的合成文字"); const sending=c.submit("chat-form");
  await c.run("selectHome()"); await c.run("askVoCare('不能偷偷送出的話題')");
  assert.equal(c.el("message").value,""); assert.notEqual(c.el("suggestion-dialog").open,true);
  assert.equal(c.posts("/api/chat").length,1); assert.ok(c.el("voice-hint").textContent.includes("等待結果"));
  c.queue("/api/conversation",{exchanges:[exchange()]}); post.resolve({exchange:exchange()}); await sending;
});

test("a failed chat read leaves the original draft intact and does not queue or send a topic",async()=>{
  const c=await client(); c.input("原本草稿"); c.queue("/api/conversation",{__error:true,error:"synthetic read failure"});
  await c.run("askVoCare('合成話題')"); assert.equal(c.el("message").value,"原本草稿"); assert.notEqual(c.el("suggestion-dialog").open,true);
  assert.equal(c.posts("/api/chat").length,0);
});

test("only the latest of two topic reads can place a draft",async()=>{
  const c=await client(),old=deferred(),next=deferred(); c.queue("/api/conversation",old.promise,next.promise);
  const first=c.run("askVoCare('較早的話題')"),second=c.run("askVoCare('較新的話題')");
  next.resolve({exchanges:[]}); await second; old.resolve({exchanges:[]}); await first;
  assert.equal(c.el("message").value,"較新的話題"); assert.equal(c.posts("/api/chat").length,0);
});

test("late topic reads cannot replace a different page's draft or steal focus",async()=>{
  const c=await client(),old=deferred(); c.queue("/api/conversation",old.promise); const selecting=c.run("askVoCare('過期話題')");
  await c.run("selectPhoto('p')"); c.input("照片的新草稿"); const focus=c.el("message").focusCount || 0;
  old.resolve({exchanges:[]}); await selecting;
  assert.equal(c.el("message").value,"照片的新草稿"); assert.equal(c.el("message").focusCount || 0,focus); assert.notEqual(c.el("suggestion-dialog").open,true);
});

test("pagehide invalidates a late topic read even after the page has been restored",async()=>{
  const c=await client(),old=deferred(); c.queue("/api/conversation",old.promise); const selecting=c.run("askVoCare('不該晚到的話題')");
  c.browserEvents.get("pagehide")(); c.browserEvents.get("pageshow")(); old.resolve({exchanges:[]}); await selecting;
  assert.equal(c.el("message").value,""); assert.equal(c.posts("/api/chat").length,0);
});

test("navigation invalidates a topic choice and stale clicks do not affect the new draft",async()=>{
  const c=await client(); c.input("一般草稿"); await c.run("askVoCare('合成話題')"); await c.run("selectPhoto('p')"); c.input("照片草稿");
  await c.click("suggestion-replace"); assert.equal(c.el("message").value,"照片草稿"); assert.equal(c.el("suggestion-dialog").open,false);
});

test("a queued old close event cannot clear a newly reopened topic choice",async()=>{
  const c=await client(); c.input("原草稿"); await c.run("askVoCare('舊話題')"); c.el("suggestion-dialog").close();
  await c.run("askVoCare('新話題')"); c.el("suggestion-dialog").listeners.get("close")(); await c.click("suggestion-append");
  assert.equal(c.el("message").value,"原草稿\n新話題");
});

for (const value of [null,42,"","x".repeat(4001),"bad\u0000topic"]) {
  test(`invalid topic input cannot navigate, overwrite or submit ${JSON.stringify(value).slice(0,35)}`,async()=>{
    const c=await client(); c.input("原草稿"); const calls=c.calls.length;
    await c.run(`askVoCare(${JSON.stringify(value)})`); assert.equal(c.calls.length,calls); assert.equal(c.el("message").value,"原草稿");
  });
}

for (const button of ["start-chat","home-voice-entry","general-nav","talk-health"]) {
  test(`${button} enters chat with clear next steps but no microphone request or message`,async()=>{
    const c=await client({stayHome:true}); await c.click(button);
    assert.equal(c.run("state.mode"),"general"); assert.equal(c.microphoneOpens(),0); assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
    assert.ok(c.el("voice-hint").textContent.includes("尚未錄音")); assert.ok(c.el("voice-hint").textContent.includes("用說的"));
    assert.equal(c.el("record").focusCount,1); assert.equal(c.preferenceWrites.length,0);
  });
}

test("secondary text entry reuses chat without changing voice preferences, recording or sending",async()=>{
  const c=await client({stayHome:true});
  assert.equal(c.el("start-text-chat").hidden,false);
  await c.click("start-text-chat");
  assert.equal(c.run("state.mode"),"general"); assert.equal(c.run("state.voice"),true);
  assert.match(c.el("voice-hint").textContent,/直接輸入文字/);
  assert.equal(c.el("message").focusCount,1); assert.equal(c.el("record").focusCount||0,0);
  assert.equal(c.preferenceWrites.length,0); assert.equal(c.microphoneOpens(),0);
  assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
});
test("text entry preserves existing draft and pending transcription priorities",async()=>{
  const c=await client(); c.input("尚未送出的草稿"); await c.run("selectHome()");
  await c.click("start-text-chat"); assert.equal(c.el("message").value,"尚未送出的草稿");
  assert.match(c.el("voice-hint").textContent,/草稿/);
  c.run("state.transcripts.set('general','尚待確認辨識'); selectHome()");
  await c.click("start-text-chat"); assert.match(c.el("voice-hint").textContent,/待確認/);
  assert.equal(c.el("review-transcript").focusCount,1); assert.equal(c.microphoneOpens(),0);
});
test("a late text entry cannot focus over a different conversation",async()=>{
  const c=await client(),old=deferred(); c.queue("/api/conversation",old.promise);
  const entering=c.click("start-text-chat"); await c.run("selectPhoto('p')"); c.input("另一個草稿");
  const focused=c.el("message").focusCount||0; old.resolve({exchanges:[]}); await entering;
  assert.equal(c.el("message").focusCount||0,focused); assert.equal(c.el("message").value,"另一個草稿");
  assert.equal(c.microphoneOpens(),0);
});
test("voice visual follows actual service and voice mode without pretending to listen",async()=>{
  const c=await client({stayHome:true});
  assert.equal(c.el("home-voice-status").textContent,"隨時都可以開始聊天");
  assert.equal(c.el("home-voice-note").textContent,"尚未啟動麥克風");
  c.run("state.voice=false; renderHome()");
  assert.equal(c.el("start-text-chat").hidden,true);
  assert.equal(c.el("home-voice-status").textContent,"目前使用文字聊天");
  assert.match(c.el("start-chat").innerHTML,/keyboard.svg/);
  assert.equal(c.el("home-voice-icon").getAttribute("src"),"/icons/keyboard.svg");
  assert.equal(c.el("home-voice-entry").getAttribute("aria-label"),"進入文字聊天");
  assert.equal(c.microphoneOpens(),0);
  const offline=await client({stayHome:true,bootstrap:{__error:true,__status:503,error:"synthetic"}});
  for(const id of ["start-chat","start-text-chat","home-voice-entry"]) assert.equal(offline.el(id).disabled,true);
  assert.equal(offline.el("home-voice-status").textContent,"本機服務未連線");
  offline.queue("/api/bootstrap",restarted()); await offline.click("reconnect");
  assert.equal(offline.el("home-voice-entry").disabled,false);
  assert.equal(offline.el("home-voice-status").textContent,"隨時都可以開始聊天");
});
test("empty companion state links to the real family route without recording or sending",async()=>{
  const c=await client(); c.run("renderCompanionAvailability()");
  assert.equal(c.el("companion-empty").hidden,false);
  assert.match(c.el("companion-media-note").textContent,/尚未設定家人影像/);
  await c.click("choose-companion"); assert.equal(c.run("state.mode"),"family");
  assert.equal(c.microphoneOpens(),0); assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
});
test("a saved family photo is labelled as a photo, never as a live video",async()=>{
  const c=await client();
  c.run("companion.id='a'; companion.contact={id:'a',name:'隔離測試',photo_url:'/synthetic.jpg'}; renderCompanion(companion.contact)");
  assert.equal(c.el("companion-empty").hidden,true); assert.equal(c.el("companion-photo").hidden,false);
  assert.match(c.el("companion-media-note").textContent,/家人照片.*AI/);
  assert.doesNotMatch(c.el("companion-media-note").textContent,/串流已連線|本人視訊/);
  c.run("companion.contact=null; renderCompanion(null)");
  assert.equal(c.el("companion-empty").hidden,false);
});
test("local portrait video and reduced-motion photo are distinct honest media states",async()=>{
  const c=await client();
  c.run("companion.id='a'; companion.contact={id:'a',name:'隔離測試',photo_url:'/synthetic.jpg'}; motionState.id='a'; motionState.photo='/synthetic.jpg'; motionState.status={state:'ready',url:'/synthetic.mp4'}; renderCompanion(companion.contact)");
  assert.equal(c.el("companion-video").hidden,false); assert.match(c.el("companion-media-note").textContent,/本機家人形象影片.*並非本人/);
  c.run("motionQuery.matches=true; renderCompanion(companion.contact)");
  assert.equal(c.el("companion-video").hidden,true); assert.equal(c.el("companion-photo").hidden,false);
  assert.match(c.el("companion-media-note").textContent,/家人照片/); assert.equal(c.microphoneOpens(),0);
});
test("Anam preview, connected stream and failed poster never share a fake connected label",async()=>{
  const c=await client();
  c.run("var anam={}; anamInfo={configured:true,avatars:[{key:'synthetic'}],default:'synthetic'}; anamSettings.enabled=true; anamSettings.avatar='synthetic'; renderAnamStage()");
  assert.match(c.el("companion-media-note").textContent,/預覽影像/); assert.doesNotMatch(c.el("companion-media-note").textContent,/串流已連線/);
  c.run("anamLive.ready=true; renderAnamStage()"); assert.match(c.el("companion-media-note").textContent,/串流已連線.*並非真人/);
  c.run("anamLive.ready=false; anamPosterBroken=true; renderAnamStage()");
  assert.equal(c.el("companion-empty").hidden,false); assert.equal(c.el("choose-companion").hidden,true);
  assert.match(c.el("companion-empty-title").textContent,/暫時無法顯示/); assert.equal(c.microphoneOpens(),0);
});
test("the compact menu stays collapsed across home and general chat but opens on other pages",async()=>{
  const c=await client(); c.run("window.matchMedia=()=>({matches:true}); state.mode='general'; syncHomeMenu()");
  assert.equal(c.el("sidebar-menu").open,false);
  c.run("state.mode='home'; syncHomeMenu()"); assert.equal(c.el("sidebar-menu").open,false);
  c.run("state.mode='family'; syncHomeMenu()"); assert.equal(c.el("sidebar-menu").open,true);
});
test("the subtitle preview uses one real sentence and leaves the complete reply in history",async()=>{
  const c=await client();
  c.run("state.detail={exchanges:[{id:'caption1',assistant_text:'這是第一句完整回覆。這是第二句完整回覆。',sources:[]}]}; renderCaption()");
  assert.equal(c.el("caption-text").textContent,"這是第一句完整回覆。");
  assert.equal(c.run("state.detail.exchanges[0].assistant_text"),"這是第一句完整回覆。這是第二句完整回覆。");
  assert.equal(c.run("firstCaptionLine('長'.repeat(80)).length"),37);
  assert.match(styles,/body\.general-mode \.stage-caption\s*\{[^}]*position:static/);
  assert.doesNotMatch(html.slice(html.indexOf('class="stage-media"'),html.indexOf('class="stage-caption"')),/class="orb"|class="orb-halo"/);
});
for(const [flag,value,label] of [["state.recording",true,"正在聆聽"],["transcribing",true,"正在把聲音轉成文字"],["replyPlaying",true,"正在回覆"]]) {
  test(`chat status reflects ${flag} only when the real flag is set`,async()=>{
    const c=await client(); c.run(`${flag}=${value}; renderChatStatus()`);
    assert.equal(c.el("chat-status-text").textContent,label); assert.equal(c.microphoneOpens(),0);
    c.run(`${flag}=false; renderChatStatus()`); assert.equal(c.el("chat-status-text").textContent,"等待開始");
  });
}
test("text-only entry explains typing and does not promise microphone support",async()=>{
  const c=await client({bootstrap:restarted({voice_enabled:false})}); await c.click("start-chat");
  assert.ok(c.el("voice-hint").textContent.includes("直接輸入文字")); assert.equal(c.el("record").disabled,true);
  assert.equal(c.el("message").focusCount,1); assert.equal(c.microphoneOpens(),0);
});

test("a browser without recording support gets the text entry instruction",async()=>{
  const c=await client(); c.run("delete window.MediaRecorder"); await c.click("start-chat");
  assert.ok(c.el("voice-hint").textContent.includes("直接輸入文字")); assert.equal(c.microphoneOpens(),0);
});

test("chat entry prioritizes an existing draft or pending transcript instead of inviting another recording",async()=>{
  const c=await client(); c.input("保留的一般草稿"); await c.run("selectHome()"); await c.click("start-chat");
  assert.equal(c.el("message").value,"保留的一般草稿"); assert.ok(c.el("voice-hint").textContent.includes("草稿")); assert.equal(c.el("record").focusCount || 0,0);
  c.run("state.transcripts.set('general','待確認辨識')"); await c.click("talk-health");
  assert.ok(c.el("voice-hint").textContent.includes("待確認")); assert.equal(c.el("review-transcript").focusCount,1);
  assert.equal(c.microphoneOpens(),0); assert.equal(c.el("message").value,"保留的一般草稿");
});

test("a late chat entry cannot steal focus from a different page",async()=>{
  const c=await client(),old=deferred(); c.queue("/api/conversation",old.promise); const entering=c.click("start-chat");
  await c.run("selectPhoto('p')"); c.input("照片草稿"); old.resolve({exchanges:[]}); await entering;
  assert.equal(c.el("record").focusCount || 0,0); assert.equal(c.el("message").value,"照片草稿"); assert.equal(c.microphoneOpens(),0);
});

test("home entry uses the real voice mode and explicitly leaves recording to the next step",async()=>{
  const c=await client(); assert.match(html,/id="start-chat"[^>]*aria-describedby="start-chat-note"[^>]*>[\s\S]*?開始語音聊天/);
  for(const voice of [true,false]) {c.run(`state.voice=${voice}; renderHome()`); assert.ok(c.el("start-chat").innerHTML.includes(voice?"開始語音聊天":"開始文字聊天")); assert.match(c.el("start-chat-note").textContent,voice?/按下麥克風/:/文字模式/);}
  assert.match(html,/id="suggestion-dialog" aria-labelledby="suggestion-title" aria-describedby="suggestion-description"/);
  assert.equal(c.el("suggestion-append").listeners.has("click"),true); assert.equal(c.el("suggestion-replace").listeners.has("click"),true);
});

const homeContact = (id="a") => ({id:id.repeat(32),relation:"家人",name:"合成姓名",phone:"",dial:"",photo_url:""});
test("home family summary counts the existing contacts API without copying personal fields or writing",async()=>{
  const contacts=[homeContact("a"),homeContact("b")], c=await client({stayHome:true,initialContacts:{contacts,remembered:[]}});
  assert.equal(c.run("homeFamily.count"),2);
  assert.equal(c.el("home-family-count").innerHTML,"2<small>位</small>");
  assert.match(c.el("home-family-summary").textContent,/2 位/);
  assert.equal(c.el("home-family-note").textContent,"想念他們時，可以查看或補齊聯絡資料。");
  assert.doesNotMatch(c.el("home-family-summary").textContent,/可撥打|已保存.*聯絡方式/,"A saved person may not have a phone number yet");
  assert.doesNotMatch(c.run("JSON.stringify(homeFamily)"),/合成姓名|phone|photo_url/);
  assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
  assert.equal(c.microphoneOpens(),0);
  c.queue("/api/contacts",{contacts,remembered:[]}); await c.click("home-family");
  assert.equal(c.run("state.mode"),"family");
});
test("home offers quick contact only with a saved dial target and clears that claim after a refresh",async()=>{
  const contact={...homeContact(),phone:"0912345678",dial:"0912345678"};
  const c=await client({stayHome:true,initialContacts:{contacts:[contact],remembered:[]}});
  assert.equal(c.el("home-family-summary").textContent,"已加入 1 位家人");
  assert.equal(c.el("home-family-note").textContent,"想念他們時可以快速聯絡。");
  assert.doesNotMatch(c.run("JSON.stringify(homeFamily)"),/0912345678|合成姓名/);
  c.queue("/api/contacts",{contacts:[homeContact()],remembered:[]});
  await c.run("selectHome()"); await tick();
  assert.equal(c.run("homeFamily.contactable"),false);
  assert.equal(c.el("home-family-note").textContent,"想念他們時，可以查看或補齊聯絡資料。");
  assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
  assert.equal(c.microphoneOpens(),0);
});
test("home empty contacts are a real zero, not a fabricated person",async()=>{
  const c=await client({stayHome:true});
  assert.equal(c.el("home-family-count").innerHTML,"0<small>位</small>");
  assert.match(c.el("home-family-summary").textContent,/把家人的聯絡方式/);
  assert.match(c.el("home-family-note").textContent,/請家人協助加入/);
});
for(const initialContacts of [{__error:true,__status:500,error:"synthetic"},{contacts:[{name:"incomplete"}]},{contacts:null}]) {
  test("failed or malformed home contacts remain unknown rather than claiming zero: "+JSON.stringify(initialContacts),async()=>{
    const c=await client({stayHome:true,initialContacts});
    assert.equal(c.run("homeFamily.count"),null);
    assert.equal(c.el("home-family-count").innerHTML,"–<small>位</small>");
    assert.match(c.el("home-family-summary").textContent,/暫時無法讀取/);
    assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
  });
}
test("home overview failure is an unknown result, not an empty album or zero reminders",async()=>{
  const c=await client({stayHome:true,initialToday:{__error:true,__status:500,error:"synthetic overview error"}});
  assert.match(c.el("reminder-summary").textContent,/暫時無法讀取/);
  assert.match(c.el("album-count").innerHTML,/暫時無法讀取/);
  assert.doesNotMatch(c.el("reminder-list").innerHTML,/安心安排|正在整理/);
  assert.doesNotMatch(c.el("home-photos").innerHTML,/還沒有放進照片/);
  assert.match(c.el("reminder-count").innerHTML,/–/);
});
test("a failed home refresh keeps the last confirmed data and marks it as not refreshed",async()=>{
  const c=await client({stayHome:true});
  const before=c.run("JSON.stringify(state.today)");
  c.queue("/api/today",{__error:true,__status:500,error:"synthetic refresh error"}); await c.run("selectHome()");
  assert.equal(c.run("JSON.stringify(state.today)"),before);
  assert.match(c.el("status").textContent,/已載入的內容仍保留/);
});
test("a late home contact count cannot overwrite a newer visit",async()=>{
  const old=deferred(), c=await client({stayHome:true,initialContacts:old.promise});
  assert.equal(c.run("homeFamily.loading"),true);
  c.run("openPage('photo')");
  c.queue("/api/contacts",{contacts:[homeContact()],remembered:[]}); await c.run("selectHome()"); await tick();
  assert.equal(c.run("homeFamily.count"),1);
  old.resolve({contacts:[homeContact("a"),homeContact("b")],remembered:[]}); await tick();
  assert.equal(c.run("homeFamily.count"),1);
});
test("unconnected home disables starters, exposes reconnect and recovers without any automatic recording or send",async()=>{
  const c=await client({stayHome:true,bootstrap:{__error:true,__status:503,error:"synthetic unavailable"}});
  assert.equal(c.el("connection-panel").hidden,false);
  assert.equal(c.el("home-service-status")["data-state"],"offline");
  assert.equal(c.el("start-chat").disabled,true);
  assert.ok(c.suggestions.every(button=>button.disabled));
  assert.doesNotMatch(c.el("reminder-summary").textContent,/正在確認/);
  assert.doesNotMatch(c.el("home-family-summary").textContent,/正在整理/);
  c.queue("/api/bootstrap",{token:"recovered",photos:[],voice_enabled:false,cloud_consent_version:"2026-10-17-v1"});
  await c.click("reconnect");
  assert.equal(c.el("home-service-status")["data-state"],"connected");
  assert.equal(c.el("start-chat").disabled,false);
  assert.ok(c.suggestions.every(button=>!button.disabled));
  assert.match(c.el("start-chat").innerHTML,/開始文字聊天/);
  assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
  assert.equal(c.microphoneOpens(),0);
});

function receiptForRequest(request,id="ledger-ack",state="completed") {
  const photoId=request.key.startsWith("photo:") ? request.key.slice(6) : null;
  return {path:`/api/chat-status?request_id=${encodeURIComponent(request.requestId)}${photoId ? `&photo_id=${encodeURIComponent(photoId)}` : ""}`,
    data:{request_id:request.requestId,photo_id:photoId,state,exchange:state === "completed" ? {...exchange(id,request.text),request_id:request.requestId,photo_id:photoId} : null}};
}
async function unknownChat(c,text,path="/api/chat") {
  c.queue(path,{__error:true,__status:503,error:"synthetic uncertain result"}); c.input(text); await c.submit("chat-form");
  return c.run(`state.retries.get(${JSON.stringify(path === "/api/chat" ? "general" : `photo:${path.split('/')[3]}`)})`);
}

for (const photo of [false,true]) {
  test(`${photo ? "photo" : "general"} old unknown request survives a newer successful chat and remains queryable`,async()=>{
    const c=await client(); if(photo) await c.run("selectPhoto('p')");
    const path=photo ? "/api/photos/p/chat" : "/api/chat",old=await unknownChat(c,"old synthetic text",path);
    c.queue(path,{exchange:exchange("new-success")}); c.input("new synthetic text"); await c.submit("chat-form");
    assert.equal(c.run("chatRequests.size"),1); assert.equal(c.run(`chatRequests.has(${JSON.stringify(old.requestId)})`),true);
    assert.equal(c.run("state.retries.size"),0); assert.equal(c.el("chat-receipt-panel").hidden,false); assert.equal(leaveWarning(c).prevented,true);
    const ack=receiptForRequest(old); c.queue("/api/bootstrap",restarted()); c.queue(ack.path,ack.data); await c.click("check-chat-receipts");
    assert.equal(c.run("chatRequests.size"),0); assert.equal(c.el("chat-receipt-panel").hidden,true); assert.equal(c.posts(path).length,2);
    assert.equal(leaveWarning(c).prevented,false); assert.equal(c.preferenceWrites.length,0);
  });
}

test("multiple unknown requests in one conversation are retained and queried independently without replay",async()=>{
  const c=await client(),first=await unknownChat(c,"first unknown"),second=await unknownChat(c,"second unknown");
  assert.equal(c.run("chatRequests.size"),2); assert.ok(c.el("chat-receipt-message").textContent.includes("2 筆"));
  const a=receiptForRequest(first,"first-ack"),b=receiptForRequest(second,"second-ack","unconfirmed");
  c.queue("/api/bootstrap",restarted()); c.queue(a.path,a.data); c.queue(b.path,b.data); await c.click("check-chat-receipts");
  assert.equal(c.run("chatRequests.size"),1); assert.equal(c.run(`chatRequests.has(${JSON.stringify(second.requestId)})`),true);
  assert.equal(c.el("message").value,"second unknown"); assert.equal(c.posts("/api/chat").length,2);
  assert.ok(c.el("chat-receipt-message").textContent.includes("1 筆")); assert.ok(c.el("connection-status").textContent.includes("未確認"));
});

test("retrying older identical unknown text reuses its ID after a different chat succeeded",async()=>{
  const c=await client(),old=await unknownChat(c,"same old unknown");
  c.queue("/api/chat",{exchange:exchange("other")}); c.input("different new text"); await c.submit("chat-form");
  await unknownChat(c,"same old unknown");
  const bodies=c.posts("/api/chat").map(call=>JSON.parse(call.options.body));
  assert.equal(bodies[0].request_id,old.requestId); assert.equal(bodies[2].request_id,old.requestId);
  assert.notEqual(bodies[1].request_id,old.requestId); assert.equal(c.run("chatRequests.size"),1);
});

test("receipt recovery of an older request does not clear a newer pending chat or unlock its composer",async()=>{
  const c=await client(),old=await unknownChat(c,"old unknown"),post=deferred();
  c.queue("/api/chat",post.promise); c.input("new pending"); const sending=c.submit("chat-form"),current=c.run("state.retries.get('general')");
  const a=receiptForRequest(old),b=receiptForRequest(current,"pending","unconfirmed");
  c.queue("/api/bootstrap",restarted()); c.queue(a.path,a.data); c.queue(b.path,b.data); await c.click("check-chat-receipts");
  assert.equal(c.run("state.pendingChats.get('general')"),"new pending"); assert.equal(c.run("state.busy"),true);
  assert.equal(c.el("message").disabled,true); assert.equal(c.run("state.retries.get('general').requestId"),current.requestId);
  post.resolve({exchange:exchange("new-ack")}); await sending; assert.equal(c.run("chatRequests.size"),0);
});

test("recovering an older receipt cannot clear a deliberately retyped draft with identical text",async()=>{
  const c=await client(),old=await unknownChat(c,"old text");
  c.queue("/api/chat",{exchange:exchange("new")}); c.input("new text"); await c.submit("chat-form"); c.input("old text");
  const a=receiptForRequest(old); c.queue("/api/bootstrap",restarted()); c.queue(a.path,a.data); await c.click("check-chat-receipts");
  assert.equal(c.el("message").value,"old text"); assert.equal(c.run("state.drafts.get('general')"),"old text"); assert.equal(leaveWarning(c).prevented,true);
});

test("a rejected new chat cannot erase an older uncertain receipt",async()=>{
  const c=await client(),old=await unknownChat(c,"old unknown"); c.queue("/api/chat",{__error:true,__status:400,error:"rejected"});
  c.input("rejected new text"); await c.submit("chat-form"); c.input("");
  assert.equal(c.run("chatRequests.size"),1); assert.equal(c.run(`chatRequests.has(${JSON.stringify(old.requestId)})`),true);
  assert.equal(leaveWarning(c).prevented,true); assert.equal(c.el("chat-receipt-panel").hidden,false);
});

test("an older malformed receipt remains tracked even if the current request is recovered",async()=>{
  const c=await client(),old=await unknownChat(c,"old"),current=await unknownChat(c,"new");
  const a=receiptForRequest(old),b=receiptForRequest(current,"new-ack"); a.data.exchange.photo_id="wrong-photo";
  c.queue("/api/bootstrap",restarted()); c.queue(a.path,a.data); c.queue(b.path,b.data); await c.click("check-chat-receipts");
  assert.equal(c.run("chatRequests.size"),1); assert.equal(c.run(`chatRequests.has(${JSON.stringify(old.requestId)})`),true);
  assert.equal(c.run("state.retries.size"),0); assert.equal(c.el("message").value,""); assert.equal(leaveWarning(c).prevented,true);
});

test("identical text in different photo scopes never shares request IDs",async()=>{
  const c=await client(); await c.run("selectPhoto('p')"); const a=await unknownChat(c,"same text","/api/photos/p/chat");
  await c.run("selectPhoto('q')"); const b=await unknownChat(c,"same text","/api/photos/q/chat");
  assert.notEqual(a.requestId,b.requestId); assert.equal(c.run("chatRequests.size"),2);
});

test("record-only receipt checking is deduplicated and disables its button while pending",async()=>{
  const c=await client(); await unknownChat(c,"unknown"); const boot=deferred(); c.queue("/api/bootstrap",boot.promise);
  const checking=c.click("check-chat-receipts"); await c.click("reconnect"); await c.click("check-chat-receipts");
  assert.equal(c.el("check-chat-receipts").disabled,true); assert.equal(c.calls.filter(call=>call.path==="/api/bootstrap").length,2);
  boot.resolve(restarted()); await checking; assert.equal(c.posts("/api/chat").length,1); assert.equal(c.el("check-chat-receipts").disabled,false);
});

function selectStoryTitle(c,title) {c.el("story-name").value=title; c.el("story-name").listeners.get("input")();}
test("receipt lookup across general and photo conversations preserves the current unrelated draft",async()=>{
  const c=await client(),general=await unknownChat(c,"general unknown"); await c.run("selectPhoto('p')");
  const photo=await unknownChat(c,"photo unknown","/api/photos/p/chat"); await c.run("selectPhoto('q')"); c.input("unrelated draft");
  const a=receiptForRequest(general,"general-ack"),b=receiptForRequest(photo,"photo-ack");
  c.queue("/api/bootstrap",restarted()); c.queue(a.path,a.data); c.queue(b.path,b.data); await c.click("check-chat-receipts");
  assert.equal(c.run("chatRequests.size"),0); assert.equal(c.run("state.photoId"),"q"); assert.equal(c.el("message").value,"unrelated draft");
  assert.equal(c.posts("/api/chat").length,1); assert.equal(c.posts("/api/photos/p/chat").length,1);
});

test("partial receipt lookup timeout retains only unresolved entries and never replays them",async()=>{
  const c=await client({respectAbort:true}),first=await unknownChat(c,"first"),second=await unknownChat(c,"second"),pending=deferred();
  const a=receiptForRequest(first),b=receiptForRequest(second); c.queue("/api/bootstrap",restarted()); c.queue(a.path,a.data); c.queue(b.path,pending.promise);
  const checking=c.click("check-chat-receipts"); await tick(); [...c.timers.values()].find(timer=>timer.ms===15000).fn(); await checking;
  assert.equal(c.run("chatRequests.size"),1); assert.equal(c.run(`chatRequests.has(${JSON.stringify(second.requestId)})`),true);
  assert.equal(c.el("message").value,"second"); assert.ok(c.el("connection-status").textContent.includes("查詢逾時")); assert.equal(c.posts("/api/chat").length,2);
  assert.equal(c.el("check-chat-receipts").disabled,false); assert.equal(leaveWarning(c).prevented,true);
});

async function reopenStory(c,ids=["turn1"]) {
  c.el("story-dialog").close(); c.run(`state.selected = new Set(${JSON.stringify(ids)}); controls();`); await c.click("save-story");
}
function queueStoryRead(c,photo="p",stories=[savedStory]) {
  c.queue(`/api/photos/${photo}`,{...detail(photo),stories}); c.queue("/api/photos",{photos:[detail(photo).photo]});
}

test("same-photo late story success preserves a reopened dialog and its newer title draft",async()=>{
  const c=await client(); await openStory(c); const post=deferred(); c.queue("/api/photos/p/stories",post.promise);
  const saving=c.submit("story-form"); assert.equal(c.el("story-name").disabled,true); await reopenStory(c); selectStoryTitle(c,"新的未保存標題");
  assert.equal(c.el("story-name").disabled,false); assert.equal(c.el("story-submit").disabled,true);
  queueStoryRead(c); post.resolve({story:savedStory}); await saving;
  assert.equal(c.el("story-dialog").open,true); assert.equal(c.el("story-name").value,"新的未保存標題");
  assert.equal(c.el("story-submit").disabled,true,"Already-saved turns require a fresh selection, not a duplicate save");
  assert.ok(c.el("story-error").textContent.includes("已由上一筆操作保存")); assert.ok(c.el("story-save-message").textContent.includes("已儲存"));
  assert.ok(Array.from(c.run("storyPage.drafts.values()")).includes("新的未保存標題"));
});

test("a newer same-photo selection and title survive the older story commit and can be submitted explicitly",async()=>{
  const c=await client(); await openStory(c); const post=deferred(); c.queue("/api/photos/p/stories",post.promise);
  const first=c.submit("story-form"); await reopenStory(c,["turn2"]); selectStoryTitle(c,"第二個故事標題"); await c.submit("story-form");
  assert.equal(c.posts("/api/photos/p/stories").length,1); queueStoryRead(c); post.resolve({story:savedStory}); await first;
  assert.equal(c.el("story-dialog").open,true); assert.equal(c.el("story-name").value,"第二個故事標題"); assert.equal(c.el("story-submit").disabled,false);
  assert.equal(c.run("state.selected.has('turn2')"),true); const next={...savedStory,id:"second-story",title:"第二個故事標題",turn_ids:["turn2"]};
  c.queue("/api/photos/p/stories",{story:next}); queueStoryRead(c,"p",[savedStory,next]); await c.submit("story-form");
  const body=JSON.parse(c.posts("/api/photos/p/stories")[1].options.body); assert.deepEqual(body.turn_ids,["turn2"]); assert.equal(body.title,"第二個故事標題");
  assert.equal(c.el("story-dialog").open,false);
});

for (const malformed of [false,true]) {
  test(`old story ${malformed ? "malformed result" : "failure"} does not write errors into a reopened dialog`,async()=>{
    const c=await client(); await openStory(c); const post=deferred(); c.queue("/api/photos/p/stories",post.promise);
    const saving=c.submit("story-form"); await reopenStory(c,["turn2"]); selectStoryTitle(c,"新標題");
    post.resolve(malformed ? {} : {__error:true,error:"舊操作失敗"}); await saving;
    assert.equal(c.el("story-dialog").open,true); assert.equal(c.el("story-name").value,"新標題"); assert.equal(c.el("story-error").hidden,true);
    assert.equal(c.el("story-submit").disabled,false); assert.ok(c.el("story-save-message").textContent.includes("尚未確認"));
  });
}

test("story title drafts survive close and reopen without browser storage",async()=>{
  const c=await client(); await openStory(c); selectStoryTitle(c,"暫存的標題"); c.el("story-dialog").close(); c.el("story-dialog").listeners.get("close")();
  await c.run("selectGeneral()"); await c.run("selectPhoto('p')"); c.run("state.selected.add('turn1')"); await c.click("save-story");
  assert.equal(c.el("story-name").value,"暫存的標題"); assert.equal(c.preferenceWrites.length,0); assert.equal(leaveWarning(c).prevented,true);
});

test("a queued old close event cannot clear the newer story target or title",async()=>{
  const c=await client(); await openStory(c); await reopenStory(c,["turn2"]); selectStoryTitle(c,"新視窗標題");
  const owner=c.run("storyPage.epoch"); c.el("story-dialog").listeners.get("close")();
  assert.equal(c.run("storyPage.epoch"),owner); assert.deepEqual(Array.from(c.run("storyPage.target.turnIds")),["turn2"]); assert.equal(c.el("story-name").value,"新視窗標題");
});

test("story submit uses the preview's turn IDs rather than a later background selection",async()=>{
  const c=await client(); await openStory(c); c.run("state.selected.clear(); state.selected.add('turn2')");
  c.queue("/api/photos/p/stories",{story:savedStory}); queueStoryRead(c); await c.submit("story-form");
  assert.deepEqual(JSON.parse(c.posts("/api/photos/p/stories")[0].options.body).turn_ids,["turn1"]);
  assert.equal(c.run("state.selected.has('turn2')"),true);
});

test("a late story result on another page remains acknowledged without moving that page or touching its title",async()=>{
  const c=await client(); await openStory(c); const post=deferred(); c.queue("/api/photos/p/stories",post.promise); const saving=c.submit("story-form");
  await c.run("selectPhoto('q')"); c.run("state.selected.add('turn1')"); await c.click("save-story"); selectStoryTitle(c,"另一張照片的草稿");
  post.resolve({story:savedStory}); await saving;
  assert.equal(c.run("state.photoId"),"q"); assert.equal(c.el("story-dialog").open,true); assert.equal(c.el("story-name").value,"另一張照片的草稿");
  assert.ok(c.el("story-save-message").textContent.includes(savedStory.title)); assert.equal(c.el("story-error").hidden,true);
});

test("a late story refresh cannot clear the newly reopened form or its title",async()=>{
  const c=await client(); await openStory(c); const read=deferred(); c.queue("/api/photos/p/stories",{story:savedStory}); c.queue("/api/photos/p",read.promise);
  const saving=c.submit("story-form"); await tick(); await reopenStory(c,["turn2"]); selectStoryTitle(c,"清單讀取中的新草稿");
  read.resolve({...detail("p"),stories:[savedStory]}); await saving;
  assert.equal(c.el("story-dialog").open,true); assert.equal(c.el("story-name").value,"清單讀取中的新草稿"); assert.equal(c.el("story-submit").disabled,false);
});

test("an existing canonical story does not pretend a different title was newly saved",async()=>{
  const c=await client(); await openStory(c); selectStoryTitle(c,"未套用的新標題"); c.queue("/api/photos/p/stories",{story:savedStory}); queueStoryRead(c);
  await c.submit("story-form"); assert.equal(c.el("story-dialog").open,true); assert.equal(c.el("story-name").value,"未套用的新標題");
  assert.ok(c.el("story-error").textContent.includes("目前輸入的標題未另存")); assert.equal(c.el("story-submit").disabled,true);
});

for (const outcome of ["success","failure"]) {
  test(`a late photo chat ${outcome} after deletion cannot restore its text or draft`,async()=>{
    const c=await client(),post=deferred(); await c.run("selectPhoto('p')"); c.queue("/api/photos/p/chat",post.promise);
    c.input("deleted photo text"); const sending=c.submit("chat-form"),id=c.run("state.retries.get('photo:p').requestId");
    c.run("forgetPhoto('p')"); assert.equal(c.run(`chatRequests.get(${JSON.stringify(id)}).text`),null);
    post.resolve(outcome === "success" ? {exchange:exchange("deleted-ack")} : {__error:true,__status:503,error:"late failure"}); await sending;
    assert.equal(c.run("state.drafts.has('photo:p')"),false); assert.equal(c.run("state.retries.has('photo:p')"),false);
    assert.equal(c.run("state.photoId"),null); assert.equal(c.el("conversation").innerHTML.includes("deleted photo text"),false);
    assert.equal(c.run("chatRequests.size"),outcome === "success" ? 0 : 1);
  });
}

test("deleting a photo clears its story title drafts and late story acknowledgments cannot restore them",async()=>{
  const c=await client(); await openStory(c); const post=deferred(); c.queue("/api/photos/p/stories",post.promise); const saving=c.submit("story-form");
  await reopenStory(c,["turn2"]); selectStoryTitle(c,"deleted title draft"); c.run("forgetPhoto('p')");
  post.resolve({story:savedStory}); await saving;
  assert.equal(c.run("storyPage.drafts.size"),0); assert.equal(c.run("storyPage.target"),null); assert.equal(c.el("story-dialog").open,false);
  assert.equal(c.run("state.photoId"),null); assert.ok(c.el("story-save-message").textContent.includes("不會恢復"));
});

async function client(options = {}) {
  class Element {
    constructor() { this.listeners = new Map(); this.value = ""; this.hidden = false; this.checked = false; this.innerHTML = ""; const classes = new Set(); this.classList = {toggle(name,on) { on ? classes.add(name) : classes.delete(name); }, add(name) {classes.add(name);}, remove(name) {classes.delete(name);}, contains(name) {return classes.has(name);}}; }
    addEventListener(name, fn) { this.listeners.set(name, fn); }
    setAttribute(name, value) { this[name] = value; }
    getAttribute(name) { return this[name] ?? null; }
    removeAttribute(name) { delete this[name]; }
    load() {} pause() {this.pauseCount = (this.pauseCount || 0) + 1;} focus() { this.focusCount = (this.focusCount || 0) + 1; } async play() {this.playCount = (this.playCount || 0) + 1;}
    scrollIntoView() { this.scrollCount = (this.scrollCount || 0) + 1; }
    reset() { for (const field of Object.values(this.elements || {})) field.value = ""; }
    showModal() { this.open = true; }
    close() { this.open = false; }
    requestSubmit() { this.requestSubmitCount=(this.requestSubmitCount || 0)+1; return this.listeners.get("submit")?.({preventDefault(){},target:this}); }
  }
  class Recorder {
    static isTypeSupported() { return true; }
    constructor() { this.listeners = new Map(); this.state = "inactive"; }
    addEventListener(name, fn) { this.listeners.set(name, fn); }
    start() { this.state = "recording"; }
    stop() { this.state = "inactive"; this.done = this.listeners.get("stop")(); }
  }
  const elements = new Map(), queues = new Map(), calls = [];
  const el = id => { assert.ok(ids.has(id) || id === "body", `Missing HTML element ${id}`); if (!elements.has(id)) elements.set(id, new Element()); return elements.get(id); };
  for (const [, id] of source.matchAll(/\$\("([^"]+)"\)/g)) el(id);
  const suggestions=[...html.matchAll(/data-ask="([^"]+)"/g)].map(([_,text])=>Object.assign(new Element(),{dataset:{ask:text}}));
  el("photo-form").elements = Object.fromEntries(["title", "people", "place", "period", "notes"].map(name => [name, name === "title" ? el("upload-name") : new Element()]));
  el("contact-form").elements = Object.fromEntries(["relation", "name", "phone"].map(name => [name, new Element()]));
  el("contact-file").files = [];
  el("contact-form").reset = () => {
    for (const field of Object.values(el("contact-form").elements)) field.value = "";
    el("contact-file").files = []; el("contact-remove-photo").checked = false;
  };
  class FormDataFixture {
    constructor(form) { this.form = form; }
    *[Symbol.iterator]() { for (const [name, field] of Object.entries(this.form.elements)) yield [name, field.value]; }
  }
  class FileReaderFixture {
    readAsDataURL(file) {
      if (options.readFile) { options.readFile(this,file); return; }
      this.result = `data:image/png;base64,${Buffer.from(file.data || "synthetic image").toString("base64")}`; this.onload();
    }
  }
  let microphoneOpens = 0, trackStops = 0;
  let timerId = 0; const timers = new Map();
  const browserEvents = new Map(), savedPreferences = new Map(), preferenceWrites = [];
  const initialRaw = Object.hasOwn(options,"initialRaw") ? options.initialRaw : JSON.stringify({version:1,onboardingDone:true,textSize:"normal",playbackRate:1,autoRead:false,cloudConsentVersion:"2026-10-17-v1"});
  if (initialRaw !== null) savedPreferences.set("vocare.preferences.v1",initialRaw);
  const storage = {getItem:key => {if (options.readStorageError) throw new Error("synthetic storage denial"); return savedPreferences.get(key) ?? null;}, setItem:(key,value) => {if (options.writeStorageError) throw new Error("synthetic quota denial"); savedPreferences.set(key,value); preferenceWrites.push({key,value});}};
  const motionMedia={matches:false,addEventListener(){}};
  const context = vm.createContext({
    document:{getElementById:el, querySelector:selector => selector === "dialog[open]" ? [...elements].find(([id,value]) => id.endsWith("-dialog") && value.open)?.[1] || null : new Element(), querySelectorAll:selector => ["[data-ask]", ".suggestion"].includes(selector) ? suggestions : [], addEventListener() {}, body:el("body")},
    window:{addEventListener(name,fn) {browserEvents.set(name,fn);}, matchMedia:query=>query.includes("prefers-reduced-motion")?motionMedia:{matches:false}, MediaRecorder:Recorder,localStorage:storage},
    navigator:{mediaDevices:{getUserMedia:async () => { microphoneOpens++; if (options.microphone) return options.microphone(); return {getTracks:() => [{stop() { trackStops++; }}]}; }}},
    MediaRecorder:Recorder, FormData:FormDataFixture, FileReader:FileReaderFixture, crypto:webcrypto, AbortController, Blob, URL,
    setTimeout:(fn,ms) => {const id=++timerId; timers.set(id,{fn,ms}); return id;}, clearTimeout:id => timers.delete(id), setInterval:() => 0, clearInterval() {},
    fetch:async (path, requestOptions) => {
      calls.push({path, options:requestOptions});
      const queued = queues.get(path);
      let value;
      if (queued?.length) {
        const pending = typeof queued[0] === "function" ? queued.shift()() : queued.shift();
        if (options.respectAbort && requestOptions.signal) {
          const signal=requestOptions.signal;
          let aborted;
          try { value=await Promise.race([pending,new Promise((resolve,reject)=>{aborted=()=>reject(Object.assign(new Error("synthetic abort"),{name:"AbortError"})); if(signal.aborted) aborted(); else signal.addEventListener("abort",aborted,{once:true});})]); }
          finally {signal.removeEventListener("abort",aborted);}
        } else value = await pending;
      }
      else if (path === "/api/bootstrap") value = options.bootstrap || {token:"synthetic", photos:[], voice_enabled:true,cloud_consent_version:"2026-10-17-v1"};
      else if (path === "/api/readiness") value = {version:1,cloud_consent_version:"2026-10-17-v1",cloud_key_state:"missing",health_index_present:false,voice_enabled:true,ffmpeg_available:false,recognizer_loaded:false,speech_loaded:false,notifications:{enabled:false,running:false}};
      else if (path === "/api/today") value = await (options.initialToday || {reminders:[], health:[], health_count:0, memory_count:0, photo_count:0});
      else if (path === "/api/conversation") value = {exchanges:[]};
      else if (path === "/api/contacts") value = await (options.initialContacts || {contacts:[],remembered:[]});
      else if (path === "/api/anam") value = {configured:false,avatars:[],default:""};
      else if (path === "/api/photos") value = {photos:[]};
      else if (/^\/api\/photos\/[^/]+$/.test(path)) value = detail(path.split("/").at(-1));
      else throw new Error(`Unconfigured fixture ${path}`);
      return {ok:!value.__error, status:value.__status || (value.__error ? 400 : 200), json:async () => value.__jsonPending ? await value.__jsonPending : value};
    },
  });
  vm.runInContext(source, context);
  const run = code => vm.runInContext(code, context);
  await tick(); if (!options.stayHome) await run("selectGeneral()");
  const queue = (path, ...responses) => queues.set(path, responses);
  const click = id => el(id).listeners.get("click")();
  const submit = id => el(id).listeners.get("submit")({preventDefault() {}, target:el(id)});
  const input = text => { el("message").value = text; el("message").listeners.get("input")(); };
  const posts = path => calls.filter(call => call.path === path && call.options.method === "POST");
  const transcribe = async text => {
    queue("/api/transcribe", {text}); await click("record");
    const current = run("recorder"); await click("record"); await current.done;
  };
  return {el, run, queue, click, submit, input, posts, calls, transcribe, browserEvents,savedPreferences,preferenceWrites,timers,suggestions,
    microphoneOpens:() => microphoneOpens, trackStops:() => trackStops};
}

for (const photoMode of [false, true]) {
  test(`acknowledged ${photoMode ? "photo" : "general"} chat survives a failed read without resending`, async () => {
    const c = await client();
    if (photoMode) await c.run("selectPhoto('p')");
    const route = photoMode ? "/api/photos/p/chat" : "/api/chat";
    const read = photoMode ? "/api/photos/p" : "/api/conversation";
    const saved = exchange();
    c.queue(route, {exchange:saved}); c.queue(read, {__error:true,error:"synthetic read failure"});
    c.input("合成測試文字"); await c.submit("chat-form");
    assert.equal(c.el("message").value, "", "Committed input must not become an unsent draft");
    assert.ok(c.el("conversation").innerHTML.includes(saved.assistant_text), "The POST reply remains visible");
    assert.equal(c.el("refresh-conversation").hidden, false);
    assert.ok(c.el("composer-status").textContent.includes("訊息已送出"));
    assert.equal(c.run("state.busy"), false);
    await c.submit("chat-form");
    assert.equal(c.posts(route).length, 1, "A blank retry must not replay a committed action");
    c.input("下一段尚未送出的草稿");
    c.queue(read, photoMode ? {...detail("p"), exchanges:[saved]} : {exchanges:[saved]});
    await c.click("refresh-conversation");
    assert.equal(c.posts(route).length, 1, "Refresh performs reads only");
    assert.equal(c.el("message").value, "下一段尚未送出的草稿");
    assert.equal(c.el("refresh-conversation").hidden, true);
    assert.equal(c.el("composer-status").hidden, true);
  });
}

test("an unacknowledged POST failure keeps the same retry request ID", async () => {
  const c = await client();
  c.queue("/api/chat", {__error:true,error:"synthetic interrupted response"}, {exchange:exchange()});
  c.input("合成測試文字"); await c.submit("chat-form");
  assert.equal(c.el("message").value, "合成測試文字");
  assert.equal(c.el("refresh-conversation").hidden, true);
  await c.submit("chat-form");
  const [first, second] = c.posts("/api/chat").map(call => JSON.parse(call.options.body));
  assert.equal(first.request_id, second.request_id);
});

test("a network read failure after commit also never restores the sent draft", async () => {
  const c = await client();
  c.queue("/api/chat", {exchange:exchange()});
  c.queue("/api/conversation", () => { throw new TypeError("synthetic network failure"); });
  c.input("合成測試文字"); await c.submit("chat-form");
  assert.equal(c.el("message").value, "");
  assert.ok(c.el("status").textContent.includes("訊息已送出"));
  assert.equal(c.posts("/api/chat").length, 1);
});
test("a malformed chat acknowledgment retains the retry ID and does not lock the composer", async () => {
  const c = await client(); c.queue("/api/chat", {}, {exchange:exchange()});
  c.input("合成測試文字"); await c.submit("chat-form");
  assert.equal(c.run("state.busy"), false);
  assert.equal(c.el("message").value, "合成測試文字");
  await c.submit("chat-form");
  const [first, second] = c.posts("/api/chat").map(call => JSON.parse(call.options.body));
  assert.equal(first.request_id, second.request_id);
});

test("duplicate submit and refresh clicks do not duplicate requests", async () => {
  const c = await client(), post = deferred(), read = deferred();
  c.queue("/api/chat", post.promise); c.queue("/api/conversation", {__error:true,error:"read failure"});
  c.input("合成測試文字"); const sending = c.submit("chat-form"); await c.submit("chat-form");
  assert.equal(c.posts("/api/chat").length, 1);
  post.resolve({exchange:exchange()}); await sending;
  c.queue("/api/conversation", read.promise);
  const refreshing = c.click("refresh-conversation");
  const before = c.calls.length; await c.click("refresh-conversation");
  assert.equal(c.calls.length, before);
  read.resolve({exchanges:[exchange()]}); await refreshing;
});

test("late chat and refresh failures do not overwrite another conversation's draft", async () => {
  const c = await client(), post = deferred();
  c.queue("/api/chat", post.promise); c.input("舊的一般對話");
  const sending = c.submit("chat-form"); await c.run("selectPhoto('p')"); c.input("照片的新草稿");
  post.resolve({exchange:exchange("general-saved")}); await sending;
  assert.equal(c.el("message").value, "照片的新草稿");
  assert.ok(!c.el("conversation").innerHTML.includes("general-saved"));
  c.queue("/api/photos/p/chat", {exchange:exchange("photo-saved")});
  const read = deferred(); c.queue("/api/photos/p", read.promise);
  const photoSending = c.submit("chat-form"); await tick(); await c.run("selectGeneral()"); c.input("新的日常草稿");
  read.resolve({__error:true,error:"late read failure"}); await photoSending;
  assert.equal(c.el("message").value, "新的日常草稿");
  assert.equal(c.el("refresh-conversation").hidden, true);
});
test("an old read failure cannot revive a warning after a newer successful navigation", async () => {
  const c = await client(), read = deferred(); c.queue("/api/chat", {exchange:exchange()});
  c.queue("/api/conversation", read.promise); c.input("合成測試文字"); const sending = c.submit("chat-form");
  await tick(); await c.run("selectPhoto('p')"); await c.run("selectGeneral()");
  read.resolve({__error:true,error:"obsolete read failure"}); await sending;
  c.input("目前草稿");
  assert.equal(c.run("state.refreshErrors.has('general')"), false);
  assert.equal(c.el("refresh-conversation").hidden, true);
});

const savedStory = {id:"story-one", title:"合成故事", content:"合成測試文字", turn_ids:["turn1"], created_at:"2026-10-15T10:00:00+08:00"};

const contactRow = (id = "a".repeat(32), extra = {}) => ({id, relation:"女兒", name:"合成名字", phone:"0912345678", dial:"0912345678", photo_url:"", ...extra});
const familyResult = (contacts = [contactRow()], remembered = []) => ({contacts, remembered});
async function openFamily(c, result = familyResult()) {
  c.queue("/api/contacts", result); await c.click("family-nav");
}
function contactInput(c, fields) {
  for (const [name, value] of Object.entries(fields)) c.el("contact-form").elements[name].value = value;
}

test("a late contact save keeps a newer dialog and its draft open", async () => {
  const c = await client(), post = deferred(); await openFamily(c);
  c.run("contactDialog(familyPage.contacts[0])");
  c.queue(`/api/contacts/${contactRow().id}`, post.promise); const saving = c.submit("contact-form");
  c.el("contact-dialog").close(); c.run("contactDialog()"); contactInput(c, {relation:"尚未儲存的新家人"});
  post.resolve({contact:contactRow()}); await saving;
  assert.equal(c.el("contact-dialog").open, true);
  assert.equal(c.el("contact-form").elements.relation.value, "尚未儲存的新家人");
});
test("an old family list cannot hide a contact that has just been saved", async () => {
  const c = await client(), read = deferred(); await openFamily(c, familyResult([]));
  c.queue("/api/contacts", read.promise); const loading = c.click("family-nav");
  c.run("contactDialog()"); contactInput(c, {relation:"女兒"});
  c.queue("/api/contacts", {contact:contactRow()}); await c.submit("contact-form");
  read.resolve(familyResult([])); await loading;
  assert.equal(c.run("familyPage.contacts.length"), 1);
  assert.match(c.el("contact-row").innerHTML, /女兒/);
});
test("deleting a memory refreshes the remembered-family list without leaving the page", async () => {
  const c = await client(), remembered = {id:1, content:"合成的家人記憶"};
  await openFamily(c, familyResult([], [remembered]));
  c.queue("/api/memories?offset=0", memoryResult([memoryRow(1,{type:"relationship",content:remembered.content})])); await c.click("family-memories");
  memoryAction(c, "delete"); c.queue("/api/memories/1", {committed:true});
  c.queue("/api/memories?offset=0", memoryResult([])); c.queue("/api/contacts", familyResult([]));
  await c.submit("memory-confirm-form");
  assert.equal(c.run("familyPage.remembered.length"), 0);
  assert.doesNotMatch(c.el("remembered-list").innerHTML, /合成的家人記憶/);
  assert.equal(c.run("state.mode"), "family");
});
const libraryGroup = (id, stories = [savedStory], photo = {}) => ({photo:{id, display_title:`合成照片 ${id}`, date_label:"", thumb_url:`/thumbs/${id}.jpg`, ...photo}, stories});
const library = (...groups) => ({groups, story_count:groups.reduce((total, group) => total + group.stories.length, 0), photo_count:groups.length, next_cursor:null, limit:20});
// A delegated click inside the story list: only `selector` matches.
const libraryClick = (c, selector, id) => c.el("library-list").listeners.get("click")({target:{closest:wanted => wanted === selector ? {dataset:{libraryPhoto:id}} : null}});
test("留下的故事 lists saved stories from every photo and marks its own nav", async () => {
  const c = await client(); c.run('state.photos=[{id:"first",story_count:1},{id:"second",story_count:2}]');
  c.queue("/api/stories", library(libraryGroup("second", [{...savedStory, id:"s2", title:"第二張的合成故事"}, savedStory]), libraryGroup("first")));
  await c.click("story-nav");
  assert.equal(c.run("state.mode"), "stories"); assert.equal(c.el("story-library").hidden, false);
  assert.equal(c.el("main-workspace").hidden, true); assert.equal(c.el("stories-heading").hidden, false);
  assert.equal(c.el("story-nav")["aria-pressed"], "true"); assert.equal(c.el("album-nav")["aria-pressed"], "false");
  const html = c.el("library-list").innerHTML;
  assert.ok(html.indexOf("合成照片 second") < html.indexOf("合成照片 first"), "the order the server gave is kept");
  assert.match(html, /第二張的合成故事/); assert.match(html, /data-library-photo="first"/);
  assert.equal(c.el("library-status").textContent, "共 3 段故事，來自 2 張照片。");
  assert.equal(c.calls.filter(call => call.options.method === "POST").length, 0);
});
test("看這張照片 opens that photo and brings its stories into view", async () => {
  const c = await client(); c.run('state.photos=[{id:"first",story_count:0},{id:"with-story",story_count:1}]');
  c.queue("/api/stories", library(libraryGroup("with-story"))); await c.click("story-nav");
  c.queue("/api/photos/with-story", {...detail("with-story"), stories:[savedStory]});
  await libraryClick(c, "[data-library-photo]", "with-story");
  assert.equal(c.run("state.mode"), "photo"); assert.equal(c.run("state.photoId"), "with-story");
  assert.match(c.el("stories").innerHTML, /合成故事/); assert.equal(c.el("stories-title").focusCount, 1);
  assert.equal(c.el("story-library").hidden, true);
});
test("an empty story list explains how to keep one without discarding the photo draft", async () => {
  const c = await client(); await c.run('state.photos=[{id:"empty",story_count:0}]; selectPhoto("empty")'); c.input("這張照片的未送出草稿");
  c.queue("/api/stories", library()); await c.click("story-nav");
  assert.match(c.el("library-list").innerHTML, /還沒有留下的故事/); assert.match(c.el("library-list").innerHTML, /勾選「留下這段」/);
  assert.equal(c.el("library-status").textContent, "");
  await libraryClick(c, "[data-library-album]"); assert.equal(c.run("state.mode"), "photo"); assert.equal(c.run("state.photoId"), null);
  await c.run('selectPhoto("empty")'); assert.equal(c.el("message").value, "這張照片的未送出草稿");
});
test("a 看這張照片 read failure keeps its error without focusing an empty panel", async () => {
  const c = await client(); c.run('state.photos=[{id:"story-photo",story_count:1}]');
  c.queue("/api/stories", library(libraryGroup("story-photo"))); await c.click("story-nav");
  c.queue("/api/photos/story-photo",{__error:true,error:"合成故事載入失敗"}); await libraryClick(c, "[data-library-photo]", "story-photo");
  assert.match(c.el("status").textContent,/合成故事載入失敗/); assert.equal(c.el("stories-title").focusCount || 0,0);
});
test("story-list read failures and malformed replies say so and keep what was shown", async () => {
  const fresh = await client(); fresh.queue("/api/stories", {__error:true,error:"合成讀取失敗"}); await fresh.click("story-nav");
  assert.match(fresh.el("library-list").innerHTML, /暫時讀不到留下的故事/);
  const c = await client(); c.queue("/api/stories", library(libraryGroup("first"))); await c.click("story-nav");
  c.queue("/api/stories", {__error:true,error:"合成讀取失敗"}); await c.click("story-nav");
  assert.match(c.el("library-list").innerHTML, /合成故事/); assert.match(c.el("library-status").textContent, /暫時無法更新/);
  for (const reply of [{groups:[{photo:{id:"x"}, stories:[savedStory]}], story_count:1}, {groups:[libraryGroup("y", [])], story_count:0}, {groups:[]}]) {
    c.queue("/api/stories", reply); await c.click("story-nav");
    assert.match(c.el("library-status").textContent, /暫時無法更新/); assert.match(c.el("library-list").innerHTML, /合成照片 first/);
  }
});
test("看這張照片 for a photo that is gone says so and reads nothing", async () => {
  const c = await client(); c.run('state.photos=[{id:"other",story_count:0}]');
  c.queue("/api/stories", library(libraryGroup("gone"))); await c.click("story-nav");
  const before = c.calls.length; await libraryClick(c, "[data-library-photo]", "gone");
  assert.equal(c.calls.length, before); assert.equal(c.run("state.photoId"), null);
  assert.match(c.el("status").textContent, /找不到這張照片/);
});
test("story-list text from the server stays text", async () => {
  const c = await client();
  c.queue("/api/stories", library(libraryGroup("x", [{...savedStory, title:'<img src=x onerror="alert(1)">', content:"<b>合成原話</b>"}], {display_title:"<script>t</script>"})));
  await c.click("story-nav");
  const html = c.el("library-list").innerHTML;
  assert.doesNotMatch(html, /<img src=x|<b>|<script>/); assert.match(html, /&lt;img src=x/); assert.match(html, /&lt;script&gt;/);
});
test("a late 看這張照片 response cannot focus or scroll the next conversation", async () => {
  const c = await client(), read = deferred(); c.run('state.photos=[{id:"story-photo",story_count:1}]');
  c.queue("/api/stories", library(libraryGroup("story-photo"))); await c.click("story-nav");
  c.queue("/api/photos/story-photo",read.promise); const opening = libraryClick(c, "[data-library-photo]", "story-photo"); await tick();
  await c.run("selectGeneral()"); c.input("新的聊天草稿");
  read.resolve({...detail("story-photo"),stories:[savedStory]}); await opening;
  assert.equal(c.run("state.mode"),"general"); assert.equal(c.el("message").value,"新的聊天草稿");
  assert.equal(c.el("stories-title").focusCount || 0,0); assert.equal(c.el("stories-title").scrollCount || 0,0);
});
test("a late story-list read cannot draw over a newer page", async () => {
  const c = await client(), read = deferred();
  c.queue("/api/stories", read.promise); const opening = c.click("story-nav"); await tick();
  await c.run("selectGeneral()"); read.resolve(library(libraryGroup("late"))); await opening;
  assert.equal(c.run("state.mode"),"general"); assert.equal(c.el("story-library").hidden,true);
  assert.doesNotMatch(c.el("library-list").innerHTML,/合成照片 late/);
});
test("an older story-list read finishing last cannot replace a newer list", async () => {
  const c = await client(), older = deferred();
  c.queue("/api/stories", older.promise, library(libraryGroup("newer"))); const first = c.click("story-nav"); await tick();
  await c.click("story-nav"); assert.match(c.el("library-list").innerHTML, /合成照片 newer/);
  older.resolve(library(libraryGroup("older"))); await first;
  assert.match(c.el("library-list").innerHTML, /合成照片 newer/); assert.doesNotMatch(c.el("library-list").innerHTML, /合成照片 older/);
  assert.equal(c.el("library-status").textContent, "共 1 段故事，來自 1 張照片。");
  // A later failed refresh keeps showing what was last read correctly.
  c.queue("/api/stories", {__error:true,error:"合成讀取失敗"}); await c.click("story-nav");
  assert.match(c.el("library-list").innerHTML, /合成照片 newer/); assert.doesNotMatch(c.el("library-list").innerHTML, /合成照片 older/);
});
test("a late 看這張照片 read does not focus behind a newly opened upload dialog", async () => {
  const c = await client(), read = deferred(); c.run('state.photos=[{id:"story-photo",story_count:1}]');
  c.queue("/api/stories", library(libraryGroup("story-photo"))); await c.click("story-nav");
  c.queue("/api/photos/story-photo",read.promise); const opening = libraryClick(c, "[data-library-photo]", "story-photo"); await tick(); c.run("photoDialog()");
  read.resolve({...detail("story-photo"),stories:[savedStory]}); await opening;
  assert.equal(c.el("photo-dialog").open,true); assert.equal(c.el("stories-title").focusCount || 0,0);
  assert.equal(c.el("stories-title").scrollCount || 0,0);
});
test("a failed old contact save is reported outside a newer dialog", async () => {
  const c = await client(), post = deferred(); await openFamily(c);
  c.run("contactDialog(familyPage.contacts[0])");
  c.queue(`/api/contacts/${contactRow().id}`, post.promise); const saving = c.submit("contact-form");
  assert.equal(c.el("contact-form").elements.relation.disabled, true);
  c.el("contact-dialog").close(); c.el("contact-dialog").listeners.get("close")();
  c.run("contactDialog()"); contactInput(c, {relation:"新的合成草稿"});
  assert.equal(c.el("contact-form").elements.relation.disabled, false);
  assert.equal(c.el("contact-submit").disabled, true);
  post.resolve({__error:true,error:"舊操作的合成錯誤"}); await saving;
  assert.equal(c.el("contact-dialog").open, true); assert.equal(c.el("contact-error").hidden, true);
  assert.equal(c.el("contact-form").elements.relation.value, "新的合成草稿");
  assert.equal(c.el("contact-submit").disabled, false);
  assert.match(c.el("contact-save-message").textContent, /舊操作的合成錯誤/);
});
for (const fails of [false, true]) {
  test(`a late contact deletion ${fails ? "failure" : "success"} preserves a newer dialog`, async () => {
    const c = await client(), post = deferred(); await openFamily(c);
    c.run("contactDialog(familyPage.contacts[0])");
    await c.click("contact-delete"); assert.equal(c.posts(`/api/contacts/${contactRow().id}/delete`).length, 0);
    c.queue(`/api/contacts/${contactRow().id}/delete`, post.promise); const deleting = c.click("contact-delete");
    c.el("contact-dialog").close(); c.run("contactDialog()"); contactInput(c, {relation:"刪除途中寫的新草稿"});
    post.resolve(fails ? {__error:true,error:"合成刪除失敗"} : {deleted:contactRow().id}); await deleting;
    assert.equal(c.el("contact-dialog").open, true); assert.equal(c.el("contact-error").hidden, true);
    assert.equal(c.el("contact-form").elements.relation.value, "刪除途中寫的新草稿");
    assert.equal(c.run("familyPage.contacts.length"), fails ? 1 : 0);
    assert.match(c.el("contact-save-message").textContent, fails ? /合成刪除失敗/ : /已刪除/);
  });
}
test("a family read started during a contact save cannot revert the committed cache", async () => {
  const c = await client(), post = deferred(), read = deferred(); await openFamily(c);
  c.run("contactDialog(familyPage.contacts[0])"); contactInput(c, {phone:"0987654321"});
  c.queue(`/api/contacts/${contactRow().id}`, post.promise); const saving = c.submit("contact-form");
  c.queue("/api/contacts", read.promise); const loading = c.run("loadFamily()");
  post.resolve({contact:contactRow(undefined,{phone:"0987654321",dial:"0987654321"})}); await saving;
  read.resolve(familyResult()); await loading;
  assert.equal(c.run("familyPage.contacts[0].phone"), "0987654321");
});
test("an older family error cannot replace a newer successful refresh", async () => {
  const c = await client(), read = deferred(); await openFamily(c);
  c.queue("/api/contacts", read.promise); const old = c.click("family-refresh");
  c.queue("/api/contacts", familyResult([contactRow(undefined,{name:"較新的合成名字"})])); await c.click("family-refresh");
  read.resolve({__error:true,error:"過期的合成讀取錯誤"}); await old;
  assert.equal(c.run("familyPage.failed"), false); assert.equal(c.el("family-status").textContent, "");
  assert.match(c.el("contact-panel").innerHTML, /較新的合成名字/);
});
test("family refresh is read-only, preserves the current selection and leaves the edit draft alone", async () => {
  const c = await client(), second = contactRow("b".repeat(32), {relation:"兒子"}); await openFamily(c, familyResult([contactRow(),second]));
  c.run(`familyPage.selected=${JSON.stringify(second.id)}; contactDialog(familyPage.contacts[1]);`); contactInput(c,{relation:"尚未儲存的稱呼"});
  c.queue("/api/contacts", familyResult([contactRow(),second])); await c.click("family-refresh");
  assert.equal(c.run("familyPage.selected"), second.id); assert.equal(c.el("contact-dialog").open, true);
  assert.equal(c.el("contact-form").elements.relation.value, "尚未儲存的稱呼");
  assert.equal(c.calls.filter(call => call.options.method === "POST").length, 0);
});
test("a contact commit after navigating away preserves the conversation draft and feedback", async () => {
  const c = await client(), post = deferred(); await openFamily(c); c.run("contactDialog()"); contactInput(c,{relation:"女兒"});
  c.queue("/api/contacts", post.promise); const saving = c.submit("contact-form");
  c.el("contact-dialog").close(); await c.run("selectGeneral()"); c.input("一般聊天的新草稿");
  post.resolve({contact:contactRow("b".repeat(32))}); await saving;
  assert.equal(c.run("state.mode"), "general"); assert.equal(c.el("message").value, "一般聊天的新草稿");
  assert.match(c.el("contact-save-message").textContent, /已加入/);
  const posts = c.posts("/api/contacts").length;
  c.queue("/api/contacts", familyResult([contactRow(),contactRow("b".repeat(32))])); await c.click("contact-refresh-result");
  assert.equal(c.run("state.mode"), "family"); assert.equal(c.posts("/api/contacts").length, posts);
});
test("a late contact commit does not steal a newer person selection", async () => {
  const c = await client(), post = deferred(), second = contactRow("b".repeat(32),{relation:"兒子"});
  await openFamily(c, familyResult([contactRow(),second])); c.run("contactDialog(familyPage.contacts[0])");
  c.queue(`/api/contacts/${contactRow().id}`, post.promise); const saving = c.submit("contact-form");
  c.el("contact-dialog").close();
  c.el("contact-row").listeners.get("click")({target:{closest:selector => selector === "[data-contact]" ? {dataset:{contact:second.id}} : null}});
  post.resolve({contact:contactRow()}); await saving; assert.equal(c.run("familyPage.selected"), second.id);
});
for (const malformed of [false,true]) {
  test(`unconfirmed contact ${malformed ? "acknowledgments" : "network failures"} keep the same retry ID`, async () => {
    const c = await client(); await openFamily(c, familyResult([])); c.run("contactDialog()"); contactInput(c,{relation:"女兒"});
    c.queue("/api/contacts", malformed ? {} : () => { throw new TypeError("合成連線中斷"); }, {contact:contactRow()});
    await c.submit("contact-form"); assert.equal(c.el("contact-dialog").open, true);
    assert.equal(c.el("contact-form").elements.relation.value,"女兒");
    await c.submit("contact-form");
    const [first,second] = c.posts("/api/contacts").map(call => JSON.parse(call.options.body)); assert.equal(first.request_id,second.request_id);
  });
}
test("a deliberate second contact addition has a new ID and duplicate submissions are guarded", async () => {
  const c = await client(), post = deferred(); await openFamily(c, familyResult([])); c.run("contactDialog()"); contactInput(c,{relation:"女兒"});
  c.queue("/api/contacts", post.promise); const first = c.submit("contact-form"); await c.submit("contact-form");
  assert.equal(c.posts("/api/contacts").length,1); post.resolve({contact:contactRow()}); await first;
  c.run("contactDialog()"); contactInput(c,{relation:"女兒"}); c.queue("/api/contacts", {contact:contactRow("b".repeat(32))}); await c.submit("contact-form");
  const [a,b] = c.posts("/api/contacts").map(call => JSON.parse(call.options.body)); assert.notEqual(a.request_id,b.request_id);
});
test("a failed family refresh after a memory deletion hides old evidence and never replays the write", async () => {
  const c = await client(), remembered = {id:1,content:"應被移除的合成記憶"}; await openFamily(c,familyResult([contactRow()],[remembered]));
  c.queue("/api/memories?offset=0", memoryResult()); await c.click("family-memories"); memoryAction(c,"delete");
  c.queue("/api/memories/1",{committed:true}); c.queue("/api/memories?offset=0",memoryResult([]));
  c.queue("/api/contacts",{__error:true,error:"合成更新失敗"}); await c.submit("memory-confirm-form");
  assert.equal(c.run("familyPage.remembered.length"),0); assert.doesNotMatch(c.el("remembered-list").innerHTML,/應被移除/);
  assert.match(c.el("remembered-list").innerHTML,/暫時無法更新/); assert.match(c.el("memory-save-message").textContent,/記憶已刪除/);
  assert.match(c.el("memory-save-message").textContent,/家人資料/);
  c.queue("/api/contacts",familyResult()); await c.click("family-refresh");
  assert.equal(c.run("familyPage.rememberedLoaded"),true); assert.equal(c.posts("/api/memories/1").length,1);
});
test("editing a family memory refreshes remembered text without altering typed contacts", async () => {
  const c = await client(); await openFamily(c,familyResult([contactRow()],[{id:1,content:"舊合成記憶"}]));
  c.queue("/api/memories?offset=0",memoryResult()); await c.click("family-memories"); memoryAction(c); memoryInput(c,"修正後的家人記憶");
  c.queue("/api/memories/1",{committed:true}); c.queue("/api/memories?offset=0",memoryResult());
  c.queue("/api/contacts",familyResult([contactRow()],[{id:1,content:"女兒修正後的家人記憶"}])); await c.submit("memory-confirm-form");
  assert.match(c.el("remembered-list").innerHTML,/修正後/); assert.equal(c.run("familyPage.contacts[0].phone"),contactRow().phone);
});
test("an old remembered-family read cannot resurrect a deleted memory", async () => {
  const c = await client(), read = deferred(), oldFamily = familyResult([contactRow()],[{id:1,content:"已刪除的舊證據"}]);
  await openFamily(c,oldFamily); c.queue("/api/contacts",read.promise); const loading = c.click("family-refresh");
  c.queue("/api/memories?offset=0",memoryResult()); await c.click("family-memories"); memoryAction(c,"delete");
  c.queue("/api/memories/1",{committed:true}); c.queue("/api/memories?offset=0",memoryResult([])); c.queue("/api/contacts",familyResult());
  await c.submit("memory-confirm-form"); read.resolve(oldFamily); await loading;
  assert.equal(c.run("familyPage.remembered.length"),0); assert.doesNotMatch(c.el("remembered-list").innerHTML,/已刪除的舊證據/);
});
test("memory refresh after navigation never brings the person back from chat", async () => {
  const c = await client(), read = deferred(); await openFamily(c);
  c.queue("/api/memories?offset=0",memoryResult()); await c.click("family-memories"); memoryAction(c,"delete");
  c.queue("/api/memories/1",{committed:true}); c.queue("/api/memories?offset=0",memoryResult([])); c.queue("/api/contacts",read.promise);
  const saving = c.submit("memory-confirm-form"); await tick(); await c.run("selectGeneral()"); c.input("保留這份聊天草稿");
  read.resolve(familyResult()); await saving;
  assert.equal(c.run("state.mode"),"general"); assert.equal(c.el("message").value,"保留這份聊天草稿");
});
test("independent family revisions keep a contact save and a remembered-memory update", async () => {
  const c = await client(), contactPost = deferred(), familyRead = deferred(); await openFamily(c);
  c.run("contactDialog(familyPage.contacts[0])"); contactInput(c,{phone:"0987654321"});
  c.queue(`/api/contacts/${contactRow().id}`,contactPost.promise); const contactSaving = c.submit("contact-form");
  c.el("contact-dialog").close();
  c.queue("/api/memories?offset=0",memoryResult()); await c.click("family-memories"); memoryAction(c);
  c.queue("/api/memories/1",{committed:true}); c.queue("/api/memories?offset=0",memoryResult()); c.queue("/api/contacts",familyRead.promise);
  const memorySaving = c.submit("memory-confirm-form"); await tick();
  contactPost.resolve({contact:contactRow(undefined,{phone:"0987654321",dial:"0987654321"})}); await contactSaving;
  familyRead.resolve(familyResult([contactRow()],[{id:1,content:"女兒新的合成記憶"}])); await memorySaving;
  assert.equal(c.run("familyPage.contacts[0].phone"),"0987654321"); assert.match(c.el("remembered-list").innerHTML,/新的合成記憶/);
});
test("an offscreen family-memory cache is invalidated and refreshed on the next visit", async () => {
  const c = await client(); await openFamily(c,familyResult([contactRow()],[{id:1,content:"舊的合成家人記憶"}]));
  await c.run("selectGeneral()"); await openMemory(c); memoryAction(c,"delete");
  c.queue("/api/memories/1",{committed:true}); c.queue("/api/memories?offset=0",memoryResult([]));
  const before = c.calls.filter(call => call.path === "/api/contacts").length; await c.submit("memory-confirm-form");
  assert.equal(c.calls.filter(call => call.path === "/api/contacts").length,before);
  assert.equal(c.run("familyPage.remembered.length"),0); assert.equal(c.run("familyPage.rememberedLoaded"),false);
  c.queue("/api/contacts",familyResult()); await c.click("family-nav");
  assert.doesNotMatch(c.el("remembered-list").innerHTML,/舊的合成家人記憶/); assert.equal(c.run("familyPage.rememberedLoaded"),true);
});
test("malformed family reads leave the known contacts intact and can be retried read-only", async () => {
  const c = await client(); await openFamily(c);
  c.queue("/api/contacts",{}); await c.click("family-refresh"); assert.equal(c.run("familyPage.failed"),true);
  assert.equal(c.run("familyPage.contacts[0].id"),contactRow().id);
  c.queue("/api/contacts",familyResult()); await c.click("family-refresh");
  assert.equal(c.run("familyPage.failed"),false); assert.equal(c.posts("/api/contacts").length,0);
});
test("a queued old contact close event cannot clear the new dialog preview", async () => {
  const c = await client(); await openFamily(c); c.run("contactDialog(familyPage.contacts[0])");
  c.el("contact-dialog").close(); c.run("contactDialog()");
  c.el("contact-preview").src="blob:synthetic-new-preview"; c.el("contact-preview").hidden=false;
  c.el("contact-dialog").listeners.get("close")();
  assert.equal(c.el("contact-preview").src,"blob:synthetic-new-preview"); assert.equal(c.el("contact-preview").hidden,false);
});
test("the family refresh and its status head the contact list, and the main card comes before the memories", () => {
  const heading = html.slice(html.indexOf('id="family-people"'), html.indexOf('id="contact-row"'));
  assert.match(heading,/id="family-refresh"/); assert.match(heading,/id="family-status"/);
  assert.ok(html.indexOf('id="family-people"') < html.indexOf('id="remembered-list"'));
});
test("remembered family memories follow the chosen contact by relation or name, and stay out of the contact list", async () => {
  const son = contactRow("b".repeat(32),{relation:"大兒子",name:"志明"});
  const c = await client(); await openFamily(c,familyResult([contactRow(),son],[{id:1,content:"女兒住台中"},{id:2,content:"兒子在高雄上班"},{id:3,content:"志明喜歡釣魚"}]));
  assert.match(c.el("remembered-list").innerHTML,/女兒住台中/); assert.doesNotMatch(c.el("remembered-list").innerHTML,/高雄|釣魚/);
  c.el("contact-row").listeners.get("click")({target:{closest:selector => selector === "[data-contact]" ? {dataset:{contact:son.id}} : null}});
  assert.match(c.el("remembered-list").innerHTML,/高雄/); assert.match(c.el("remembered-list").innerHTML,/釣魚/); assert.doesNotMatch(c.el("remembered-list").innerHTML,/台中/);
  assert.equal(c.el("remembered-summary").textContent,"與「大兒子」有關的 2 件事");
  assert.equal(c.run("familyPage.contacts.length"),2); assert.doesNotMatch(c.el("contact-row").innerHTML,/高雄|釣魚/);
});
test("with nothing remembered about the chosen person the memory line says so and cannot open; with memories it folds open on request", async () => {
  const c = await client(); await openFamily(c,familyResult([contactRow()],[{id:1,content:"孫女在讀國小"}]));
  assert.equal(c.el("remembered-summary").textContent,"目前還沒有與這位家人相關的記憶");
  assert.equal(c.el("remembered-toggle").disabled,true); assert.equal(c.el("remembered-body").hidden,true);
  c.queue("/api/contacts",familyResult([contactRow()],[{id:1,content:"女兒住台中"}])); await c.click("family-refresh");
  assert.equal(c.el("remembered-toggle").disabled,false); assert.equal(c.el("remembered-body").hidden,true, "Closed until asked");
  await c.click("remembered-toggle");
  assert.equal(c.el("remembered-body").hidden,false); assert.equal(c.el("remembered-toggle")["aria-expanded"],"true");
  assert.match(c.el("remembered-list").innerHTML,/女兒住台中/);
});

const healthRow = (id = 1, extra = {}) => ({id,memory_id:id,category:"sleep",label:"睡眠",content:`合成健康紀錄 ${id}`,source_text:`合成來源 ${id}`,state:"present",state_label:"提到",confidence:"high",observed_at:"2026-10-17T04:00:00Z",observed_at_display:"2026/10/17 12:00",...extra});
const healthResult = (entries = [healthRow()], extra = {}) => ({entries,total:entries.length,limit:50,next_cursor:null,as_of:"2026-10-17T04:30:00Z",filters:{from:"",to:"",category:""},category_label:"全部分類",...extra});
function healthRoute(filters = {}, cursor = "") {
  const query = Object.entries({from:"",to:"",category:"",...filters,cursor}).filter(([,value]) => value).map(([key,value]) => `${key}=${encodeURIComponent(value)}`).join("&");
  return `/api/health${query ? `?${query}` : ""}`;
}
async function openHealth(c,result = healthResult()) { c.queue("/api/health",result); await c.click("manage-health"); }
function healthInput(c,fields) {
  for (const [key,value] of Object.entries(fields)) { const input = c.el({from:"health-from",to:"health-to",category:"health-category"}[key]); input.value=value; input.listeners.get("input")(); }
}

test("complete health history opens read-only, escapes evidence and keeps the chat draft", async () => {
  const c = await client(); c.input("還沒送出的健康聊天草稿");
  await openHealth(c,healthResult([healthRow(1,{content:"<script>bad()</script>",source_text:"<img onerror=bad()>",state_label:"沒有"})]));
  assert.equal(c.el("health-dialog").open,true); assert.equal(c.el("message").value,"還沒送出的健康聊天草稿");
  assert.match(c.el("health-history-list").innerHTML,/&lt;script&gt;/); assert.match(c.el("health-history-list").innerHTML,/&lt;img/);
  assert.doesNotMatch(c.el("health-history-list").innerHTML,/<script>|<img onerror/);
  assert.match(c.el("health-history-list").innerHTML,/2026\/10\/17 12:00/); assert.match(c.el("health-history-list").innerHTML,/沒有/);
  assert.match(c.el("health-results-label").textContent,/全部日期/); assert.equal(c.calls.filter(call => call.options.method === "POST").length,0);
});
test("health date and category filters replace the results and retain their applied labels", async () => {
  const c = await client(), filters={from:"2026-10-01",to:"2026-10-17",category:"sleep"}; await openHealth(c);
  healthInput(c,filters); c.queue(healthRoute(filters),healthResult([healthRow(2)],{filters,category_label:"睡眠"})); await c.submit("health-form");
  assert.equal(c.run("healthPage.rows[0].id"),2); assert.match(c.el("health-results-label").textContent,/2026-10-01 至 2026-10-17・睡眠/);
  assert.doesNotMatch(c.el("health-history-status").textContent,/尚未套用/);
});
test("health pagination loads beyond fifty without duplicate IDs and guards double clicks", async () => {
  const c = await client(), read=deferred(); await openHealth(c,healthResult(Array.from({length:50},(_,i)=>healthRow(60-i)),{total:60,next_cursor:"next+page/="}));
  c.queue(healthRoute({},"next+page/="),read.promise); const paging=c.click("health-more"); await c.click("health-more");
  assert.equal(c.calls.filter(call=>call.path===healthRoute({},"next+page/=")).length,1);
  read.resolve(healthResult(Array.from({length:10},(_,i)=>healthRow(10-i)),{total:60})); await paging;
  assert.equal(c.run("healthPage.rows.length"),60); assert.equal(c.el("health-more").hidden,true);
});
test("unapplied health filters disable paging rather than silently mixing conditions", async () => {
  const c=await client(); await openHealth(c,healthResult([healthRow()],{total:3,next_cursor:"older"}));
  healthInput(c,{category:"mobility"}); assert.equal(c.el("health-more").disabled,true);
  const count=c.calls.length; await c.click("health-more"); assert.equal(c.calls.length,count);
  assert.match(c.el("health-history-status").textContent,/尚未套用/); assert.match(c.el("health-results-label").textContent,/全部分類/);
});
test("a new health query ignores an older read and clearing filters ignores late paging", async () => {
  const c=await client(), old=deferred(), page=deferred(); c.queue("/api/health",old.promise); const opening=c.click("manage-health");
  healthInput(c,{category:"sleep"}); c.queue(healthRoute({category:"sleep"}),healthResult([healthRow(2)],{filters:{from:"",to:"",category:"sleep"},category_label:"睡眠",next_cursor:"older",total:3})); await c.submit("health-form");
  old.resolve(healthResult([healthRow(1)])); await opening; assert.equal(c.run("healthPage.rows[0].id"),2);
  c.queue(healthRoute({category:"sleep"},"older"),page.promise); const paging=c.click("health-more");
  c.queue("/api/health",healthResult([healthRow(3)])); await c.click("health-clear");
  page.resolve(healthResult([healthRow(4)],{filters:{from:"",to:"",category:"sleep"},category_label:"睡眠"})); await paging;
  assert.equal(c.run("healthPage.rows.length"),1); assert.equal(c.run("healthPage.rows[0].id"),3);
  assert.equal(c.el("health-category").value,"");
});
test("closing and reopening health history ignores a late response from the old dialog", async () => {
  const c=await client(), read=deferred(); c.queue("/api/health",read.promise); const opening=c.click("manage-health");
  c.el("health-dialog").close(); c.el("health-dialog").listeners.get("close")();
  c.queue("/api/health",healthResult([healthRow(2)])); await c.click("manage-health");
  read.resolve(healthResult([healthRow(1)])); await opening; assert.equal(c.run("healthPage.rows[0].id"),2);
});
test("reversed health dates reject the query and invalidate an older pending request", async () => {
  const c=await client(), read=deferred(); c.queue("/api/health",read.promise); const opening=c.click("manage-health");
  healthInput(c,{from:"2026-10-17",to:"2026-10-01"}); const before=c.calls.length; await c.submit("health-form");
  assert.equal(c.calls.length,before); read.resolve(healthResult()); await opening;
  assert.match(c.el("health-history-status").textContent,/開始日期不能晚於/); assert.equal(c.run("healthPage.loading"),false);
});
test("a failed first health read is not a false empty history and can retry read-only", async () => {
  const c=await client(); await openHealth(c,{__error:true,error:"合成健康讀取失敗"});
  assert.match(c.el("health-history-status").textContent,/合成健康讀取失敗/); assert.doesNotMatch(c.el("health-history-list").innerHTML,/沒有已保存/);
  c.queue("/api/health",healthResult([])); await c.click("health-refresh"); assert.match(c.el("health-history-list").innerHTML,/沒有已保存/);
  assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
});
test("failed health paging retains its cursor and rows for a read-only retry", async () => {
  const c=await client(); await openHealth(c,healthResult([healthRow()],{total:2,next_cursor:"next"}));
  c.queue(healthRoute({},"next"),{__error:true,error:"合成下一頁失敗"},healthResult([healthRow(2)],{total:2}));
  await c.click("health-more"); assert.equal(c.run("healthPage.rows.length"),1); assert.equal(c.run("healthPage.cursor"),"next");
  assert.equal(c.el("health-more").disabled,false); await c.click("health-more"); assert.equal(c.run("healthPage.rows.length"),2);
});
test("a failed new health filter retains old results and does not claim the new conditions applied", async () => {
  const c=await client(); await openHealth(c); healthInput(c,{category:"sleep"});
  c.queue(healthRoute({category:"sleep"}),{__error:true,error:"合成查詢失敗"}); await c.submit("health-form");
  assert.equal(c.run("healthPage.rows.length"),1); assert.equal(c.run("healthPage.filters.category"),"");
  assert.equal(c.el("health-category").value,"sleep"); assert.match(c.el("health-results-label").textContent,/全部分類/);
  assert.match(c.el("health-history-status").textContent,/上次成功讀取/);
});
for (const malformed of [{},healthResult([healthRow()],{next_cursor:5}),healthResult([],{next_cursor:"again"})]) {
  test("malformed health pages release loading state and retain the previous data", async () => {
    const c=await client(); await openHealth(c); c.queue("/api/health",malformed); await c.click("health-refresh");
    assert.equal(c.run("healthPage.loading"),false); assert.equal(c.run("healthPage.rows.length"),1);
    assert.match(c.el("health-history-status").textContent,/回應不完整/);
  });
}
test("a memory deletion refreshes an open health history and never replays the deletion", async () => {
  const c=await client(); await openHealth(c); c.queue("/api/memories?offset=0",memoryResult()); await c.click("health-memories"); memoryAction(c,"delete");
  c.queue("/api/memories/1",{committed:true}); c.queue("/api/memories?offset=0",memoryResult([])); c.queue("/api/health",healthResult([])); await c.submit("memory-confirm-form");
  assert.equal(c.run("healthPage.rows.length"),0); assert.equal(c.el("health-dialog").open,true);
  assert.match(c.el("memory-save-message").textContent,/記憶已刪除/); assert.equal(c.posts("/api/memories/1").length,1);
});
test("a failed health refresh after a memory commit hides old evidence but retains success", async () => {
  const c=await client(); await openHealth(c); c.queue("/api/memories?offset=0",memoryResult()); await c.click("health-memories"); memoryAction(c);
  c.queue("/api/memories/1",{committed:true}); c.queue("/api/memories?offset=0",memoryResult()); c.queue("/api/health",{__error:true,error:"合成健康同步失敗"}); await c.submit("memory-confirm-form");
  assert.equal(c.run("healthPage.rows.length"),0); assert.doesNotMatch(c.el("health-history-list").innerHTML,/合成健康紀錄 1/);
  assert.match(c.el("memory-save-message").textContent,/修正已儲存/); assert.match(c.el("memory-save-message").textContent,/健康紀錄/);
  c.queue("/api/health",healthResult([])); await c.click("health-refresh"); assert.equal(c.posts("/api/memories/1").length,1);
});
test("an old health read cannot restore evidence after a memory deletion", async () => {
  const c=await client(), read=deferred(); await openHealth(c); c.queue("/api/health",read.promise); const reading=c.click("health-refresh");
  c.queue("/api/memories?offset=0",memoryResult()); await c.click("health-memories"); memoryAction(c,"delete");
  c.queue("/api/memories/1",{committed:true}); c.queue("/api/memories?offset=0",memoryResult([])); c.queue("/api/health",healthResult([])); await c.submit("memory-confirm-form");
  read.resolve(healthResult()); await reading; assert.equal(c.run("healthPage.rows.length"),0);
});
test("a closed health cache is invalidated on uncertain memory writes without showing stale evidence", async () => {
  const c=await client(); await openHealth(c); c.el("health-dialog").close(); c.el("health-dialog").listeners.get("close")();
  await openMemory(c); memoryAction(c,"delete"); c.queue("/api/memories/1",()=>{throw new TypeError("合成未知寫入結果")}); await c.submit("memory-confirm-form");
  assert.equal(c.run("healthPage.rows.length"),0); assert.equal(c.run("healthPage.loaded"),false);
  assert.match(c.el("memory-save-message").textContent,/尚未確認/);
});
test("home health totals use full-window topics, not the preview or a symptom count", async () => {
  const c=await client(); c.run('state.today={health_days:14,health_count:15,health:Array.from({length:6},()=>({label:"行動",content:"合成紀錄"})),health_topics:[{category:"sleep",label:"睡眠",count:9},{category:"mobility",label:"行動",count:6}],reminders:[]}; renderHome()');
  assert.match(c.el("health-summary").innerHTML,/<strong>睡眠<\/strong> 9 次/);
  assert.match(c.el("health-summary").innerHTML,/不代表症狀發生次數/); assert.match(c.el("health-summary").innerHTML,/只摘要最近一次關心/);
  c.run("delete state.today.health_topics; renderHome()"); assert.doesNotMatch(c.el("health-summary").innerHTML,/多次提到/);
});
test("home health keeps one real record and its medical limit while moving statistics into the health dialog",async()=>{
  const c=await client({stayHome:true});
  c.run('state.today={health_days:14,health_count:1,health:[{label:"睡眠",content:"合成紀錄",day:"今天",state:"已好轉"}],reminders:[]}; renderHome()');
  assert.equal(c.el("health-window").textContent,"近 14 天的聊天紀錄");
  assert.equal(c.el("health-summary-details").hidden,false);
  assert.match(c.el("health-summary").innerHTML,/「沒有」「已好轉」與「已安排」/);
  const card=html.slice(html.indexOf('id="health-card"'),html.indexOf('<section id="family"'));
  assert.doesNotMatch(card,/id="health-summary-details"|id="health-count"/);
  assert.match(card,/<p class="card-note">聊天紀錄，不是醫療判斷。<\/p>/);
  const dialog=html.slice(html.indexOf('<dialog id="health-dialog"'),html.indexOf('<dialog id="memory-dialog"'));
  assert.match(dialog,/<details id="health-summary-details"[^>]*>\s*<summary>首頁摘要的資料範圍<\/summary>/);
  assert.doesNotMatch(dialog,/<details[^>]*\sopen\b/);
  assert.match(card,/<button id="talk-health" class="text-button summary-secondary"/);
  assert.match(card,/<details id="home-health-preview" open><summary id="health-latest-title"/);
  assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
});
test("home hides an empty health explanation and never exposes an invalid day count",async()=>{
  const c=await client();
  c.run('state.today={health_days:14,health_count:0,health:[],reminders:[]}; renderHome()');
  assert.equal(c.el("health-summary-details").hidden,true); assert.equal(c.el("health-summary").innerHTML,"");
  assert.equal(c.el("health-latest-title").textContent,"關懷紀錄");
  assert.match(c.el("health-list").innerHTML,/目前還沒有關懷紀錄。/);
  c.run('state.today={health_days:"<img>",health_count:1,health:[],reminders:[]}; renderHome()');
  assert.equal(c.el("health-window").textContent,"從聊天中整理的紀錄");
  assert.doesNotMatch(c.el("health-summary").innerHTML,/<img>|undefined|近 null/);
  c.run("state.today=null; renderHome()");
  assert.equal(c.el("health-window").hidden,true); assert.equal(c.el("health-summary-details").hidden,true);
  assert.equal(c.el("health-latest-title").textContent,"關懷紀錄待更新");
});
for (const state of ["提到","沒有","已好轉","不確定","已安排","<img onerror=bad()>"]) {
  test(`latest home health preserves the exact recorded state and older data (${state})`,async()=>{
    const c=await client();
    c.run(`state.today={health_days:14,health_count:2,health:[{day:"10月21日",content:"<b>真實原話測試</b>",state:${JSON.stringify(state)}},{day:"10月20日",content:"不該出現在首頁的較早原話",state:"提到"}],reminders:[]}; window.beforeHomeRender=JSON.stringify(state.today); renderHome()`);
    const text=c.el("health-list").innerHTML;
    assert.match(text,/10月21日，您曾提到/); assert.match(text,/&lt;b&gt;真實原話測試&lt;\/b&gt;/);
    assert.doesNotMatch(text,/不該出現在首頁|<b>|<img/);
    if(state!=="提到") {assert.ok(text.includes(state.startsWith("<")?"&lt;img onerror=bad()&gt;":state)); assert.ok(text.indexOf("health-record-state")<text.indexOf("health-text"),"A recorded absence or resolution must be visible before the quoted text");}
    assert.equal(c.run("JSON.stringify(state.today)===window.beforeHomeRender"),true,"Rendering must not replace or edit the source records");
  });
}
test("home reminder statuses reflect real schedule and completion without editing records",async()=>{
  const c=await client();
  c.run(`window.testNow=Date.now(); state.today={today_reminders:2,health:[],reminders:[
    {id:1,title:"待完成的真實項目",time:"08:00",day:"今天",status:"active",remind_at:new Date(window.testNow-10000).toISOString()},
    {id:2,title:"即將到期的真實項目",time:"09:10",day:"今天",status:"active",remind_at:new Date(window.testNow+600000).toISOString()},
    {id:3,title:"完成的真實項目",time:"08:30",day:"今天",status:"completed",remind_at:new Date(window.testNow-5000).toISOString()},
    {id:4,title:"超過預覽上限",status:"active"}]}; window.testBefore=JSON.stringify(state.today); renderHome()`);
  const list=c.el("reminder-list").innerHTML;
  for(const label of ["待完成","即將到期","已完成"]) assert.ok(list.includes(label));
  assert.equal([...list.matchAll(/class="reminder-item(?: [^"]*)?"/g)].length,3); assert.doesNotMatch(list,/超過預覽上限/);
  assert.equal(c.run("JSON.stringify(state.today)===window.testBefore"),true);
  c.run(`state.today.reminders=[{id:1,title:"已取消",status:"cancelled"},{id:2,title:"較晚",status:"active",remind_at:new Date(window.testNow+7200000).toISOString()},{id:3,title:"待核對",status:"deferred",state_label:"待核對"}]; renderHome()`);
  assert.doesNotMatch(c.el("reminder-list").innerHTML,/已取消|即將到期|已完成/);
  assert.match(c.el("reminder-list").innerHTML,/較晚|待核對/);
  assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
});
test("zero reminders means today, not the entire future window",async()=>{
  const c=await client();
  c.run('state.today={today_reminders:0,health:[],health_count:0,reminders:[{id:1,title:"未來安排仍要保留",day:"明天",time:"10:00",remind_at:"2999-01-01T10:00:00+08:00",status:"active",can_complete:true}]}; renderHome()');
  assert.equal(c.el("reminder-summary").textContent,"今天沒有待完成的提醒");
  assert.match(c.el("reminder-list").innerHTML,/未來安排仍要保留/);
  assert.doesNotMatch(c.el("reminder-list").innerHTML,/一週沒有|沒有提醒/);
  c.run("state.today.reminders=[]; renderHome()");
  assert.match(c.el("reminder-list").innerHTML,/可以安心享受自己的時間/);
  c.run("state.today=null; renderHome()");
  assert.match(c.el("reminder-summary").textContent,/正在確認/);
  assert.doesNotMatch(c.el("reminder-list").innerHTML,/安心安排|沒有提醒/);
});
test("device details move to settings while home keeps real functional entry points",()=>{
  const home=html.slice(html.indexOf('<section id="home"'),html.indexOf('<section id="family"'));
  const setup=html.slice(html.indexOf('<dialog id="setup-dialog"'));
  assert.doesNotMatch(home,/id="reminder-notice"|id="health-count"|id="health-summary-details"|macOS|近 14 天共/);
  assert.match(setup,/id="reminder-notice"/);
  for(const id of ["manage-reminders","manage-health","talk-health","home-album"]) assert.ok(home.includes(`id="${id}"`));
  assert.equal([...home.matchAll(/class="summary-actions"/g)].length,3);
  assert.equal([...home.matchAll(/class="home-card-body"/g)].length,3);
  assert.doesNotMatch(home,/class="ribbon"|class="orb-halo"|sparkles.svg/);
});
for (const total of [0,1,2,3]) {
  test(`home features one photo and keeps its other previews separate (${total} photos)`,async()=>{
    const c=await client();
    c.run(`state.today={health_count:0,health:[],reminders:[],photo_count:${total},recent_photos:Array.from({length:${total}},(_,i)=>({title:'合成照片 <'+i+'>',thumb_url:'/synthetic-'+i+'.jpg'}))}; renderHome()`);
    const previews=c.el("home-photos").innerHTML;
    assert.equal([...previews.matchAll(/<figure>/g)].length,Math.max(0,total-1));
    assert.equal([...previews.matchAll(/<figcaption>/g)].length,Math.max(0,total-1));
    assert.equal(c.el("album-count").innerHTML,total?`已收藏 ${total} 張照片，隨時可以打開看看。`:"把珍貴時光留在這裡");
    assert.equal(c.el("hero-memory-photo").hidden,!total);
    assert.equal(c.el("hero-memory-empty").hidden,Boolean(total));
    if (total) {
      assert.equal(c.el("hero-memory-image").getAttribute("src"),"/synthetic-0.jpg");
      assert.equal(c.el("hero-memory-caption").textContent,"合成照片 <0>");
      assert.doesNotMatch(previews,/synthetic-0|合成照片 &lt;0&gt;/);
      if(total>1) assert.match(previews,/合成照片 &lt;1&gt;/);
      else assert.equal(previews,"");
    } else {
      assert.equal(c.el("hero-memory-image").getAttribute("src"),null);
      assert.equal(c.el("hero-memory-message").textContent,"珍貴的回憶，可以從一張照片開始");
      assert.equal(c.el("home-album").textContent,"加入第一張照片");
      assert.equal(previews,"");
    }
    assert.equal(c.el("home-photos").hidden,total<2);
    assert.doesNotMatch(previews,/合成照片 <[0-9]>/);
  });
}
for(const title of ["IMG_1234", "DSC00123.JPG", "20261024160000", "178914257731207_P30769521", "RECEIVED_1234", "abcdef0123456789abcdef0123456789", "Screenshot 2026-10-24.png", "截圖 2026-10-24", ""]) {
  test(`featured caption never exposes a camera filename or guesses a story: ${title}`,async()=>{
    const c=await client();
    c.run(`state.today={photo_count:1,recent_photos:[{title:${JSON.stringify(title)},thumb_url:"/synthetic-title.jpg"}]}; renderHome()`);
    assert.equal(c.el("hero-memory-caption").textContent,"收藏的回憶照片");
    assert.equal(c.run("state.today.recent_photos[0].title"),title);
    assert.equal(c.el("hero-memory-image").alt,"收藏的回憶照片");
  });
}
test("featured memory reuses existing display metadata only for the same saved title and orientation",async()=>{
  const c=await client();
  c.run('state.photos=[{id:"a",title:"IMG_1234",thumb_url:"/a-thumb.jpg",display_title:"2000 年的回憶",display_url:"/a-display.jpg",date_label:"2000 年 5 月 1 日"}]; state.today={photo_count:1,recent_photos:[{id:"a",title:"IMG_1234",thumb_url:"/a-thumb.jpg"}]}; renderHome()');
  assert.equal(c.el("hero-memory-caption").textContent,"2000 年的回憶");
  assert.equal(c.el("hero-memory-image").getAttribute("src"),"/a-display.jpg");
  assert.equal(c.el("hero-memory-date").textContent,"2000 年 5 月 1 日"); assert.equal(c.el("hero-memory-date").hidden,false);
  c.run('state.today.recent_photos[0].title="新核對的標題"; renderHome()');
  assert.equal(c.el("hero-memory-caption").textContent,"新核對的標題");
  assert.equal(c.el("hero-memory-image").getAttribute("src"),"/a-thumb.jpg");
  assert.equal(c.el("hero-memory-date").textContent,""); assert.equal(c.el("hero-memory-date").hidden,true);
  c.run('state.today.recent_photos[0]={id:"a",title:"IMG_1234",thumb_url:"/a-thumb.jpg?v=90"}; renderHome()');
  assert.equal(c.el("hero-memory-image").getAttribute("src"),"/a-thumb.jpg?v=90");
  assert.equal(c.el("hero-memory-caption").textContent,"收藏的回憶照片");
});
test("all home photo captions use saved display names and dates without exposing filenames or guessing missing dates",async()=>{
  const c=await client();
  c.run('state.photos=[{id:"a",title:"IMG_1234.JPG",thumb_url:"/a.jpg",display_title:"收藏的相片",date_label:"1998 年 6 月 1 日"},{id:"b",title:"LINE_178914257731207",thumb_url:"/b.jpg",display_title:"學生時代的回憶",date_label:"學生時代"},{id:"c",title:"20261024160000",thumb_url:"/c.jpg"}]; state.today={photo_count:3,recent_photos:state.photos.map(({id,title,thumb_url})=>({id,title,thumb_url}))}; window.beforePhotos=JSON.stringify(state.photos); renderHome()');
  assert.equal(c.el("hero-memory-date").textContent,"1998 年 6 月 1 日");
  assert.match(c.el("home-photos").innerHTML,/學生時代的回憶/);
  assert.match(c.el("home-photos").innerHTML,/<span class="memory-photo-date">學生時代<\/span>/);
  assert.match(c.el("home-photos").innerHTML,/收藏的回憶照片/);
  assert.doesNotMatch(c.el("home-photos").innerHTML,/LINE_|20261024160000|日期不詳|1998 年/);
  assert.equal(c.run("JSON.stringify(state.photos)===window.beforePhotos"),true);
  assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
});
for(const date of ["178914257731207_P30769521","20261024160000","2026-10-24T01:00:00Z","abcdefabcdefabcdefabcdefabcdefab"]) {
  test(`photo metadata omits a machine timestamp or ID instead of inventing a date: ${date}`,async()=>{
    const c=await client();
    assert.equal(c.run(`homeMemoryDate({date_label:${JSON.stringify(date)}})`),"");
  });
}
test("photo metadata markup remains escaped and absent dates leave no placeholder row",async()=>{
  const c=await client();
  c.run('state.today={photo_count:3,recent_photos:[{title:"主卡",thumb_url:"/a.jpg"},{title:"<script>原標題</script>",thumb_url:"/b.jpg",date_label:"<img>年代"},{title:"沒有日期",thumb_url:"/c.jpg"}]}; renderHome()');
  const previews=c.el("home-photos").innerHTML;
  assert.match(previews,/&lt;script&gt;原標題&lt;\/script&gt;/); assert.match(previews,/&lt;img&gt;年代/);
  assert.doesNotMatch(previews,/<script>|<img>年代/);
  assert.equal([...previews.matchAll(/class="memory-photo-date"/g)].length,1);
  c.run("state.today={photo_count:0,recent_photos:[]}; renderHome()");
  assert.equal(c.el("hero-memory-date").textContent,""); assert.equal(c.el("hero-memory-date").hidden,true);
});
test("home refinement keeps the existing summary layout and avoids clipping photo labels",()=>{
  assert.match(html,/無論今天的心情、想起的回憶，或是生活中的大小事，我都在這裡陪您聊聊。/);
  assert.match(html,/<h2 id="health-title">健康關懷<\/h2>/);
  const homeStyles=styles.slice(styles.indexOf("/* Elder homepage:"));
  const photoStyles=homeStyles.split("\n").filter(line=>/^\.(?:hero-memory figcaption|home \.home-photos figcaption|home \.memory-photo-)/.test(line)).join("\n");
  assert.doesNotMatch(photoStyles,/-webkit-line-clamp|white-space:nowrap|text-overflow:ellipsis/);
  assert.match(homeStyles,/\.home \.home-photos img\s*\{[^}]*aspect-ratio:4 \/ 3[^}]*object-fit:contain/);
  assert.match(homeStyles,/\.hero-memory-frame\s*\{[^}]*aspect-ratio:16 \/ 9/);
  assert.match(html,/<span class="family-greeting-sender"><\/span><span class="family-greeting-duration"><\/span>/);
  assert.match(html,/<p class="family-greeting-status" role="status" hidden><\/p>/);
});
test("featured image failures keep an honest fallback until a new photo or successful load",async()=>{
  const c=await client();
  c.run('state.today={photo_count:2,recent_photos:[{id:"a",title:"合成回憶",thumb_url:"/a.jpg"},{id:"a",title:"重複項",thumb_url:"/a.jpg"},{id:"b",title:"另一張",thumb_url:"/b.jpg"}]}; renderHome()');
  assert.equal([...c.el("home-photos").innerHTML.matchAll(/<figure>/g)].length,1);
  c.el("hero-memory-image").listeners.get("error")();
  assert.equal(c.el("hero-memory-image").hidden,true); assert.equal(c.el("hero-memory-image-error").hidden,false);
  c.run("renderHome()"); assert.equal(c.el("hero-memory-image-error").hidden,false);
  c.run('state.today.recent_photos=[{id:"b",title:"新照片",thumb_url:"/b.jpg"}]; renderHome()');
  assert.equal(c.el("hero-memory-image").hidden,false); assert.equal(c.el("hero-memory-image-error").hidden,true);
  c.el("hero-memory-image").listeners.get("load")(); assert.equal(c.el("hero-memory-image-error").hidden,true);
  c.run("state.today={photo_count:0,recent_photos:[]}; renderHome()");
  assert.equal(c.el("hero-memory-image").getAttribute("src"),null);
  assert.equal(c.el("hero-memory-photo").hidden,true);
});
test("featured memory preserves loading and error states rather than claiming no family photos",async()=>{
  const c=await client();
  c.run("state.today=null; homeOverviewFailed=false; renderHome()");
  assert.match(c.el("hero-memory-message").textContent,/正在整理/);
  c.run("homeOverviewFailed=true; renderHome()");
  assert.match(c.el("hero-memory-message").textContent,/暫時無法載入/);
  assert.doesNotMatch(c.el("hero-memory-message").textContent,/一張照片開始/);
  assert.equal(c.el("home-album").textContent,"看看更多回憶");
});
test("featured memory uses the existing album route and does not record, submit or play audio",async()=>{
  const c=await client({stayHome:true}); await c.click("home-album");
  assert.equal(c.run("state.mode"),"photo"); assert.equal(c.el("album").hidden,false); assert.equal(c.el("photo-dialog").open,true);
  assert.equal(c.microphoneOpens(),0); assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0);
});
test("the compact photo footer preserves its existing album action without submitting or playing",async()=>{
  const c=await client({stayHome:true});
  c.run('state.today={photo_count:1,recent_photos:[{id:"a",title:"收藏的照片",thumb_url:"/synthetic.jpg"}]}; renderHome()');
  assert.equal(c.el("hero-memory-photo").hidden,false); assert.equal(c.el("hero-memory-empty").hidden,true);
  await c.click("home-album");
  assert.equal(c.run("state.mode"),"photo"); assert.equal(c.el("album").hidden,false);
  assert.equal(c.calls.filter(call=>call.options.method==="POST").length,0); assert.equal(c.microphoneOpens(),0);
});
test("both photo actions follow real service availability without creating an extra route",async()=>{
  const c=await client({stayHome:true,bootstrap:{__error:true,__status:503,error:"synthetic"}});
  for(const id of ["home-album","home-recent-album"]) assert.equal(c.el(id).disabled,true);
  c.queue("/api/bootstrap",restarted()); await c.click("reconnect");
  for(const id of ["home-album","home-recent-album"]) assert.equal(c.el(id).disabled,false);
  assert.doesNotMatch(html,/id="hero-memory-open"|id="hero-memory-empty-open"/);
  assert.match(html,/id="home-photo-previews"[\s\S]*?id="home-recent-album"/);
});
test("family greeting is an inert template, not a fake playback feature or synthesized AI reply",()=>{
  const hero=html.slice(html.indexOf('<section class="hero"'),html.indexOf('<section id="health-card"'));
  const memoryStart=html.indexOf('<section id="recent-memory-card"');
  const memories=html.slice(memoryStart,html.indexOf('</aside>',memoryStart));
  assert.match(memories,/<template id="family-greeting-template">[\s\S]*?<audio controls preload="none" aria-label="聽聽家人的留言"><\/audio>[\s\S]*?<\/template>/);
  assert.doesNotMatch(memories.replace(/<template[\s\S]*?<\/template>/g,""),/<audio|播放|聽聽家人的留言/);
  assert.doesNotMatch(hero,/<audio|<template|hero-memory-image|autoplay|room-light|hero-detail/);
  assert.match(hero,/id="home-voice-entry"[^>]*aria-label="進入語音聊天，不會立即錄音"/);
  assert.match(hero,/id="home-voice-icon"[^>]*src="\/icons\/wave-sine.svg"/);
  assert.match(hero,/想說什麼，都可以慢慢聊/);
});
test("health filter labels and modal descriptions reference real controls", () => {
  for (const id of ["health-from","health-to","health-category"]) assert.match(html,new RegExp(`for="${id}"`));
  assert.match(html,/<dialog id="health-dialog"[^>]*aria-labelledby="health-dialog-title"[^>]*aria-describedby="health-description"/);
  assert.match(styles,/\.health-history-actions\s*\{[^}]*flex-wrap:wrap/);
});
test("health pages reject a changed snapshot rather than mixing two queries", async () => {
  const c=await client(); await openHealth(c,healthResult([healthRow()],{total:2,next_cursor:"next"}));
  c.queue(healthRoute({},"next"),healthResult([healthRow(2)],{total:2,as_of:"2026-10-17T05:00:00Z"})); await c.click("health-more");
  assert.equal(c.run("healthPage.rows.length"),1); assert.match(c.el("health-history-status").textContent,/回應不完整/);
});

const memoryRow = (id = 1, extra = {}) => ({id, type:"fact", status:"active", sensitive:"none", content:`合成記憶 ${id}`, first_source_text:`合成原話 ${id}`, source_text:"後來更新的證據", updated_at:`2026-10-16T00:00:${String(id % 60).padStart(2,"0")}+00:00`, expires_at:null, ...extra});
const memoryResult = (entries = [memoryRow()], extra = {}) => ({entries, total:entries.length, offset:0, limit:50, enabled:true, pending_count:0, processing:false, recovery_deferred:false, ...extra});
// Memory management opens from 「VoCare 記得的事」 in the 美好回憶 card (a delegated click on the summary row).
const openMemoriesFromHome = c => c.el("stat-row").listeners.get("click")({target:{closest:() => ({dataset:{goto:"memories"}})}});
async function openMemory(c, result = memoryResult()) {
  c.queue("/api/memories?offset=0", result); await openMemoriesFromHome(c);
}
function memoryAction(c, operation = "edit", id = 1) {
  return c.el("memory-list").listeners.get("click")({target:{closest:() => ({dataset:{memoryOperation:operation, memoryId:String(id)}})}});
}
function memoryInput(c, text) {
  c.el("memory-content").value = text; c.el("memory-content").listeners.get("input")();
}

test("memory management is read-only until an explicit confirmation and preserves the chat draft", async () => {
  const c = await client(); c.input("尚未送出的聊天草稿"); await openMemory(c);
  assert.equal(c.el("memory-dialog").open, true);
  assert.match(c.el("memory-lines").innerHTML, /data-goto="memories"/);
  assert.equal(c.el("message").value, "尚未送出的聊天草稿");
  memoryAction(c); assert.equal(c.el("memory-confirm-dialog").open, true);
  assert.equal(c.calls.filter(call => call.options.method === "POST").length, 0);
  assert.match(c.el("memory-confirm-text").textContent, /所有尚未完成/);
  assert.match(c.el("memory-confirm-text").textContent, /健康近況/);
  assert.match(c.el("memory-confirm-text").textContent, /提醒排程仍保留/);
});
test("memory content, original evidence and metadata are escaped with expiry and sensitive labels", async () => {
  const c = await client();
  await openMemory(c, memoryResult([memoryRow(1, {content:"<script>bad()</script>", first_source_text:"<img onerror=bad()>", sensitive:"health", expires_at:"2000-01-01T00:00:00Z"}), memoryRow(2, {status:"superseded"})]));
  const rendered = c.el("memory-list").innerHTML;
  assert.match(rendered, /&lt;script&gt;/); assert.match(rendered, /&lt;img/);
  assert.doesNotMatch(rendered, /<script>|<img onerror/);
  assert.match(rendered, /已到期/); assert.match(rendered, /已被取代/); assert.match(rendered, /敏感資料（健康）/);
  assert.doesNotMatch(rendered, /後來更新的證據/);
});
test("memory pagination loads beyond the first 50 and refresh resets to the first page", async () => {
  const c = await client(), entries = Array.from({length:50}, (_, i) => memoryRow(60-i));
  await openMemory(c, memoryResult(entries, {total:60}));
  assert.equal(c.el("memory-more").hidden, false);
  c.queue("/api/memories?offset=50", memoryResult(Array.from({length:10}, (_, i) => memoryRow(10-i)), {total:60, offset:50}));
  await c.click("memory-more");
  assert.equal(c.run("memoryPage.rows.length"), 60); assert.equal(c.el("memory-more").hidden, true);
  c.queue("/api/memories?offset=0", memoryResult()); await c.click("memory-refresh");
  assert.equal(c.run("memoryPage.rows.length"), 1); assert.equal(c.run("memoryPage.nextOffset"), 1);
});
test("overlapping pages deduplicate IDs but retain the server offset, including an exhausted page", async () => {
  const c = await client(); await openMemory(c, memoryResult([memoryRow(3), memoryRow(2)], {total:4}));
  c.queue("/api/memories?offset=2", memoryResult([memoryRow(2), memoryRow(1)], {total:5,offset:2}));
  await c.click("memory-more"); assert.equal(c.run("memoryPage.rows.length"), 3);
  c.queue("/api/memories?offset=4", memoryResult([], {total:5,offset:4}));
  await c.click("memory-more"); assert.equal(c.el("memory-more").hidden, true);
});
test("failed or malformed memory reads disable edits and settings until a successful read", async () => {
  const c = await client(); await openMemory(c);
  c.queue("/api/memories?offset=0", {__error:true, error:"合成讀取失敗"}, {});
  await c.click("memory-refresh"); assert.equal(c.el("memory-toggle").disabled, true);
  memoryAction(c); assert.notEqual(c.el("memory-confirm-dialog").open, true);
  assert.match(c.el("memory-list").innerHTML, /合成記憶 1/);
  await c.click("memory-refresh"); assert.match(c.el("memory-status").textContent, /回應不完整/);
  c.queue("/api/memories?offset=0", memoryResult()); await c.click("memory-refresh");
  assert.equal(c.el("memory-toggle").disabled, false);
});
test("memory background progress distinguishes pending work from saved rows", async () => {
  const c = await client(); await openMemory(c, memoryResult([], {pending_count:3,processing:true,recovery_deferred:true,memory_sync_pending:true}));
  assert.match(c.el("memory-progress").textContent, /3 段對話待整理/);
  assert.match(c.el("memory-progress").textContent, /不代表已儲存/);
  assert.match(c.el("memory-progress").textContent, /背景恢復暫緩/);
  assert.match(c.el("memory-progress").textContent, /同步前不會/);
});
for (const enabled of [true, false]) {
  test(`memory saving ${enabled ? "pause" : "resume"} requires confirmation and sends the chosen value`, async () => {
    const c = await client(); await openMemory(c, memoryResult([], {enabled})); await c.click("memory-toggle");
    assert.equal(c.posts("/api/memory-settings").length, 0);
    assert.match(c.el("memory-confirm-text").textContent, enabled ? /仍可能傳給雲端模型/ : /不會自動補存/);
    c.queue("/api/memory-settings", {committed:true});
    c.queue("/api/memories?offset=0", memoryResult([], {enabled:!enabled}));
    await c.submit("memory-confirm-form");
    assert.deepEqual(JSON.parse(c.posts("/api/memory-settings")[0].options.body), {enabled:!enabled, confirm:true});
    assert.match(c.el("memory-setting-state").textContent, enabled ? /已暫停/ : /開啟/);
  });
}
for (const operation of ["edit", "delete"]) {
  test(`memory ${operation} carries the displayed version and a later read failure never replays it`, async () => {
    const c = await client(); await openMemory(c); memoryAction(c, operation); memoryInput(c, " 修正的合成內容 ");
    c.queue("/api/memories/1", {committed:true,memory_sync_pending:true});
    c.queue("/api/memories?offset=0", {__error:true,error:"合成讀取失敗"});
    await c.submit("memory-confirm-form");
    const body = JSON.parse(c.posts("/api/memories/1")[0].options.body);
    assert.equal(body.confirm, true); assert.equal(body.expected_updated_at, memoryRow().updated_at); assert.equal(body.operation, operation);
    assert.equal(body.content, operation === "edit" ? "修正的合成內容" : undefined);
    assert.match(c.el("memory-save-message").textContent, operation === "edit" ? /修正已儲存/ : /已刪除/);
    assert.match(c.el("memory-save-message").textContent, /同步暫緩/);
    assert.match(c.el("memory-save-message").textContent, /不需要重送/);
    c.queue("/api/memories?offset=0", memoryResult([])); await c.click("memory-refresh-result");
    await c.submit("memory-confirm-form"); assert.equal(c.posts("/api/memories/1").length, 1);
  });
}
test("stale memory edits require a fresh version and preserve the correction draft for reconfirmation", async () => {
  const c = await client(); await openMemory(c); memoryAction(c); memoryInput(c, "還沒儲存的修正");
  c.queue("/api/memories/1", {__error:true,error:"這筆記憶已變更，請重新載入後再操作。"});
  await c.submit("memory-confirm-form"); await c.submit("memory-confirm-form");
  assert.equal(c.posts("/api/memories/1").length, 1); assert.equal(c.el("memory-content").value, "還沒儲存的修正");
  const updated = memoryRow(1, {content:"另一個操作更新的內容",updated_at:"new-version"});
  c.queue("/api/memories?offset=0", memoryResult([updated])); await c.click("memory-confirm-refresh");
  memoryAction(c); assert.equal(c.el("memory-content").value, "還沒儲存的修正");
  assert.match(c.el("memory-confirm-original").textContent, /另一個操作/);
  c.queue("/api/memories/1", {committed:true}); c.queue("/api/memories?offset=0", memoryResult([updated]));
  await c.submit("memory-confirm-form"); assert.equal(JSON.parse(c.posts("/api/memories/1")[1].options.body).expected_updated_at, "new-version");
});
for (const malformed of [false, true]) {
  test(`memory ${malformed ? "malformed acknowledgment" : "network uncertainty"} blocks a blind retry`, async () => {
    const c = await client(); await openMemory(c); memoryAction(c, "delete");
    c.queue("/api/memories/1", malformed ? {} : () => { throw new TypeError("合成連線中斷"); });
    await c.submit("memory-confirm-form"); await c.submit("memory-confirm-form");
    assert.match(c.el("memory-confirm-error").textContent, /尚未確認操作是否已儲存/);
    assert.equal(c.el("memory-confirm-submit").disabled, true);
    assert.equal(c.el("memory-confirm-refresh").hidden, false);
    assert.equal(c.posts("/api/memories/1").length, 1);
  });
}
test("invalid memory edits never write or truncate content", async () => {
  const c = await client(); await openMemory(c); memoryAction(c);
  for (const text of ["  ", "字".repeat(2001), "含\u0000空字元"]) {
    memoryInput(c, text); await c.submit("memory-confirm-form");
    assert.equal(c.el("memory-content").value, text); assert.equal(c.el("memory-confirm-error").hidden, false);
  }
  assert.equal(c.posts("/api/memories/1").length, 0);
});
test("memory duplicate submissions and paging clicks are guarded", async () => {
  const c = await client(), post = deferred(), page = deferred();
  await openMemory(c, memoryResult([memoryRow()], {total:2}));
  c.queue("/api/memories?offset=1", page.promise); const paging = c.click("memory-more");
  await c.click("memory-more"); assert.equal(c.calls.filter(call => call.path === "/api/memories?offset=1").length, 1);
  page.resolve(memoryResult([memoryRow(2)], {total:2,offset:1})); await paging;
  memoryAction(c); c.queue("/api/memories/1", post.promise); const sending = c.submit("memory-confirm-form");
  await c.submit("memory-confirm-form"); await c.click("memory-toggle");
  assert.equal(c.posts("/api/memories/1").length, 1); assert.equal(c.posts("/api/memory-settings").length, 0);
  c.queue("/api/memories?offset=0", memoryResult()); post.resolve({committed:true}); await sending;
});
test("a closed or superseded memory read cannot replace a newer list", async () => {
  const c = await client(), old = deferred(), closed = deferred();
  c.queue("/api/memories?offset=0", old.promise); const first = openMemoriesFromHome(c);
  c.queue("/api/memories?offset=0", memoryResult([memoryRow(2)])); await c.click("memory-refresh");
  old.resolve(memoryResult([memoryRow(1)])); await first; assert.equal(c.run("memoryPage.rows[0].id"), 2);
  c.queue("/api/memories?offset=0", closed.promise); const reading = c.click("memory-refresh");
  c.el("memory-dialog").close(); c.el("memory-dialog").listeners.get("close")();
  closed.resolve(memoryResult([memoryRow(3)])); await reading; assert.equal(c.run("memoryPage.rows[0].id"), 2);
});
test("late memory commit does not reopen a closed dialog or change the conversation", async () => {
  const c = await client(), post = deferred(); await openMemory(c); memoryAction(c, "delete");
  c.queue("/api/memories/1", post.promise); const sending = c.submit("memory-confirm-form");
  c.el("memory-confirm-dialog").close(); c.el("memory-confirm-dialog").listeners.get("close")();
  c.el("memory-dialog").close(); c.el("memory-dialog").listeners.get("close")();
  await c.run("selectPhoto('p')"); c.input("照片的新草稿"); post.resolve({committed:true}); await sending;
  assert.equal(c.el("memory-dialog").open, false); assert.equal(c.run("state.photoId"), "p");
  assert.equal(c.el("message").value, "照片的新草稿"); assert.match(c.el("memory-save-message").textContent, /記憶已刪除/);
});
test("memory committed feedback survives an overview read failure", async () => {
  const c = await client(); await openMemory(c); memoryAction(c);
  c.queue("/api/memories/1", {committed:true}); c.queue("/api/memories?offset=0", memoryResult());
  c.queue("/api/today", {__error:true,error:"合成首頁讀取失敗"}); await c.submit("memory-confirm-form");
  assert.match(c.el("memory-save-message").textContent, /修正已儲存/); assert.match(c.el("memory-save-message").textContent, /首頁摘要/);
  assert.equal(c.posts("/api/memories/1").length, 1);
});
test("memory dialog labels reference existing elements and controls are native", () => {
  assert.equal(ids.size, [...html.matchAll(/\bid="([^"]+)"/g)].length, "HTML IDs must be unique");
  for (const id of ["memory-dialog", "memory-confirm-dialog"]) {
    const opening = html.match(new RegExp(`<dialog id="${id}"[^>]*>`))[0];
    for (const [, targets] of opening.matchAll(/aria-(?:labelledby|describedby)="([^"]+)"/g)) {
      for (const target of targets.split(" ")) assert.ok(ids.has(target));
    }
  }
  assert.match(html, /<label[^>]*for="memory-content"/);
  assert.match(html, /<textarea id="memory-content"[^>]*maxlength="2000"/);
  assert.match(styles, /\.memory-content\s*\{[^}]*overflow-wrap:anywhere/);
  assert.match(styles, /#memory-confirm-dialog \.dialog-actions\s*\{[^}]*flex-wrap:wrap/);
});
test("an older overview failure cannot replace feedback from a newer memory operation", async () => {
  const c = await client(), overview = deferred(); await openMemory(c); memoryAction(c);
  c.queue("/api/memories/1", {committed:true}); c.queue("/api/memories?offset=0", memoryResult());
  c.queue("/api/today", overview.promise); const first = c.submit("memory-confirm-form"); await tick();
  memoryAction(c, "delete"); c.queue("/api/memories/1", {committed:true});
  c.queue("/api/memories?offset=0", memoryResult([])); c.queue("/api/today", {reminders:[],health:[],memory_count:0});
  await c.submit("memory-confirm-form"); assert.match(c.el("memory-save-message").textContent, /已刪除/);
  overview.resolve({__error:true,error:"舊的合成摘要讀取失敗"}); await first;
  assert.match(c.el("memory-save-message").textContent, /已刪除/); assert.doesNotMatch(c.el("memory-save-message").textContent, /修正已儲存/);
});
test("closing memory management during a committed read is not reported as a read failure", async () => {
  const c = await client(), read = deferred(); await openMemory(c); memoryAction(c);
  c.queue("/api/memories/1", {committed:true}); c.queue("/api/memories?offset=0", read.promise);
  const saving = c.submit("memory-confirm-form"); await tick();
  c.el("memory-dialog").close(); c.el("memory-dialog").listeners.get("close")();
  read.resolve(memoryResult()); await saving;
  assert.equal(c.el("memory-save-message").textContent, "記憶修正已儲存。");
});
async function openStory(c) {
  await c.run("selectPhoto('p');"); c.run("state.selected.add('turn1')");
  c.click("save-story"); c.el("story-name").value = savedStory.title;
}
test("a saved story stays visible and can refresh without saving again", async () => {
  const c = await client(); await openStory(c);
  c.queue("/api/photos/p/stories", {story:savedStory}); c.queue("/api/photos/p", {__error:true,error:"read failure"});
  await c.submit("story-form");
  assert.equal(c.el("story-dialog").open, false);
  assert.equal(c.el("story-error").hidden, true);
  assert.ok(c.el("status").textContent.includes("故事已儲存"));
  assert.ok(c.el("stories").innerHTML.includes("合成故事"));
  assert.equal(c.run("state.detail.exchanges[0].saved"), true);
  assert.equal(c.el("refresh-conversation").hidden, false);
  c.queue("/api/photos/p", {...detail("p"), stories:[savedStory]});
  await c.click("refresh-conversation");
  assert.equal(c.posts("/api/photos/p/stories").length, 1);
  assert.equal(c.el("refresh-conversation").hidden, true);
});
test("an album-summary read failure is not reported as a story write failure", async () => {
  const c = await client(); await openStory(c);
  c.queue("/api/photos/p/stories", {story:savedStory}); c.queue("/api/photos/p", {...detail("p"), stories:[savedStory]});
  c.queue("/api/photos", {__error:true,error:"summary failure"}); await c.submit("story-form");
  assert.ok(c.el("status").textContent.includes("故事已儲存"));
  assert.equal(c.el("story-error").hidden, true);
  assert.equal(c.posts("/api/photos/p/stories").length, 1);
});
test("story POST failure keeps the dialog and selected turns for retry", async () => {
  const c = await client(); await openStory(c);
  c.queue("/api/photos/p/stories", {__error:true,error:"synthetic write failure"}); await c.submit("story-form");
  assert.equal(c.el("story-dialog").open, true);
  assert.equal(c.el("story-error").textContent, "synthetic write failure");
  assert.equal(c.run("state.selected.has('turn1')"), true);
  assert.equal(c.el("refresh-conversation").hidden, true);
});
test("a malformed story acknowledgment retains the selection and allows retry", async () => {
  const c = await client(); await openStory(c); c.queue("/api/photos/p/stories", {});
  await c.submit("story-form");
  assert.equal(c.el("story-dialog").open, true);
  assert.equal(c.el("story-error").hidden, false);
  assert.equal(c.run("state.selected.has('turn1')"), true);
  assert.equal(c.run("storySaving"), false);
});
test("story double submit is guarded and a newer selection is retained", async () => {
  const c = await client(); await openStory(c); const post = deferred();
  c.queue("/api/photos/p/stories", post.promise); c.queue("/api/photos/p", {...detail("p"), stories:[savedStory]});
  const saving = c.submit("story-form"); await c.submit("story-form"); c.run("state.selected.add('turn2')");
  post.resolve({story:savedStory}); await saving;
  assert.equal(c.posts("/api/photos/p/stories").length, 1);
  assert.equal(c.run("state.selected.has('turn2')"), true);
});
test("a late story commit never closes another photo's dialog", async () => {
  const c = await client(); await openStory(c); const post = deferred();
  c.queue("/api/photos/p/stories", post.promise); const saving = c.submit("story-form");
  await c.run("selectPhoto('q')"); c.run("state.selected.add('turn1')"); c.click("save-story");
  post.resolve({story:savedStory}); await saving;
  assert.equal(c.el("story-dialog").open, true);
  assert.equal(c.run("state.detail.photo.id"), "q");
  assert.ok(!c.el("stories").innerHTML.includes("合成故事"));
});

test("voice without a draft fills the composer but never sends automatically", async () => {
  const c = await client(); await c.transcribe("新辨識的合成文字");
  assert.equal(c.el("message").value, "新辨識的合成文字");
  assert.equal(c.run("state.drafts.get('general')"), "新辨識的合成文字");
  assert.equal(c.posts("/api/chat").length, 0);
  assert.equal(c.trackStops(), 1);
});
for (const operation of ["append", "replace"]) {
  test(`voice with an existing draft requires explicit ${operation}`, async () => {
    const c = await client(); c.input("原本的草稿  "); await c.transcribe("新辨識文字");
    assert.equal(c.el("message").value, "原本的草稿  ");
    assert.equal(c.el("transcript-dialog").open, true);
    assert.equal(c.posts("/api/chat").length, 0);
    c.click(`transcript-${operation}`);
    const expected = operation === "append" ? "原本的草稿  \n新辨識文字" : "新辨識文字";
    assert.equal(c.el("message").value, expected);
    assert.equal(c.run("state.drafts.get('general')"), expected);
    assert.equal(c.el("transcript-dialog").open, false);
    assert.equal(c.el("review-transcript").hidden, true);
  });
}
test("postponed voice text and edits can be reopened without losing the draft", async () => {
  const c = await client(); c.input("原草稿"); await c.transcribe("辨識內容");
  c.el("transcript-text").value = ""; c.el("transcript-text").listeners.get("input")();
  c.el("transcript-dialog").close(); c.click("review-transcript");
  assert.equal(c.el("transcript-dialog").open, true);
  assert.equal(c.el("transcript-text").value, "");
  c.click("transcript-append"); assert.equal(c.el("transcript-error").hidden, false);
  assert.equal(c.el("message").value, "原草稿");
  c.el("transcript-text").value = "修正後內容"; c.el("transcript-text").listeners.get("input")();
  c.el("transcript-dialog").close(); c.click("review-transcript");
  assert.equal(c.el("transcript-text").value, "修正後內容");
});
test("voice overflow retains both texts without truncation", async () => {
  const c = await client(), original = "甲".repeat(3999);
  c.input(original); await c.transcribe("乙乙"); c.click("transcript-append");
  assert.equal(c.el("message").value, original);
  assert.equal(c.el("transcript-text").value, "乙乙");
  assert.equal(c.el("transcript-dialog").open, true);
  assert.ok(c.el("transcript-error").textContent.includes("4000"));
  c.click("transcript-replace"); assert.equal(c.el("message").value, "乙乙");
});
test("oversized voice text with no draft remains editable rather than silently truncated", async () => {
  const c = await client(), text = "甲".repeat(4001); await c.transcribe(text);
  assert.equal(c.el("message").value, ""); assert.equal(c.el("transcript-text").value, text);
  c.click("transcript-replace"); assert.equal(c.el("transcript-error").hidden, false);
  c.el("transcript-text").value = text.slice(0, 4000); c.click("transcript-replace");
  assert.equal(c.el("message").value.length, 4000);
});
test("pending voice review is isolated by conversation and can be explicitly discarded", async () => {
  const c = await client(); c.input("原草稿"); await c.transcribe("辨識內容");
  await c.run("selectPhoto('p')"); c.input("照片草稿");
  assert.equal(c.el("transcript-dialog").open, false); c.click("transcript-replace");
  assert.equal(c.el("message").value, "照片草稿");
  await c.run("selectGeneral()"); assert.equal(c.el("review-transcript").hidden, false);
  const opens = c.microphoneOpens(); c.click("record");
  assert.equal(c.microphoneOpens(), opens, "A new recording cannot overwrite a pending transcript");
  c.click("transcript-discard");
  assert.equal(c.el("message").value, "原草稿");
  assert.equal(c.el("review-transcript").hidden, true);
  assert.equal(c.el("record").disabled, false);
});
test("a late transcription cannot overwrite another photo's draft", async () => {
  const c = await client(), read = deferred(); c.input("原草稿");
  c.queue("/api/transcribe", read.promise); await c.click("record"); const recording = c.run("recorder");
  await c.click("record"); await c.run("selectPhoto('p')"); c.input("照片草稿");
  read.resolve({text:"遲到的辨識文字"}); await recording.done;
  assert.equal(c.el("message").value, "照片草稿"); assert.equal(c.el("review-transcript").hidden, true);
});
test("transcription failure keeps the original draft and releases recording controls", async () => {
  const c = await client(); c.input("原草稿"); c.queue("/api/transcribe", {__error:true,error:"synthetic STT failure"});
  await c.click("record"); const recording = c.run("recorder"); await c.click("record"); await recording.done;
  assert.equal(c.el("message").value, "原草稿"); assert.equal(c.el("record").disabled, false);
  assert.equal(c.el("review-transcript").hidden, true); assert.equal(c.trackStops(), 1);
});

async function openUpload(c, edit = false) {
  if (edit) { await c.run("selectPhoto('p')"); c.click("edit-photo"); }
  else { await c.run("selectAlbum()"); c.click("add-photo"); }
  c.el("upload-name").value = "合成上傳照片";
  c.el("photo-file").files = [{name:"synthetic.png", size:15, data:"synthetic image"}];
}
const uploaded = id => ({...detail(id).photo, title:"合成上傳照片", story_count:0});
test("photo commit survives failed list refresh and the retry button only reads", async () => {
  const c = await client(), photo = uploaded("new"); await openUpload(c);
  c.queue("/api/photos", {photo}, {__error:true,error:"list failure"}, {photos:[photo]});
  await c.submit("photo-form");
  assert.equal(c.el("photo-dialog").open, false);
  assert.equal(c.el("photo-error").hidden, true);
  assert.ok(c.el("photo-save-message").textContent.includes("照片已儲存"));
  assert.equal(c.el("refresh-photos").hidden, false);
  assert.equal(c.run("state.photos[0].id"), "new");
  assert.equal(c.run("state.today.photo_count"), 1);
  await c.click("refresh-photos");
  assert.equal(c.posts("/api/photos").length, 1);
  assert.equal(c.el("refresh-photos").hidden, true);
});
test("a photo detail read failure is reported as a saved photo, not a failed write", async () => {
  const c = await client(), photo = uploaded("new"); await openUpload(c);
  c.queue("/api/photos", {photo}, {photos:[photo]});
  c.queue("/api/photos/new", {__error:true,error:"detail failure"});
  await c.submit("photo-form");
  assert.ok(c.el("photo-save-message").textContent.includes("照片已儲存"));
  assert.equal(c.el("refresh-photos").hidden, false);
  await c.click("refresh-photos");
  assert.equal(c.posts("/api/photos").length, 1);
  assert.equal(c.run("state.detail.photo.id"), "new");
});
for (const malformed of [false, true]) {
  test(`photo ${malformed ? "malformed acknowledgment" : "unknown POST failure"} keeps the same operation ID`, async () => {
    const c = await client(), photo = uploaded("new"); await openUpload(c);
    c.queue("/api/photos", malformed ? {} : {__error:true,error:"response interrupted"}, {photo}, {photos:[photo]});
    await c.submit("photo-form");
    assert.equal(c.el("photo-dialog").open, true);
    assert.equal(c.el("photo-error").hidden, false);
    assert.equal(c.el("upload-submit").disabled, false);
    await c.submit("photo-form");
    const [first, second] = c.posts("/api/photos").map(row => JSON.parse(row.options.body));
    assert.ok(first.request_id); assert.equal(first.request_id, second.request_id);
    assert.equal(first.image_base64, second.image_base64);
  });
}
test("a deliberate second upload of the same image uses a new operation ID", async () => {
  const c = await client();
  for (const id of ["first", "second"]) {
    await openUpload(c); const photo = uploaded(id);
    c.queue("/api/photos", {photo}, {photos:[photo]}); await c.submit("photo-form");
  }
  const [first, second] = c.posts("/api/photos").map(row => JSON.parse(row.options.body));
  assert.equal(first.image_base64, second.image_base64);
  assert.notEqual(first.request_id, second.request_id);
});
test("photo save completion does not pull the person out of chat", async () => {
  const c = await client(), post = deferred(), photo = uploaded("new"); await openUpload(c);
  c.queue("/api/photos", post.promise, {photos:[photo]}); const saving = c.submit("photo-form");
  await tick(); c.el("photo-dialog").close(); await c.run("selectGeneral()"); c.input("新的日常草稿");
  post.resolve({photo}); await saving;
  assert.equal(c.run("state.mode"), "general"); assert.equal(c.el("message").value, "新的日常草稿");
  assert.equal(c.calls.filter(row => row.path === "/api/photos/new").length, 0);
});
test("a late album read after photo commit cannot navigate away from chat", async () => {
  const c = await client(), read = deferred(), photo = uploaded("new"); await openUpload(c);
  c.queue("/api/photos", {photo}, read.promise); const saving = c.submit("photo-form");
  await tick(); await c.run("selectGeneral()"); c.input("繼續聊的草稿");
  read.resolve({photos:[photo]}); await saving;
  assert.equal(c.run("state.mode"), "general"); assert.equal(c.el("message").value, "繼續聊的草稿");
});
test("closing the photo dialog alone suppresses the automatic open", async () => {
  const c = await client(), post = deferred(), photo = uploaded("new"); await openUpload(c);
  c.queue("/api/photos", post.promise, {photos:[photo]}); const saving = c.submit("photo-form");
  await tick(); c.el("photo-dialog").close(); post.resolve({photo}); await saving;
  assert.equal(c.run("state.mode"), "photo"); assert.equal(c.run("state.photoId"), null);
});
test("old photo save completion cannot close a newer upload dialog", async () => {
  const c = await client(), post = deferred(), photo = uploaded("new"); await openUpload(c);
  c.queue("/api/photos", post.promise, {photos:[photo]}); const saving = c.submit("photo-form");
  await tick(); c.el("photo-dialog").close(); c.click("add-photo"); c.el("upload-name").value = "另一筆尚未儲存的照片";
  post.resolve({photo}); await saving;
  assert.equal(c.el("photo-dialog").open, true); assert.equal(c.el("upload-name").value, "另一筆尚未儲存的照片");
  assert.equal(c.run("state.photoId"), null);
});
test("a late album read cannot open an old photo behind a newer upload dialog", async () => {
  const c = await client(), read = deferred(), photo = uploaded("new"); await openUpload(c);
  c.queue("/api/photos", {photo}, read.promise); const saving = c.submit("photo-form"); await tick();
  c.click("add-photo"); c.el("upload-name").value = "新的上傳草稿";
  read.resolve({photos:[photo]}); await saving;
  assert.equal(c.run("state.photoId"), null);
  assert.equal(c.el("photo-dialog").open, true); assert.equal(c.el("upload-name").value, "新的上傳草稿");
});
test("late photo POST failure uses visible feedback rather than a closed dialog", async () => {
  const c = await client(), post = deferred(); await openUpload(c);
  c.queue("/api/photos", post.promise); const saving = c.submit("photo-form");
  await tick(); c.el("photo-dialog").close(); await c.run("selectGeneral()");
  post.resolve({__error:true,error:"unknown write result"}); await saving;
  assert.equal(c.el("photo-error").hidden, true);
  assert.equal(c.el("photo-save-status").hidden, false);
  assert.ok(c.el("photo-save-message").textContent.includes("尚未確認"));
});
test("photo duplicate submits and refresh clicks are guarded", async () => {
  const c = await client(), post = deferred(), photo = uploaded("new"); await openUpload(c);
  c.queue("/api/photos", post.promise, {__error:true,error:"read failure"});
  const saving = c.submit("photo-form"); await c.submit("photo-form"); await tick();
  assert.equal(c.posts("/api/photos").length, 1);
  post.resolve({photo}); await saving;
  const read = deferred(); c.queue("/api/photos", read.promise);
  const refreshing = c.click("refresh-photos"), count = c.calls.length;
  await c.click("refresh-photos"); assert.equal(c.calls.length, count);
  read.resolve({photos:[photo]}); await refreshing;
  assert.equal(c.posts("/api/photos").length, 1);
});
test("late photo metadata save preserves the newly selected photo", async () => {
  const c = await client(), post = deferred(); await openUpload(c, true);
  c.queue("/api/photos/p", post.promise); const saving = c.submit("photo-form");
  await tick(); c.el("photo-dialog").close(); await c.run("selectPhoto('q')"); c.input("照片 q 的草稿");
  post.resolve({photo:uploaded("p")}); await saving;
  assert.equal(c.run("state.photoId"), "q"); assert.equal(c.el("message").value, "照片 q 的草稿");
  assert.equal(c.posts("/api/photos/p").length, 1);
});

// Opt-in image descriptions: these fixtures never upload real pictures or use a cloud model.
const visionDraft = (changes={}) => ({description:"三個人站在建築物前。",source:"ai_draft",review_required:true,photo_id:null,photo_updated_at:null,...changes});
async function openVision(c, {edit=false, saved=""}={}) {
  c.run("state.photoVisionConsentVersion = PHOTO_VISION_CONSENT_VERSION");
  if (edit) c.queue("/api/photos/p", {...detail("p"),photo:{...detail("p").photo,updated_at:"version-one",visual_description:saved}});
  await openUpload(c,edit);
}
function consentVision(c) { c.el("photo-vision-consent").checked=true; c.el("photo-vision-consent").listeners.get("change")(); }

test("photo descriptions never start on open, file selection or cloud chat permission",async()=>{
  const c=await client(); await openVision(c);
  assert.equal(c.el("photo-vision-consent").checked,false);
  await c.click("describe-photo");
  assert.equal(c.posts("/api/photo-description").length,0);
  assert.ok(c.el("photo-description-status").textContent.includes("不包含照片"));
  assert.equal(c.el("upload-submit").disabled,false,"Manual photo upload stays available");
});

test("old servers disable only image assistance and never receive a photo analysis request",async()=>{
  const c=await client(); await openUpload(c); consentVision(c); await c.click("describe-photo");
  assert.equal(c.posts("/api/photo-description").length,0);
  assert.equal(c.el("upload-submit").disabled,false); assert.equal(c.el("describe-photo").disabled,true);
});

test("a separate photo choice works without cloud chat consent and produces only an unreviewed draft",async()=>{
  const c=await client(); await openVision(c); c.run("preferences.cloudConsentVersion=null");
  const form=c.el("photo-form"); form.elements.people.value="家屬填的人物"; form.elements.place.value="家屬填的地點"; form.elements.notes.value="家屬原有補充";
  c.queue("/api/photo-description",visionDraft()); consentVision(c); await c.click("describe-photo");
  const request=c.posts("/api/photo-description")[0], body=JSON.parse(request.options.body);
  assert.equal(body.consent_version,"2026-10-19-v1"); assert.ok(body.image_base64);
  assert.deepEqual(Object.keys(body).sort(),["consent_version","image_base64","rotation"]);
  assert.equal(request.options.headers["X-VoCare-Cloud-Consent"],undefined);
  assert.equal(c.el("photo-description").value,visionDraft().description);
  assert.equal(c.el("photo-description-reviewed").checked,false); assert.equal(c.el("photo-vision-consent").checked,false);
  assert.equal(form.elements.people.value,"家屬填的人物"); assert.equal(form.elements.place.value,"家屬填的地點"); assert.equal(form.elements.notes.value,"家屬原有補充");
  assert.equal(c.posts("/api/photos").length,0); assert.equal(c.posts("/api/chat").length,0);
  assert.equal(c.preferenceWrites.length,0); assert.ok(c.el("photo-description-status").textContent.includes("尚未保存"));
});

test("an unreviewed description cannot be saved, and discarding it restores the manual workflow",async()=>{
  const c=await client(); await openVision(c); c.queue("/api/photo-description",visionDraft()); consentVision(c); await c.click("describe-photo");
  await c.submit("photo-form"); assert.equal(c.posts("/api/photos").length,0);
  assert.ok(c.el("photo-error").textContent.includes("核對"));
  await c.click("discard-photo-description");
  const photo=uploaded("new"); c.queue("/api/photos",{photo},{photos:[photo]}); await c.submit("photo-form");
  const body=JSON.parse(c.posts("/api/photos")[0].options.body);
  assert.equal(body.visual_description,undefined); assert.equal(c.el("photo-dialog").open,false);
});

test("explicitly reviewed descriptions save separately without contaminating family notes",async()=>{
  const c=await client(); await openVision(c); c.queue("/api/photo-description",visionDraft()); consentVision(c); await c.click("describe-photo");
  c.el("photo-form").elements.notes.value="家屬獨立補充"; c.el("photo-description-reviewed").checked=true;
  const photo={...uploaded("new"),visual_description:visionDraft().description}; c.queue("/api/photos",{photo},{photos:[photo]}); await c.submit("photo-form");
  const body=JSON.parse(c.posts("/api/photos")[0].options.body);
  assert.equal(body.visual_description,visionDraft().description); assert.equal(body.visual_description_reviewed,true);
  assert.equal(body.notes,"家屬獨立補充"); assert.equal(body.consent_version,undefined);
  assert.equal(c.posts("/api/photo-description").length,1);
});

test("editing a reviewed caption revokes review before saving",async()=>{
  const c=await client(); await openVision(c,{edit:true,saved:"原有描述"});
  assert.equal(c.el("photo-description-reviewed").checked,true);
  c.el("photo-description").value="已修改的描述"; c.el("photo-description").listeners.get("input")();
  assert.equal(c.el("photo-description-reviewed").checked,false);
  await c.submit("photo-form"); assert.equal(c.posts("/api/photos/p").length,0);
  c.el("photo-description-reviewed").checked=true;
  const photo={...uploaded("p"),updated_at:"version-two",visual_description:"已修改的描述"};
  c.queue("/api/photos/p",{photo},{...detail("p"),photo}); c.queue("/api/photos",{photos:[photo]}); await c.submit("photo-form");
  const body=JSON.parse(c.posts("/api/photos/p")[0].options.body);
  assert.equal(body.description_expected_updated_at,"version-one"); assert.equal(body.visual_description,"已修改的描述");
});

test("clearing a saved description requires a photo save and carries the observed version",async()=>{
  const c=await client(); await openVision(c,{edit:true,saved:"原有描述"}); await c.click("discard-photo-description");
  assert.equal(c.posts("/api/photos/p").length,0); assert.ok(c.el("photo-description-status").textContent.includes("儲存後"));
  const photo={...uploaded("p"),visual_description:""}; c.queue("/api/photos/p",{photo}); c.queue("/api/photos",{photos:[photo]});
  await c.submit("photo-form"); const body=JSON.parse(c.posts("/api/photos/p")[0].options.body);
  assert.equal(body.visual_description,""); assert.equal(body.description_expected_updated_at,"version-one");
});

test("existing photo analysis sends an ID, observed version and current rotation, never unrelated fields",async()=>{
  const c=await client(); await openVision(c,{edit:true}); c.run("turnPhoto(90)"); consentVision(c);
  c.queue("/api/photo-description",visionDraft({photo_id:"p",photo_updated_at:"version-one"})); await c.click("describe-photo");
  assert.deepEqual(JSON.parse(c.posts("/api/photo-description")[0].options.body),{
    photo_id:"p",expected_updated_at:"version-one",rotation:90,consent_version:"2026-10-19-v1"});
});

test("duplicate analyse and save clicks cannot issue extra requests while analysis is pending",async()=>{
  const c=await client(),read=deferred(); await openVision(c); c.queue("/api/photo-description",read.promise); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); await c.click("describe-photo"); await c.submit("photo-form");
  assert.equal(c.posts("/api/photo-description").length,1); assert.equal(c.posts("/api/photos").length,0);
  assert.equal(c.el("photo-description").readOnly,true); assert.equal(c.el("upload-submit").disabled,true);
  read.resolve(visionDraft()); await analyzing;
  assert.equal(c.el("photo-description").readOnly,false); assert.equal(c.el("upload-submit").disabled,false);
});

for(const result of [visionDraft({description:""}),visionDraft({description:"x".repeat(1001)}),visionDraft({review_required:false}),visionDraft({source:"user_quote"}),visionDraft({photo_id:"other"})]) {
  test(`invalid image draft stays out of the form (${Object.keys(result).find(key=>result[key]!==visionDraft()[key])})`,async()=>{
    const c=await client(); await openVision(c); c.queue("/api/photo-description",result); consentVision(c); await c.click("describe-photo");
    assert.equal(c.el("photo-description").value,""); assert.equal(c.el("photo-description-reviewed").checked,false);
    assert.equal(c.el("photo-vision-consent").checked,false); assert.equal(c.posts("/api/photos").length,0);
  });
}

for(const fail of [false,true]) {
  test(`late image ${fail?"failure":"success"} cannot overwrite a reopened photo editor`,async()=>{
    const c=await client(),read=deferred(); await openVision(c); c.queue("/api/photo-description",read.promise); consentVision(c);
    const analyzing=c.click("describe-photo"); await tick(); c.el("photo-dialog").close(); c.click("add-photo");
    c.el("photo-description").value="新視窗的草稿"; c.el("upload-name").value="新的照片";
    read.resolve(fail?{__error:true,__status:503,error:"late failure"}:visionDraft()); await analyzing;
    assert.equal(c.el("photo-dialog").open,true); assert.equal(c.el("photo-description").value,"新視窗的草稿");
    assert.equal(c.el("upload-name").value,"新的照片"); assert.equal(c.el("photo-description-status").textContent,"");
    assert.equal(c.el("photo-description-reviewed").checked,false); assert.equal(c.el("photo-vision-consent").checked,false);
  });
}

test("switching photos during analysis cannot inject the old caption into another photo",async()=>{
  const c=await client(),read=deferred(); await openVision(c,{edit:true}); c.queue("/api/photo-description",read.promise); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); c.el("photo-dialog").close(); await c.run("selectPhoto('q')"); c.click("edit-photo");
  read.resolve(visionDraft({photo_id:"p",photo_updated_at:"version-one"})); await analyzing;
  assert.equal(c.run("editingId"),"q"); assert.equal(c.el("photo-description").value,"");
});

test("changing the selected file clears caption review and discards pending old results",async()=>{
  const c=await client(),read=deferred(); await openVision(c); c.queue("/api/photo-description",read.promise); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); c.el("photo-file").files=[]; c.el("photo-file").listeners.get("change")();
  read.resolve(visionDraft()); await analyzing;
  assert.equal(c.el("photo-description").value,""); assert.equal(c.el("photo-description-reviewed").checked,false);
  assert.equal(c.el("photo-vision-consent").checked,false);
});

test("rotating during analysis invalidates the old orientation and consumes no new consent",async()=>{
  const c=await client(),read=deferred(); await openVision(c,{edit:true}); c.queue("/api/photo-description",read.promise); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); c.run("turnPhoto(90)"); read.resolve(visionDraft({photo_id:"p",photo_updated_at:"version-one"})); await analyzing;
  assert.equal(c.el("photo-description").value,""); assert.equal(c.el("photo-vision-consent").checked,false);
});

test("analysis failures preserve manual background, require fresh consent and never retry automatically",async()=>{
  const c=await client(); await openVision(c); c.el("photo-form").elements.notes.value="不可覆蓋的背景";
  c.queue("/api/photo-description",{__error:true,__status:503,error:"synthetic model unavailable"}); consentVision(c); await c.click("describe-photo");
  await c.click("describe-photo"); assert.equal(c.posts("/api/photo-description").length,1);
  assert.equal(c.el("photo-form").elements.notes.value,"不可覆蓋的背景"); assert.equal(c.el("upload-submit").disabled,false);
});

test("a populated caption is never silently overwritten by another generation",async()=>{
  const c=await client(); await openVision(c); c.el("photo-description").value="原有草稿"; consentVision(c); await c.click("describe-photo");
  assert.equal(c.el("photo-description").value,"原有草稿"); assert.equal(c.posts("/api/photo-description").length,0);
});

test("photo analysis timeout releases only its own request without retry or chat submission",async()=>{
  const c=await client({respectAbort:true}),read=deferred(); await openVision(c); c.queue("/api/photo-description",read.promise); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); const timer=[...c.timers.values()].find(timer=>timer.ms===55000); timer.fn(); await analyzing;
  assert.equal(c.run("photoVision.pending"),null); assert.equal(c.el("upload-submit").disabled,false);
  assert.equal(c.el("photo-description").value,""); assert.ok(c.el("photo-description-status").textContent.includes("不會自動重試"));
  assert.equal(c.posts("/api/photo-description").length,1); assert.equal(c.posts("/api/chat").length,0);
});

test("pagehide invalidates an image draft and returning never resends it",async()=>{
  const c=await client(),read=deferred(); await openVision(c); c.queue("/api/photo-description",read.promise); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); c.browserEvents.get("pagehide")(); c.browserEvents.get("pageshow")();
  read.resolve(visionDraft()); await analyzing;
  assert.equal(c.el("photo-description").value,""); assert.equal(c.posts("/api/photo-description").length,1);
});

test("unsaved photo captions participate in the existing leave warning but never browser storage",async()=>{
  const c=await client(); await openVision(c); c.el("photo-description").value="未保存的照片描述";
  assert.equal(c.run("hasUnsavedWork()"),true); assert.equal(c.preferenceWrites.length,0);
  const d=await client(); await openVision(d); assert.equal(d.el("photo-description").value,"");
});

test("photo caption markup remains text and the source is labelled separately",async()=>{
  const c=await client(); c.run("state.mode='photo'; state.photos=[{id:'p',title:'test',visual_description:'<img onerror=bad()>'}]; flow.index=0; gallery()");
  assert.equal(c.el("photo-visual-summary").textContent,"AI 輔助描述・家屬已核對（仍可能有誤）：<img onerror=bad()>");
  assert.equal(c.el("photo-visual-summary").innerHTML,"");
  assert.ok(html.includes("這與雲端聊天的選擇分開") && html.includes("不生成影片"));
});

test("a text input event while image analysis is pending invalidates the old result",async()=>{
  const c=await client(),read=deferred(); await openVision(c); c.queue("/api/photo-description",read.promise); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); c.el("photo-description").value="後來輸入的內容"; c.el("photo-description").listeners.get("input")();
  read.resolve(visionDraft()); await analyzing;
  assert.equal(c.el("photo-description").value,"後來輸入的內容"); assert.equal(c.el("photo-description-reviewed").checked,false);
});

test("timing out before file reading finishes sends no photo and requires a fresh choice",async()=>{
  let reader; const c=await client({readFile:value=>{reader=value;}}); await openVision(c); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); [...c.timers.values()].find(timer=>timer.ms===55000).fn(); await analyzing;
  assert.equal(c.posts("/api/photo-description").length,0); assert.ok(c.el("photo-description-status").textContent.includes("照片尚未送出"));
  assert.equal(c.el("photo-vision-consent").checked,false); assert.equal(c.el("upload-submit").disabled,false);
  reader.result="data:image/jpeg;base64,late-synthetic"; reader.onload(); await tick();
  assert.equal(c.posts("/api/photo-description").length,0); assert.equal(c.el("photo-description").value,"");
});

test("reopening the editor during local file reading prevents its late image upload",async()=>{
  let reader; const c=await client({readFile:value=>{reader=value;}}); await openVision(c); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); c.el("photo-dialog").close(); c.click("add-photo"); await analyzing;
  c.el("photo-description").value="新視窗的文字"; reader.result="data:image/jpeg;base64,late-synthetic"; reader.onload(); await tick();
  assert.equal(c.posts("/api/photo-description").length,0); assert.equal(c.el("photo-description").value,"新視窗的文字");
});

test("stopping photo analysis keeps the editor and family background without claiming cloud cancellation",async()=>{
  const c=await client({respectAbort:true}),read=deferred(); await openVision(c);
  const connectionPanelWasHidden=c.el("connection-panel").hidden;
  c.el("photo-form").elements.notes.value="家屬尚未儲存的補充";
  c.queue("/api/photo-description",read.promise); consentVision(c); const analyzing=c.click("describe-photo"); await tick();
  assert.equal(c.el("cancel-photo-description").hidden,false);
  await c.click("cancel-photo-description"); await analyzing;
  assert.equal(c.el("photo-dialog").open,true); assert.equal(c.el("photo-form").elements.notes.value,"家屬尚未儲存的補充");
  assert.equal(c.el("photo-description").readOnly,false); assert.equal(c.el("upload-submit").disabled,false);
  assert.equal(c.el("cancel-photo-description").hidden,true); assert.equal(c.el("photo-vision-consent").checked,false);
  assert.equal(c.el("photo-description").focusCount,1); assert.equal(c.run("photoVision.pending"),null);
  assert.equal(c.run("connection.writes"),0); assert.equal(c.el("connection-panel").hidden,connectionPanelWasHidden);
  assert.ok(c.el("photo-description-status").textContent.includes("無法保證撤回"));
  assert.equal(c.posts("/api/photo-description").length,1); assert.equal(c.posts("/api/photos").length,0);
});

test("stopping local photo preparation prevents transfer even if file reading later completes",async()=>{
  let reader; const c=await client({readFile:value=>{reader=value;}}); await openVision(c); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); await c.click("cancel-photo-description"); await analyzing;
  assert.ok(c.el("photo-description-status").textContent.includes("照片尚未送出"));
  assert.equal(c.el("photo-vision-consent").checked,false); assert.equal(c.el("upload-submit").disabled,false);
  reader.result="data:image/jpeg;base64,late-synthetic"; reader.onload(); await tick();
  assert.equal(c.posts("/api/photo-description").length,0); assert.equal(c.el("photo-description").value,"");
});

for (const fail of [false,true]) {
  test(`a stopped photo ${fail?"failure":"success"} cannot overwrite manually entered replacement text`,async()=>{
    const c=await client(),read=deferred(); await openVision(c); c.queue("/api/photo-description",read.promise); consentVision(c);
    const analyzing=c.click("describe-photo"); await tick(); await c.click("cancel-photo-description");
    c.el("photo-description").value="停止後手動補上的描述"; c.el("photo-description").listeners.get("input")();
    const notice=c.el("photo-description-status").textContent;
    read.resolve(fail?{__error:true,__status:503,error:"late failure"}:visionDraft()); await analyzing;
    assert.equal(c.el("photo-description").value,"停止後手動補上的描述");
    assert.equal(c.el("photo-description-reviewed").checked,false); assert.equal(c.el("photo-description-status").textContent,notice);
  });
}

test("retry after stopping photo analysis needs a fresh click and choice, and old completion cannot unlock it",async()=>{
  const c=await client(),old=deferred(),next=deferred(); await openVision(c);
  c.queue("/api/photo-description",old.promise,next.promise); consentVision(c);
  const first=c.click("describe-photo"); await tick(); await c.click("cancel-photo-description"); await c.click("describe-photo");
  assert.equal(c.posts("/api/photo-description").length,1);
  consentVision(c); const second=c.click("describe-photo"); await tick();
  const operation=c.run("photoVision.pending"); old.resolve(visionDraft({description:"old result"})); await first;
  assert.equal(c.run("photoVision.pending"),operation); assert.equal(c.el("upload-submit").disabled,true);
  assert.equal(c.el("photo-description").value,""); assert.equal(c.el("cancel-photo-description").hidden,false);
  next.resolve(visionDraft({description:"new result"})); await second;
  assert.equal(c.el("photo-description").value,"new result"); assert.equal(c.el("photo-description-reviewed").checked,false);
  assert.equal(c.posts("/api/photo-description").length,2);
});

test("manual photo save after stopping analysis excludes any late AI draft",async()=>{
  const c=await client(),read=deferred(); await openVision(c); c.queue("/api/photo-description",read.promise); consentVision(c);
  const analyzing=c.click("describe-photo"); await tick(); await c.click("cancel-photo-description");
  c.el("photo-form").elements.notes.value="改用手動填寫的背景";
  const photo=uploaded("new"); c.queue("/api/photos",{photo},{photos:[photo]}); await c.submit("photo-form");
  read.resolve(visionDraft()); await analyzing;
  const body=JSON.parse(c.posts("/api/photos")[0].options.body);
  assert.equal(body.notes,"改用手動填寫的背景"); assert.equal(body.visual_description,undefined);
  assert.equal(c.el("photo-description").value,""); assert.equal(c.posts("/api/photo-description").length,1);
});

test("stopping after a caption was generated cannot discard it or revoke review",async()=>{
  const c=await client(); await openVision(c); c.queue("/api/photo-description",visionDraft()); consentVision(c); await c.click("describe-photo");
  c.el("photo-description-reviewed").checked=true; const notice=c.el("photo-description-status").textContent;
  await c.click("cancel-photo-description");
  assert.equal(c.el("photo-description").value,visionDraft().description); assert.equal(c.el("photo-description-reviewed").checked,true);
  assert.equal(c.el("photo-description-status").textContent,notice);
});

test("the stop-waiting action is a labelled native non-submit control",()=>{
  assert.match(html, /<button id="cancel-photo-description" type="button"[^>]*aria-describedby="photo-description-status"[^>]*hidden>/);
});

const latestPhoto = (changes={}) => ({...detail("p").photo,updated_at:"version-two",...changes});
async function conflictingPhoto(c,{saved="",status=409}={}) {
  await openVision(c,{edit:true,saved});
  c.el("photo-form").elements.notes.value="我正在編輯的補充";
  c.queue("/api/photos/p",{__error:true,__status:status,error:"synthetic conflict or unknown result"});
  await c.submit("photo-form");
}
function confirmPhotoRebase(c) {
  c.el("photo-rebase-confirm").checked=true; c.el("photo-rebase-confirm").listeners.get("change")();
}

test("plain photo metadata sends an observed version and conflict blocks blind replay",async()=>{
  const c=await client(); await conflictingPhoto(c);
  assert.equal(JSON.parse(c.posts("/api/photos/p")[0].options.body).expected_updated_at,"version-one");
  assert.equal(c.el("photo-dialog").open,true); assert.equal(c.el("photo-form").elements.notes.value,"我正在編輯的補充");
  assert.equal(c.el("photo-recovery").hidden,false); assert.equal(c.el("upload-submit").disabled,true);
  await c.submit("photo-form"); assert.equal(c.posts("/api/photos/p").length,1);
});

test("reading latest photo data preserves all drafts and requires explicit comparison and caption review",async()=>{
  const c=await client(); await conflictingPhoto(c,{saved:"我的描述草稿"});
  const form=c.el("photo-form"); form.elements.people.value="我的人物草稿"; form.elements.period.value="我的年代草稿";
  const stored=latestPhoto({title:"<img src=x>",people:"另一個人的修正",notes:"最新補充",visual_description:"新的已核對描述",rotation:90});
  c.queue("/api/photos/p",{...detail("p"),photo:stored}); await c.click("photo-load-latest");
  assert.equal(form.elements.title.value,"合成上傳照片"); assert.equal(form.elements.people.value,"我的人物草稿");
  assert.equal(form.elements.notes.value,"我正在編輯的補充"); assert.equal(form.elements.period.value,"我的年代草稿");
  assert.equal(c.el("photo-description").value,"我的描述草稿"); assert.equal(c.run("photoTurn.value"),0);
  assert.equal(c.run("photoTurn.saved"),90); assert.equal(c.run("photoVision.updatedAt"),"version-two");
  assert.ok(c.el("photo-latest-values").innerHTML.includes("&lt;img src=x&gt;"));
  assert.equal(c.el("photo-rebase-confirm").checked,false); assert.equal(c.el("photo-description-reviewed").checked,false);
  await c.submit("photo-form"); assert.equal(c.posts("/api/photos/p").length,1);
  confirmPhotoRebase(c); await c.submit("photo-form"); assert.equal(c.posts("/api/photos/p").length,1,"Caption still needs its own review");
  assert.equal(c.run("photoEdit.reloadRequired"),false,"Local validation must not create another conflict");
  c.el("photo-description-reviewed").checked=true;
  const saved=latestPhoto({...JSON.parse(c.run("JSON.stringify(photoDraft())")),updated_at:"version-three"});
  c.queue("/api/photos/p",{photo:saved},{...detail("p"),photo:saved}); c.queue("/api/photos",{photos:[saved]}); await c.submit("photo-form");
  const body=JSON.parse(c.posts("/api/photos/p")[1].options.body);
  assert.equal(body.expected_updated_at,"version-two"); assert.equal(body.description_expected_updated_at,"version-two");
  assert.equal(body.notes,"我正在編輯的補充"); assert.equal(body.visual_description,"我的描述草稿");
});

test("lost edit acknowledgment can be compared with current storage without resending",async()=>{
  const c=await client(); await conflictingPhoto(c,{status:503});
  const stored=latestPhoto(JSON.parse(c.run("JSON.stringify(photoDraft())")));
  c.queue("/api/photos/p",{...detail("p"),photo:stored}); await c.click("photo-load-latest");
  assert.ok(c.el("photo-recovery-status").textContent.includes("不需要重送"));
  assert.ok(c.el("photo-recovery-status").textContent.includes("不是原請求"));
  await c.submit("photo-form"); assert.equal(c.posts("/api/photos/p").length,1);
  assert.equal(c.el("upload-submit").disabled,true);
});

test("editing after a content match requires renewed confirmation before another versioned save",async()=>{
  const c=await client(); await conflictingPhoto(c);
  c.queue("/api/photos/p",{photo:latestPhoto(JSON.parse(c.run("JSON.stringify(photoDraft())")))}); await c.click("photo-load-latest");
  c.el("photo-form").elements.notes.value="讀取後的新草稿"; c.el("photo-form").listeners.get("input")();
  assert.equal(c.el("photo-rebase-label").hidden,false); assert.equal(c.el("photo-rebase-confirm").checked,false);
  await c.submit("photo-form"); assert.equal(c.posts("/api/photos/p").length,1);
  confirmPhotoRebase(c); assert.equal(c.el("upload-submit").disabled,false);
});

for (const failure of [
  {__error:true,__status:503,error:"read failure"}, {__error:true,__status:404,error:"missing"},
  {photo:null}, {photo:latestPhoto({id:"q"})}, {photo:latestPhoto({updated_at:""})},
  {photo:latestPhoto({rotation:45})}, {photo:latestPhoto({notes:null})},
  {photo:latestPhoto({visual_description:"x".repeat(1001)})},
]) {
  test(`failed or malformed latest-photo read keeps drafts and stale writes locked (${failure.__status||failure.photo?.id||"null"})`,async()=>{
    const c=await client(); await conflictingPhoto(c,{saved:"草稿描述"});
    c.queue("/api/photos/p",failure); await c.click("photo-load-latest");
    assert.equal(c.el("photo-description").value,"草稿描述"); assert.equal(c.el("photo-form").elements.notes.value,"我正在編輯的補充");
    assert.equal(c.run("photoVision.updatedAt"),"version-one"); assert.equal(c.el("upload-submit").disabled,true);
    assert.equal(c.el("photo-latest").hidden,true); assert.equal(c.el("photo-load-latest").disabled,false);
    await c.submit("photo-form"); assert.equal(c.posts("/api/photos/p").length,1);
  });
}

test("latest-photo reading is single flight, permits draft edits and never posts",async()=>{
  const c=await client(),read=deferred(); await conflictingPhoto(c);
  c.queue("/api/photos/p",read.promise); const loading=c.click("photo-load-latest"); await c.click("photo-load-latest");
  c.el("photo-form").elements.notes.value="讀取途中修改的草稿"; c.el("photo-form").listeners.get("input")();
  assert.equal(c.el("photo-form").elements.notes.readOnly,false); await c.submit("photo-form");
  read.resolve({photo:latestPhoto({notes:"伺服器最新內容"})}); await loading;
  assert.equal(c.el("photo-form").elements.notes.value,"讀取途中修改的草稿");
  assert.equal(c.calls.filter(call=>call.path==="/api/photos/p"&&call.options.method!=="POST").length,2,"Initial open and one recovery read");
  assert.equal(c.posts("/api/photos/p").length,1); assert.equal(c.posts("/api/photo-description").length,0);
});

for (const fail of [false,true]) {
  test(`late latest-photo ${fail?"failure":"success"} cannot replace a reopened editor`,async()=>{
    const c=await client(),read=deferred(); await conflictingPhoto(c); c.queue("/api/photos/p",read.promise);
    const loading=c.click("photo-load-latest"); await tick(); c.el("photo-dialog").close(); c.click("add-photo");
    c.el("upload-name").value="新上傳的草稿"; c.el("photo-description").value="新的描述";
    read.resolve(fail?{__error:true,__status:503,error:"old read"}:{photo:latestPhoto()}); await loading;
    assert.equal(c.el("photo-dialog").open,true); assert.equal(c.el("upload-name").value,"新上傳的草稿");
    assert.equal(c.el("photo-description").value,"新的描述"); assert.equal(c.run("photoEdit"),null);
    assert.equal(c.el("photo-recovery").hidden,true);
  });
}

test("pagehide stops the latest-photo read, and its late response cannot advance the version",async()=>{
  const c=await client(),read=deferred(); await conflictingPhoto(c); c.queue("/api/photos/p",read.promise);
  const loading=c.click("photo-load-latest"); await tick(); c.browserEvents.get("pagehide")(); c.browserEvents.get("pageshow")();
  read.resolve({photo:latestPhoto()}); await loading;
  assert.equal(c.run("photoEdit.loading"),false); assert.equal(c.run("photoEdit.reloadRequired"),true);
  assert.equal(c.run("photoVision.updatedAt"),"version-one"); assert.equal(c.el("upload-submit").disabled,true);
});

test("an old aborted latest-photo read cannot unlock a newer recovery read",async()=>{
  const c=await client(),old=deferred(),next=deferred(); await conflictingPhoto(c); c.queue("/api/photos/p",old.promise,next.promise);
  const first=c.click("photo-load-latest"); await tick(); c.browserEvents.get("pagehide")(); c.browserEvents.get("pageshow")();
  const second=c.click("photo-load-latest"); await tick(); old.resolve({photo:latestPhoto({updated_at:"old"})}); await first;
  assert.equal(c.run("photoEdit.loading"),true); assert.equal(c.el("upload-submit").disabled,true);
  next.resolve({photo:latestPhoto({updated_at:"new"})}); await second;
  assert.equal(c.run("photoVision.updatedAt"),"new"); assert.equal(c.el("photo-rebase-confirm").checked,false);
});

test("latest-photo read timeout preserves the draft and never replays the edit",async()=>{
  const c=await client({respectAbort:true}),read=deferred(); await conflictingPhoto(c); c.queue("/api/photos/p",read.promise);
  const loading=c.click("photo-load-latest"); await tick(); [...c.timers.values()].find(timer=>timer.ms===15000).fn(); await loading;
  assert.equal(c.run("photoEdit.loading"),false); assert.equal(c.run("photoEdit.reloadRequired"),true);
  assert.equal(c.el("photo-form").elements.notes.value,"我正在編輯的補充");
  assert.ok(c.el("photo-recovery-status").textContent.includes("逾時")); assert.equal(c.posts("/api/photos/p").length,1);
});

test("another version conflict after comparison demands another fresh read without losing new edits",async()=>{
  const c=await client(); await conflictingPhoto(c); c.queue("/api/photos/p",{photo:latestPhoto()}); await c.click("photo-load-latest");
  confirmPhotoRebase(c); c.queue("/api/photos/p",{__error:true,__status:409,error:"changed again"}); await c.submit("photo-form");
  assert.equal(c.posts("/api/photos/p").length,2); assert.equal(c.run("photoEdit.reloadRequired"),true);
  assert.equal(c.el("photo-rebase-confirm").checked,false); assert.equal(c.el("photo-latest").hidden,true);
  assert.equal(c.el("photo-form").elements.notes.value,"我正在編輯的補充");
});

test("changing any photo draft or direction revokes the latest-data comparison",async()=>{
  const c=await client(); await conflictingPhoto(c); c.queue("/api/photos/p",{photo:latestPhoto()}); await c.click("photo-load-latest");
  confirmPhotoRebase(c); c.el("photo-form").elements.people.value="new people"; c.el("photo-form").listeners.get("input")();
  assert.equal(c.el("photo-rebase-confirm").checked,false);
  confirmPhotoRebase(c); c.run("turnPhoto(90)"); assert.equal(c.el("photo-rebase-confirm").checked,false);
});

test("saving locks only the submitting photo form, while a reopened form can hold new drafts",async()=>{
  const c=await client(),write=deferred(); await openVision(c,{edit:true}); c.queue("/api/photos/p",write.promise);
  const saving=c.submit("photo-form"); await tick();
  assert.equal(c.el("photo-form").elements.notes.readOnly,true); assert.equal(c.el("photo-form").elements.title.readOnly,true);
  assert.equal(c.el("rotate-left").disabled,true); assert.equal(c.el("photo-description").readOnly,true);
  c.el("photo-dialog").close(); c.click("add-photo"); c.el("upload-name").value="新視窗的未儲存內容";
  assert.equal(c.el("photo-form").elements.title.readOnly,false); assert.equal(c.el("photo-description").readOnly,false);
  write.resolve({__error:true,__status:503,error:"old unknown result"}); await saving;
  assert.equal(c.el("upload-name").value,"新視窗的未儲存內容"); assert.equal(c.run("photoEdit"),null);
  assert.equal(c.el("upload-submit").disabled,false);
});

test("an unchanged photo editor has no draft warning, but manual background edits do",async()=>{
  const c=await client(); await c.run("selectPhoto('p')"); c.click("edit-photo");
  assert.equal(c.run("hasUnsavedWork()"),false);
  c.el("photo-form").elements.people.value="未保存的人物"; assert.equal(c.run("hasUnsavedWork()"),true);
});

test("missing photo versions require a read before writing instead of silently removing concurrency protection",async()=>{
  const c=await client(); c.queue("/api/photos/p",{...detail("p"),photo:{...detail("p").photo,updated_at:""}});
  await c.run("selectPhoto('p')"); c.click("edit-photo"); await c.submit("photo-form");
  assert.equal(c.posts("/api/photos/p").length,0); assert.equal(c.el("photo-recovery").hidden,false);
});

test("local unreviewed-caption validation does not force a recovery read",async()=>{
  const c=await client(); await openVision(c,{edit:true}); c.el("photo-description").value="尚未核對";
  await c.submit("photo-form"); assert.equal(c.posts("/api/photos/p").length,0);
  assert.equal(c.run("photoEdit.reloadRequired"),false); assert.equal(c.el("photo-recovery").hidden,true);
});

test("photo recovery uses labelled native controls outside the saved-data list",()=>{
  assert.match(html,/<button id="photo-load-latest" type="button"/);
  assert.match(html,/<input id="photo-rebase-confirm" type="checkbox">/);
  assert.ok(html.includes('id="photo-recovery-status" class="quiet" role="status" aria-live="polite"'));
});

// Bounded waits, stable reminder cursors, bounded stories and target-bound ACKs.
test("restored data notice explains paused cloud and notifications without any automatic backup action",async()=>{
  const c=await client(); const before=c.calls.length;
  c.run("renderNotificationNotice({enabled:true,running:false,restore_review_required:true})");
  assert.match(c.el("reminder-notice").textContent,/還原副本尚待核對/);
  assert.match(c.el("reminder-notice").textContent,/背景整理、雲端 AI 與提醒通知暫停/);
  assert.equal(c.el("restore-review-notice").hidden,false);
  assert.match(c.el("restore-review-notice").textContent,/還原副本尚待核對/);
  assert.equal(c.calls.length,before);
  c.run("renderNotificationNotice({enabled:true,running:true})");
  assert.doesNotMatch(c.el("reminder-notice").textContent,/還原副本/);
  assert.equal(c.el("restore-review-notice").hidden,true);
});
test("backup guidance is explicit, local, unencrypted and never starts a data download",()=>{
  const markup=html.slice(html.indexOf('aria-labelledby="backup-guidance-title"'),html.indexOf('id="setup-storage-status"'));
  assert.match(markup,/先正常關閉服務/); assert.match(markup,/不覆蓋原資料/); assert.match(markup,/尚未加密/);
  assert.match(markup,/href="\/backup-help"/); assert.match(markup,/API 金鑰/);
  assert.doesNotMatch(markup,/<input[^>]*type="file"|download=/);
});
const fireWait = (c, ms) => {
  const timer = [...c.timers.values()].find(timer => timer.ms === ms);
  assert.ok(timer, `Missing ${ms}ms request deadline`); timer.fn();
};
for (const photoMode of [false,true]) {
  for (const bodyStalls of [false,true]) {
    test(`${photoMode?"photo":"general"} chat ${bodyStalls?"JSON body":"fetch"} timeout keeps the receipt and never replays`, async()=>{
      const c=await client(), late=deferred();
      if(photoMode) await c.run("selectPhoto('p')");
      const route=photoMode?"/api/photos/p/chat":"/api/chat", key=photoMode?"photo:p":"general";
      c.queue(route,bodyStalls?{__jsonPending:late.promise}:late.promise);
      c.input("合成逾時訊息"); const sending=c.submit("chat-form"); await tick();
      const original=JSON.parse(c.posts(route)[0].options.body);
      fireWait(c,90000); await sending;
      assert.equal(c.run("state.busy"),false); assert.equal(c.run("connection.writes"),0);
      assert.equal(c.el("message").value,"合成逾時訊息"); assert.match(c.el("composer-status").textContent,/逾時/);
      assert.equal(c.run(`state.pendingChats.has('${key}')`),false);
      assert.equal(c.run(`chatRequests.get('${original.request_id}').uncertain`),true);
      assert.equal(c.el("chat-receipt-panel").hidden,false); assert.equal(c.posts(route).length,1);
      assert.equal(c.posts(route)[0].options.signal.aborted,true);
      c.input("逾時後的新草稿"); late.resolve({exchange:exchange("late")}); await tick();
      assert.equal(c.el("message").value,"逾時後的新草稿"); assert.equal(c.run("state.detail.exchanges.some(row=>row.id==='late')"),false);
      assert.equal(c.posts(route).length,1); assert.equal(c.run("connection.writes"),0);
      c.queue(`/api/chat-status?request_id=${original.request_id}${photoMode?"&photo_id=p":""}`,{
        request_id:original.request_id,photo_id:photoMode?"p":null,state:"completed",
        exchange:{...exchange("receipt"),request_id:original.request_id,photo_id:photoMode?"p":null}});
      await c.click("check-chat-receipts");
      assert.equal(c.run("chatRequests.size"),0); assert.equal(c.el("message").value,"逾時後的新草稿");
      assert.equal(c.posts(route).length,1); assert.equal(c.run("state.detail.exchanges.some(row=>row.id==='receipt')"),true);
    });
  }
}

test("manual retry after chat timeout reuses the exact original request ID",async()=>{
  const c=await client(),late=deferred(); c.queue("/api/chat",late.promise,{exchange:exchange("retried")});
  c.input("原本合成訊息"); const sending=c.submit("chat-form"); await tick(); fireWait(c,90000); await sending;
  await c.submit("chat-form");
  const bodies=c.posts("/api/chat").map(row=>JSON.parse(row.options.body));
  assert.equal(bodies.length,2); assert.equal(bodies[0].request_id,bodies[1].request_id);
  assert.equal(c.run("chatRequests.size"),0); late.resolve({exchange:exchange("old")}); await tick();
  assert.equal(c.run("state.detail.exchanges.some(row=>row.id==='old')"),false);
});

test("a chat timeout after navigation preserves the new conversation draft",async()=>{
  const c=await client(),late=deferred(); c.queue("/api/chat",late.promise);
  c.input("原本合成訊息"); const sending=c.submit("chat-form"); await tick(); await c.run("selectPhoto('p')"); c.input("照片的新草稿");
  fireWait(c,90000); await sending;
  assert.equal(c.el("message").value,"照片的新草稿"); assert.equal(c.run("state.busy"),false);
  assert.equal(c.run("state.drafts.get('general')"),"原本合成訊息");
  assert.equal(c.posts("/api/chat").length,1); late.resolve({exchange:exchange("late")}); await tick();
});

test("read timeout unlocks story refresh and late response cannot replace the retry",async()=>{
  const c=await client(),late=deferred(); c.queue("/api/stories",late.promise,library(libraryGroup("fresh")));
  const loading=c.click("story-nav"); await tick(); fireWait(c,15000); await loading;
  assert.equal(c.run("storyLibrary.loading"),false); assert.equal(c.el("library-refresh").disabled,false);
  assert.match(c.el("library-list").innerHTML,/暫時讀不到/); await c.click("library-refresh");
  late.resolve(library(libraryGroup("old"))); await tick();
  assert.match(c.el("library-list").innerHTML,/合成照片 fresh/); assert.doesNotMatch(c.el("library-list").innerHTML,/合成照片 old/);
  assert.equal(c.calls.filter(row=>row.options.method==="POST").length,0);
});

test("explicit caller abort also stops a transport that ignores abort",async()=>{
  const c=await client(),late=deferred(); c.queue("/api/synthetic",late.promise);
  const pending=c.run("globalThis.probeController=new AbortController(); api('/api/synthetic',{signal:probeController.signal}).catch(error=>error.name)");
  c.run("probeController.abort()"); assert.equal(await pending,"AbortError");
  assert.equal([...c.timers.values()].filter(row=>row.ms===15000).length,0);
  late.resolve({ok:true}); await tick();
});

test("cursor reminder paging stays available when a cancellation lowers the total",async()=>{
  const c=await client();
  c.queue("/api/reminders?scope=pending&offset=0",{rows:[scheduledReminder({id:1})],total:3,next_cursor:"after-1"});
  await c.run("loadReminders()"); assert.equal(c.el("reminder-more").hidden,false);
  c.queue("/api/reminders?scope=pending&cursor=after-1",{rows:[scheduledReminder({id:2})],total:2,next_cursor:"after-2"});
  await c.click("reminder-more"); assert.equal(c.el("reminder-more").hidden,false,"Never infer end from a changed total");
  c.queue("/api/reminders?scope=pending&cursor=after-2",{rows:[scheduledReminder({id:3})],total:2,next_cursor:null});
  await c.click("reminder-more"); assert.deepEqual(Array.from(c.run("reminderPage.rows"),row=>row.id),[1,2,3]);
  assert.equal(c.el("reminder-more").hidden,true);
  assert.equal(c.calls.some(row=>/offset=[1-9]/.test(row.path)),false);
});

test("reminder cursor failure preserves loaded rows and retries only that read",async()=>{
  const c=await client(); c.queue("/api/reminders?scope=pending&offset=0",{rows:[scheduledReminder({id:1})],total:2,next_cursor:"next"});
  await c.run("loadReminders()");
  c.queue("/api/reminders?scope=pending&cursor=next",{__error:true,__status:400,error:"排序已變更，請重新整理"},{rows:[scheduledReminder({id:2})],total:2,next_cursor:null});
  await c.click("reminder-more"); assert.equal(c.run("reminderPage.cursor"),"next");
  assert.equal(c.run("reminderPage.rows.length"),1); assert.match(c.el("reminder-status").textContent,/重新整理/);
  await c.click("reminder-more"); assert.equal(c.run("reminderPage.rows.length"),2);
  assert.equal(c.calls.filter(row=>row.options.method==="POST").length,0);
});

test("reminder cursor cannot cycle or blindly fall back to offset on an old server",async()=>{
  const c=await client(); c.queue("/api/reminders?scope=pending&offset=0",{rows:[scheduledReminder()],total:2,next_cursor:"same"}); await c.run("loadReminders()");
  c.queue("/api/reminders?scope=pending&cursor=same",{rows:[scheduledReminder({id:72})],total:2,next_cursor:"same"});
  await c.click("reminder-more"); assert.equal(c.run("reminderPage.rows.length"),1);
  c.queue("/api/reminders?scope=pending&offset=0",{rows:[scheduledReminder()],total:100}); await c.run("loadReminders()");
  assert.match(c.el("reminder-status").textContent,/更新服務/);
});

const libraryPage=(groups,{total=3,photos=1,next="page-two"}={})=>({...library(...groups),story_count:total,photo_count:photos,next_cursor:next});
test("stories merge a photo across bounded pages without duplicate cards and transfer exhausted-button focus",async()=>{
  const c=await client(); c.queue("/api/stories",libraryPage([libraryGroup("p",[{...savedStory,id:"s3"},{...savedStory,id:"s2"}])]));
  await c.click("story-nav"); assert.equal(c.el("library-more").hidden,false); assert.match(c.el("library-status").textContent,/已載入 2 段/);
  c.queue("/api/stories?cursor=page-two",libraryPage([libraryGroup("p",[{...savedStory,id:"s2"},{...savedStory,id:"s1"}])],{next:null}));
  c.run("document.activeElement=$('library-more')"); await c.click("library-more");
  assert.equal(c.run("storyLibrary.groups.length"),1); assert.equal(c.run("storyLibrary.groups[0].stories.length"),3);
  assert.equal(c.el("library-more").hidden,true); assert.equal(c.el("library-list").focusCount,1);
  assert.equal((c.el("library-list").innerHTML.match(/class="library-photo"/g)||[]).length,1);
});

test("story-page error preserves the previous content and cursor for a read-only retry",async()=>{
  const c=await client(); c.queue("/api/stories",libraryPage([libraryGroup("p")])); await c.click("story-nav");
  c.queue("/api/stories?cursor=page-two",{__error:true,error:"read failed"},libraryPage([libraryGroup("p",[{...savedStory,id:"s2"}])],{next:null}));
  await c.click("library-more"); assert.equal(c.run("storyLibrary.cursor"),"page-two"); assert.match(c.el("library-status").textContent,/暫時無法更新/);
  assert.match(c.el("library-list").innerHTML,/合成故事/); await c.click("library-more");
  assert.equal(c.run("storyLibrary.groups[0].stories.length"),2);
  assert.equal(c.calls.filter(row=>row.options.method==="POST").length,0);
});

test("duplicate story-page clicks are single flight and navigation retires their response",async()=>{
  const c=await client(),late=deferred(); c.queue("/api/stories",libraryPage([libraryGroup("p")])); await c.click("story-nav");
  c.queue("/api/stories?cursor=page-two",late.promise); const paging=c.click("library-more"); await c.click("library-more");
  assert.equal(c.calls.filter(row=>row.path==="/api/stories?cursor=page-two").length,1);
  await c.run("selectGeneral()"); c.input("新頁面的草稿"); late.resolve(libraryPage([libraryGroup("late")],{next:null})); await paging;
  assert.equal(c.el("message").value,"新頁面的草稿"); assert.doesNotMatch(c.el("library-list").innerHTML,/合成照片 late/);
});

for(const broken of [
  {next_cursor:"page-two"}, {next_cursor:"x".repeat(2049)}, {photo_count:-1}, {limit:0}, {limit:1000},
  {groups:[],next_cursor:"page-three"}, {groups:[libraryGroup("p",Array.from({length:21},(_,i)=>({...savedStory,id:`too-many-${i}`})))]},
]) {
  test(`malformed story page preserves its current cursor (${Object.keys(broken)[0]} ${JSON.stringify(broken).slice(0,45)})`,async()=>{
    const c=await client(); c.queue("/api/stories",libraryPage([libraryGroup("p")])); await c.click("story-nav");
    c.queue("/api/stories?cursor=page-two",{...libraryPage([libraryGroup("q")],{next:null}),...broken});
    await c.click("library-more"); assert.equal(c.run("storyLibrary.cursor"),"page-two"); assert.equal(c.run("storyLibrary.groups[0].photo.id"),"p");
  });
}

for(const changes of [{id:"q"},{updated_at:""},{notes:null},{notes:"x".repeat(2001)},{rotation:45},{visual_description:null}]) {
  test(`photo edit rejects mismatched or incomplete ACK (${Object.keys(changes)[0]}) without closing or claiming success`,async()=>{
    const c=await client(); await openVision(c,{edit:true}); c.el("photo-form").elements.notes.value="我的編輯草稿";
    c.queue("/api/photos/p",{photo:{...uploaded("p"),...changes}}); await c.submit("photo-form");
    assert.equal(c.el("photo-dialog").open,true); assert.equal(c.el("photo-form").elements.notes.value,"我的編輯草稿");
    assert.equal(c.run("photoEdit.reloadRequired"),true); assert.equal(c.el("upload-submit").disabled,true);
    assert.doesNotMatch(c.el("toast-message").textContent||"",/成功儲存/); assert.equal(c.posts("/api/photos/p").length,1);
    assert.equal(c.calls.some(row=>row.path==="/api/photos/q"),false);
  });
}
