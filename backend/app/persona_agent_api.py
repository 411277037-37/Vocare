"""HTTP adapter. Pair and actor are derived from existing authenticated users."""
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.persona_agent_store import PersonaAgentStore


class AgentAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["enable","disable","approve","reject","takeover","stop","allow","feedback"]
    decision_id: UUID | None = None
    revision: int | None = None
    digest: str | None = None
    messages: list[str] | None = Field(default=None,max_length=3)
    feedback_id: UUID | None = None
    outcome: Literal["endorse","endorse_edit","change_strategy","reject"] | None = None


def dispatch(service,settings,user,pair,payload=None):
    if not settings.persona_agent_enabled:
        raise HTTPException(404,"尚未開放個人化代理")
    from app.persona_agent_runtime import build_interaction, demo_pair
    if (user.role,user.profile_id) not in {("family",pair[1]),("senior",pair[0])}:
        raise HTTPException(403,"無權管理其他對話")
    store=PersonaAgentStore(service.session_factory,enabled=True)
    family=user.role=="family"
    actor=user.account_id
    mode=demo_pair(service,settings,pair)
    initial=store.status(pair,actor,family=family)
    if payload:
        if (not family and payload.action not in {"stop","allow"} or family and payload.action=="allow"):
            raise HTTPException(403,"此操作限家屬本人")
        action=payload.action
        if action=="enable":
            if initial["status"]=="senior_stopped":
                raise HTTPException(409,"長者已停止代理，須由長者重新開放")
            if not mode and not settings.openai_api_key.strip():
                raise HTTPException(503,"真實生成未配置，無法啟用")
            if initial["status"] in {"disabled","human_active","human_required"}:
                store.refresh_profiles(pair,actor,build_interaction,initialize=True,
                                       adaptive=settings.persona_agent_adaptive_profiles)
                store.control(pair,actor,"resume")
        elif action=="disable":
            store.control(pair,actor,"disabled")
        elif action in {"takeover","stop","allow"}:
            store.stop(pair,actor,senior=not family,allow=action=="allow")
        else:
            id=payload.decision_id
            if id is None:
                raise HTTPException(422,"缺少決策識別")
            if action=="reject":
                store.control(pair,actor,"reject",id)
            elif action=="feedback":
                if not payload.feedback_id or not payload.outcome:
                    raise HTTPException(422,"缺少明確回饋")
                if not store.feedback(pair,actor,id,payload.feedback_id,payload.outcome):
                    raise HTTPException(409,"決策未完整送達")
            else:
                if payload.revision is None or not payload.digest:
                    raise HTTPException(422,"缺少草稿版本或摘要")
                revision,checksum=payload.revision,payload.digest
                if payload.messages is not None:
                    revision,checksum=store.edit(pair,actor,id,revision,checksum,payload.messages)
                if not store.approve(pair,actor,id,revision,checksum):
                    raise HTTPException(409,"草稿已失效")
        initial=store.status(pair,actor,family=family)
    return {**initial,"demo":mode}
