"use client";
import { useEffect, useRef, useState } from "react";
import { vocareApi, VoCareApiError, type ApiSession, type PersonaAgentAction, type PersonaAgentStatus } from "./vocare-api";

export function PersonaAgentControls({session, seniorId, familyId}: {
  session: ApiSession; seniorId: number; familyId: number;
}) {
  const [status,setStatus] = useState<PersonaAgentStatus | null>(null);
  const [notice,setNotice] = useState("");
  const [busy,setBusy] = useState(false);
  const [edit,setEdit] = useState<{id:string; revision:number; values:string[]} | null>(null);
  const feedbackKeys = useRef(new Map<string,string>());
  const token = useRef(0);
  const pending = useRef(false);
  useEffect(() => {
    let active = true;
    const load = async () => {
      if (pending.current) return;
      const version = token.current;
      try {
        const result = await vocareApi.personaAgent(session,seniorId,familyId);
        if (active && version === token.current && !pending.current) setStatus(result);
      } catch (error) {
        if (active && version === token.current && error instanceof VoCareApiError && [401,403,404].includes(error.status)) {
          setStatus(null); setEdit(null);
        }
      }
    };
    void load();
    const timer = window.setInterval(() => void load(),5000);
    return () => { active=false; ++token.current; pending.current=false; window.clearInterval(timer); };
  },[session,seniorId,familyId]);

  async function act(action: PersonaAgentAction) {
    if (pending.current) return;
    pending.current=true;
    const version=++token.current;
    setBusy(true); setNotice("");
    try {
      const next=await vocareApi.personaAgent(session,seniorId,familyId,action);
      if (version===token.current) { setStatus(next); setEdit(null); }
    } catch (error) {
      if (version===token.current) {
        if (error instanceof VoCareApiError && [401,403,404].includes(error.status)) {
          setStatus(null); setEdit(null);
        } else setNotice(error instanceof VoCareApiError && error.status===503
          ? "真實模型尚未配置。" : "目前無法完成操作，請重新核對草稿或稍後再試。");
      }
    } finally {
      if (version===token.current) { setBusy(false); pending.current=false; }
    }
  }

  if (!status) return null;
  const stoppedBySenior=status.status==="senior_stopped";
  const needsFamily=status.status==="human_required";
  const active=!["disabled","human_active","human_required","senior_stopped"].includes(status.status);
  const draft=status.draft;
  const edited = draft && edit?.id===draft.id && edit.revision===draft.revision ? edit.values : null;
  function giveFeedback(outcome: NonNullable<PersonaAgentAction["outcome"]>) {
    if (!status?.delivered) return;
    const id=status.delivered;
    const key=`${id}:${outcome}`;
    const feedback=feedbackKeys.current.get(key) ?? crypto.randomUUID();
    feedbackKeys.current.set(key,feedback);
    void act({action:"feedback",decision_id:id,feedback_id:feedback,outcome});
  }
  return <>
    {needsFamily && <p role="status">{session.role==="family" ? "有留言需要你本人處理。" : "等待家屬本人回覆。"}</p>}
    <details>
    <summary>個人化 AI 代理{status.demo ? "（Demo 模擬）" : ""}</summary>
    <p>雙方已同意歷史檢索、個人化分析與代理預覽。授權可在留言資料使用設定撤回。</p>
    <p>{stoppedBySenior || needsFamily || status.status==="human_active" ? "等待真人回覆" : active ? "代理已啟用，留言須經家屬核准" : "代理未啟用"}</p>
    {notice && <p role="alert">{notice}</p>}
    <fieldset disabled={busy}>
      {session.role==="senior" ? stoppedBySenior
        ? <button type="button" onClick={()=>void act({action:"allow"})}>允許家屬重新啟用代理</button>
        : <button type="button" onClick={()=>void act({action:"stop"})}>停止 AI 聊天，等待真人</button> : <>
        <button type="button" disabled={stoppedBySenior} onClick={()=>void act({action:active?"disable":"enable"})}>{active?"停用代理":"啟用代理"}</button>
        <button type="button" onClick={()=>void act({action:"takeover"})}>真人接管</button>
        {draft && <div>
          <strong>待確認回覆</strong>
          {edited ? edited.map((text,index)=><label key={index}>第 {index+1} 段
            <textarea value={text} maxLength={220} onChange={event=>setEdit({id:draft.id,revision:draft.revision,values:edited.map((old,i)=>i===index?event.target.value:old)})} />
          </label>) : draft.messages.map((text,index)=><p key={index}>{text}</p>)}
          <button type="button" onClick={()=>setEdit({id:draft.id,revision:draft.revision,values:draft.messages})}>修改</button>
          <button type="button" onClick={()=>void act({action:"approve",decision_id:draft.id,
            revision:draft.revision,digest:draft.digest,messages:edited??undefined})}>核准回覆</button>
          <button type="button" onClick={()=>void act({action:"reject",decision_id:draft.id})}>拒絕</button>
        </div>}
        {status.delivered && <div><strong>已送達回覆的策略回饋</strong>
          {(["endorse","endorse_edit","change_strategy","reject"] as const).map((outcome,index)=>
            <button type="button" key={outcome} onClick={()=>giveFeedback(outcome)}>
              {["策略合適","認同策略但修改文字","希望更換策略","策略不合適"][index]}
            </button>)}
        </div>}
      </>}
    </fieldset>
    </details>
  </>;
}
