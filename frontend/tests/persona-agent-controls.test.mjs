import assert from "node:assert/strict";
import test from "node:test";
import { Window } from "happy-dom";
import { clientModuleUrl } from "./client-modules.mjs";
const window=new Window();
Object.assign(globalThis,{window,document:window.document,IS_REACT_ACT_ENVIRONMENT:true});
const {act,createElement}=await import("react");
const {createRoot}=await import("react-dom/client");
const {PersonaAgentControls}=await import(await clientModuleUrl("../app/persona-agent-controls.tsx"));
const draft={id:"test-draft",revision:4,digest:"digest",messages:["虛構草稿"]};

for (const role of ["family","senior"]) test(`persona controls for ${role}`,async()=>{
  const host=document.createElement("div");document.body.append(host);
  const root=createRoot(host);
  const oldFetch=globalThis.fetch;
  const requests=[];
  globalThis.fetch=async(url,options)=>{
    assert.match(url,/\/messages\/persona-agent\/3\/8$/);
    if (options?.method==="POST") requests.push(JSON.parse(options.body));
    return Response.json({status:"waiting",draft:role==="family"?draft:null,delivered:null,demo:true});
  };
  try {
    await act(async()=>root.render(createElement(PersonaAgentControls,{session:{role,profileId:role==="family"?8:3,
      accessToken:"fixture"},seniorId:3,familyId:8})));
    assert.match(host.textContent,/Demo 模擬/);
    if(role==="family"){
      await act(async()=>[...host.querySelectorAll("button")].find(b=>b.textContent==="核准回覆").click());
      assert.deepEqual(requests,[{action:"approve",decision_id:draft.id,revision:4,digest:"digest"}]);
    } else {
      assert.doesNotMatch(host.textContent,/虛構草稿/);
      await act(async()=>host.querySelector("button").click());
      assert.deepEqual(requests,[{action:"stop"}]);
    }
  } finally {
    await act(async()=>root.unmount());host.remove();globalThis.fetch=oldFetch;
  }
});

test("human handoff is visible without opening the control panel",async()=>{
  const host=document.createElement("div");document.body.append(host);
  const root=createRoot(host);
  const oldFetch=globalThis.fetch;
  globalThis.fetch=async()=>Response.json({status:"human_required",draft:null,delivered:null,demo:false});
  try {
    await act(async()=>root.render(createElement(PersonaAgentControls,{session:{role:"family",profileId:8,
      accessToken:"fixture"},seniorId:3,familyId:8})));
    assert.equal(host.querySelector("[role=status]").textContent,"有留言需要你本人處理。");
    assert.equal(host.querySelector("details").open,false);
  } finally {
    await act(async()=>root.unmount());host.remove();globalThis.fetch=oldFetch;
  }
});
