"use client";
import {useEffect, useRef, useState} from "react";
import {loadLinkedFamily, type LinkedFamily} from "./family-contact-settings";
import {vocareApi, type ApiSession} from "./vocare-api";
type Props = {session:ApiSession;seniorId:number;onBack:()=>void};
export function FamilyHelpRequest(props: Props) {
  return <HelpRequest key={`${props.session.role}:${props.session.profileId}:${props.seniorId}`} {...props} />;
}
function HelpRequest({session,seniorId,onBack}: Props) {
  const [families,setFamilies]=useState<LinkedFamily[]>([]);
  const [selected,setSelected]=useState<number|null>(null);
  const [ready,setReady]=useState(false);
  const [status,setStatus]=useState("");
  const [busy,setBusy]=useState(false);
  const [done,setDone]=useState(false);
  const lock=useRef(false); const generation=useRef(0);
  useEffect(()=>{const requestGeneration=generation;const epoch=++requestGeneration.current;let current=true;void loadLinkedFamily(session,seniorId).then(rows=>{if(!current)return;setFamilies(rows);setSelected(rows.find(r=>r.link.emergency_priority===1)?.id??rows.find(r=>r.link.emergency_priority===2)?.id??null);setReady(true);}).catch(()=>{if(current)setStatus("暫時無法取得家人資料，請直接聯絡身邊的人。");});return()=>{current=false;if(requestGeneration.current===epoch)++requestGeneration.current;};},[session,seniorId]);
  const target=families.find(row=>row.id===selected);
  async function send(){
    if(!target||lock.current||done)return;
    const epoch=generation.current;
    const current=()=>generation.current===epoch;
    lock.current=true;setBusy(true);setStatus("正在記錄求助…");
    let recorded=false;
    let sent=false;
    let denied=false;
    // Safety recording is independent of message authorization and delivery.
    try {
      await vocareApi.createCheckIn(session,{senior_id:seniorId,status:"need_help",help_type:"family_assistance",note:"本人請求指定家人前來協助"});
      recorded=true;
    } catch { /* The request may have reached the server; never blindly resend. */ }
    if(!current())return;
    try {
      const link=await vocareApi.familyLink(session,seniorId,target.id);
      if(!current())return;
      denied=!link.can_use_messages;
      if(!denied){
        await vocareApi.createMessage(session,{senior_id:seniorId,family_member_id:target.id,sender_role:"senior",content:"我需要協助，請來幫我。",template_key:"family_help"});
        sent=true;
      }
    } catch { /* Never expose raw server errors or claim delivery. */ }
    if(!current())return;
    setDone(true);setBusy(false);lock.current=false;
    setStatus(recorded && sent
      ? `已記錄求助，並已傳送訊息給${target.name}（不代表已讀或已撥號）`
      : recorded
        ? denied ? `求助已記錄，但目前無法傳送訊息給${target.name}，請直接聯絡身邊的人`
          : "求助已記錄，但無法確認家人是否收到，請直接聯絡身邊的人"
        : sent ? `訊息已傳送給${target.name}，但無法確認求助紀錄是否保存，請直接聯絡身邊的人`
          : "無法確認求助紀錄及訊息是否送出，請直接聯絡身邊的人");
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
