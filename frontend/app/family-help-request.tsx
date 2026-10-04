"use client";
import {useEffect, useRef, useState} from "react";
import {loadLinkedFamily, type LinkedFamily} from "./family-contact-settings";
import {vocareApi, type ApiSession} from "./vocare-api";
export function FamilyHelpRequest({session,seniorId,onBack}:{session:ApiSession;seniorId:number;onBack:()=>void}) {
  const [families,setFamilies]=useState<LinkedFamily[]>([]);
  const [selected,setSelected]=useState<number|null>(null);
  const [ready,setReady]=useState(false);
  const [status,setStatus]=useState("");
  const [busy,setBusy]=useState(false);
  const [done,setDone]=useState(false);
  const lock=useRef(false); const alive=useRef(true);
  useEffect(()=>{alive.current=true;let current=true;void loadLinkedFamily(session,seniorId).then(rows=>{if(!current)return;setFamilies(rows);setSelected(rows.find(r=>r.link.emergency_priority===1)?.id??rows.find(r=>r.link.emergency_priority===2)?.id??null);setReady(true);}).catch(()=>{if(current)setStatus("暫時無法取得家人資料，請直接聯絡身邊的人。");});return()=>{current=false;alive.current=false;};},[session,seniorId]);
  const target=families.find(row=>row.id===selected);
  async function send(){
    if(!target||lock.current||done)return;
    lock.current=true;setBusy(true);setStatus("正在記錄求助…");let recorded=false;
    try {
      const link=await vocareApi.familyLink(session,seniorId,target.id);
      if(!link.can_use_messages){setStatus("尚未開啟與這位家人的留言分享，請先到家人與分享設定調整，或直接聯絡身邊的人。");return;}
      await vocareApi.createCheckIn(session,{senior_id:seniorId,status:"need_help",help_type:"family_assistance",note:"本人請求指定家人前來協助"});recorded=true;
      await vocareApi.createMessage(session,{senior_id:seniorId,family_member_id:target.id,sender_role:"senior",content:"我需要協助，請來幫我。"});
      if(alive.current){setDone(true);setStatus(`已通知${target.name}（求助留言已送出，不代表已讀）`);}
    } catch {if(alive.current){setDone(recorded);setStatus(recorded?"求助已記錄，但無法確認家人是否收到，請直接聯絡身邊的人":"無法確認求助是否已記錄，請直接聯絡身邊的人。");}}
    finally {lock.current=false;if(alive.current)setBusy(false);}
  }
  return <div className="family-settings">
    <p>若有危急症狀，請立即自行撥打 119 或請身邊的人協助；本頁不會真正撥號。</p>
    {ready && <label>請選擇要通知的家人<select disabled={busy||done} value={selected??""} onChange={event=>{setSelected(event.target.value?Number(event.target.value):null);setStatus("");}}><option value="">請選擇家人</option>{families.map(row=><option key={row.id} value={row.id}>{row.name}{row.relationship_label?`（${row.relationship_label}）`:""}</option>)}</select></label>}
    {ready&&!families.length&&<p>目前沒有已連結的家人，請直接聯絡身邊的人。</p>}
    {target&&<p>將通知{target.link.emergency_priority===1?"主要緊急聯絡人":target.link.emergency_priority===2?"備用緊急聯絡人":"你選擇的家人"}：{target.name}{target.relationship_label?`（${target.relationship_label}）`:""}。</p>}
    <button disabled={!target||busy||done} onClick={()=>void send()}>確認通知家人</button>
    <p role="status" aria-live="polite">{status}</p><button disabled={busy} onClick={onBack}>返回求助選項</button>
  </div>;
}
