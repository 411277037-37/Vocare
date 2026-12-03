"""Opt-in, human-reviewed D3 worker. Demo never uses non-demo accounts."""
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import re
from time import monotonic

from sqlalchemy import select, tuple_

from app import reply_preview as preview
from app.database import transaction
from app.models import Message, PersonaAgentState, UserAccount
from app.persona_adaptive_profile import behavior_overrides, for_generation
from app.persona_agent_intents import BLOCKING_ROUTES, message_route, redirect_issue
from app.persona_agent_store import PAUSED, PersonaAgentStore
from app.schemas import AuthUser
from app.services import AuthorizationError, ConflictError
from experiments.persona_adaptation import interaction_profile as interaction
from experiments.persona_adaptation.chat_cycle import SessionScheduler, Settings, from_profile

CYCLE = Settings()
FIRST_REPLY_SECONDS = 4 * 60 * 60
MAX_REPLY_PACING_SECONDS = 120

STYLE = {
    "comfort":r"不好受|辛苦|難受", "invite_to_share":r"慢慢說|多說一點",
    "advise":r"可以先|建議", "humor":r"哈哈|😂|好笑",
    "ask_one_followup":r"[？?]", "switch_topic":r"換個話題",
}


def demo(settings, email):
    return (settings.app_env=="development" and settings.demo_mode and
            settings.persona_agent_demo_seconds>0 and str(email)=="family@vocare.demo")


def demo_pair(service, settings, pair):
    if not demo(settings,"family@vocare.demo"):
        return False
    with transaction(service.session_factory) as db:
        senior = db.scalar(select(UserAccount.id).where(
            UserAccount.senior_id==pair[0],UserAccount.email=="senior@vocare.demo"))
        family = db.scalar(select(UserAccount.id).where(
            UserAccount.family_member_id==pair[1],UserAccount.email=="family@vocare.demo"))
        return bool(senior and family)


def build_interaction(context,pair,*,window=24):
    turns=[]
    for a,b in zip(history := context["older"]+context["recent"], history[1:]):
        if ((a["sender_role"],b["sender_role"])!=("senior","family") or
                (b["created_at"]-a["created_at"]).total_seconds()>1800):
            continue
        actions=tuple(key for key,pattern in STYLE.items() if re.search(pattern,b["content"]))
        if not actions:
            actions=("acknowledge",) if len(b["content"])<=12 else ("answer_briefly",)
        turns.append(interaction.Turn(pair,(str(a["id"]),str(b["id"])),b["id"],a["content"],b["content"],"",
                                     frozenset(interaction.classify(a["content"])),actions,b["source"],a["source"]))
    return interaction.InteractionProfile(turns,pair,authorized=True,window=window,minimum=2)


def retrieve_interaction_turns(profile, labels):
    return [turn for turn in profile.turns
            if turn.labels & labels and preview.safe_context_text(turn.senior)][-5:]


def _scheduler(context, *, adaptive=False):
    times=[m["created_at"] for m in context["older"]+context["recent"] if m["source"]=="human"]
    count=bool(times)+sum((b-a).total_seconds()>1800 for a,b in zip(times,times[1:]))
    profile=context["profile"] or {}
    metrics,explicit=behavior_overrides(profile) if adaptive else ({},{})
    family=profile.get("behavior_profile",{}).get("authenticated_submission",{}).get("family",{})
    projected={"behavior_profile":{"authenticated_submission":{"family":{**family,**metrics}}}}
    behavior=from_profile(projected,session_count=count,
                          history_seconds=(times[-1]-times[0]).total_seconds() if times else 0,
                          explicit_reply=explicit or None,
                          config=CYCLE)
    gap=metrics.get("chat_gap_hours",{}).get("median")
    if gap and gap > 0:
        behavior=replace(behavior,sessions_per_week=168/gap,
                         confidence={**behavior.confidence,"frequency":"supported"})
    return SessionScheduler(behavior,CYCLE)


def _response_delay(context, inputs, messages, *, adaptive):
    scheduler=_scheduler(context,adaptive=adaptive)
    speed=scheduler.profile.typing_cpm or CYCLE.default_typing_cpm
    read=60*sum(len(content) for _,content,_ in inputs)/CYCLE.reading_cpm
    pause=max(CYCLE.min_reply_gap,read+CYCLE.thinking_seconds+60*sum(map(len,messages))/speed)
    _,explicit=behavior_overrides(context["profile"]) if adaptive else ({},{})
    if explicit and scheduler.profile.reply_seconds:
        pause=max(pause,min(MAX_REPLY_PACING_SECONDS,scheduler.profile.reply_seconds))
    return pause


def _generation_context(context, *, adaptive):
    if not adaptive:
        return context
    profile=for_generation(context["profile"],preview.classify(context["current"]["content"]))
    metrics,explicit=behavior_overrides(profile)
    if not metrics and not explicit:
        return {**context,"profile":profile}
    behavior=profile["behavior_profile"]
    baseline=behavior["authenticated_submission"]
    family={**baseline.get("family",{}),**metrics}
    if explicit:
        family["explicit_reply_seconds"]=explicit
    return {**context,"profile":{**profile,"behavior_profile":{
        **behavior,"authenticated_submission":{**baseline,"family":family}}}}


def _recent_conversation(store, pair, actor, current):
    with transaction(store.factory) as db:
        store._guard(db,pair,actor)
        rows=list(db.scalars(select(Message).where(Message.senior_id==pair[0],Message.family_member_id==pair[1],
            tuple_(Message.created_at,Message.id)<(current["created_at"],current["id"]),
            Message.source.in_(("human","ai_generated"))).order_by(
            Message.created_at.desc(),Message.id.desc()).limit(20)))
        return [{"role":r.sender_role,"text":r.content[:500],"source":r.source}
                for r in reversed(rows) if preview.safe_context_text(r.content)]


async def tick_pair(service,settings,user,pair):
    store=PersonaAgentStore(service.session_factory,enabled=settings.persona_agent_enabled)
    current=store.recover(pair,user.account_id)
    if current["status"] in {"disabled","senior_stopped"}:
        return
    answered=store.stop_if_answered(pair,user.account_id)
    adaptive=settings.persona_agent_adaptive_profiles
    await asyncio.to_thread(store.refresh_profiles,pair,user.account_id,build_interaction,adaptive=adaptive)
    if answered or current["status"] in PAUSED:
        return
    inputs,oldest,route=store.pending_inputs(pair,user.account_id)
    if route in BLOCKING_ROUTES:
        store.takeover(pair,user.account_id,required=route=="human_required")
        return
    mode=demo_pair(service,settings,pair)
    if not mode and not settings.openai_api_key.strip():
        return
    options={"recent":20,"examples":5,"search":180}
    if not current["decisions"] and oldest:
        initial=service.reply_preview_context(user,*pair,inputs[0][0],**options)
        store.schedule(pair,user.account_id,oldest,
                       delay_seconds=settings.persona_agent_demo_seconds if mode else FIRST_REPLY_SECONDS,
                       session_seconds=_scheduler(initial,adaptive=adaptive).duration,idle_seconds=CYCLE.idle_timeout)
        current=store.recover(pair,user.account_id)
    for job in current["decisions"]:
        if job["status"]=="approved":
            claim=store.claim(pair,user.account_id,job["id"])
            if claim:
                store.send_local(pair,user.account_id,job["id"],claim,minimum_delay=0 if mode else 30)
            continue
        if job["status"]!="waiting" or not inputs:
            continue
        if job["due_at"]>datetime.now(timezone.utc):
            continue
        lease=store.lease_generation(pair,user.account_id,job["id"])
        if lease is None:
            continue
        context=service.reply_preview_context(user,*pair,inputs[0][0],**options)
        profile=build_interaction(context,pair)
        labels=interaction.classify(inputs[0][1])
        if route=="redirect":
            weights,bundle={"switch_topic":1},("switch_topic",)
        else:
            weights,bundle,_=profile.predict(labels,"S2")
        action=next(iter(sorted(weights,key=lambda key:(-weights[key],key))),"acknowledge")
        payload=preview.model_payload(_generation_context(context,adaptive=adaptive))
        payload["strategy"]=bundle
        payload["recent_messages"]=_recent_conversation(store,pair,user.account_id,context["current"])
        payload["examples"]=[{"senior":t.senior,"family":t.family}
                             for t in retrieve_interaction_turns(profile,labels)]
        if route=="redirect":
            payload.update(intent_hint="casual",redirect_unknown_status=True,examples=[],
                           current_message="長者關心無法確認的家屬私人近況。請簡短承接這份關心，再自然轉到安全話題。")
            payload["recent_messages"]=[row for row in payload["recent_messages"]
                if message_route(row["text"],row["source"])=="general" and not redirect_issue([row["text"]])]
        started=monotonic()
        if mode:
            messages=["〔Demo 模擬〕收到，謝謝分享。"]
        else:
            service.reply_preview_context(user,*pair,inputs[0][0],**options,expected_token=context["token"])
            try:
                reply=await preview.request_natural(payload)
                unsafe=(reply.intent in preview.FIXED or reply.intent=="closing"
                        or preview.local_issue(reply.messages,reply.intent,payload["recent_messages"])
                        or route=="redirect" and redirect_issue(reply.messages))
                if not unsafe:
                    service.reply_preview_context(user,*pair,inputs[0][0],**options,expected_token=context["token"])
                    review=await preview.request_review(payload,reply)
                    unsafe=review.decision!="allow" or bool(review.issues)
            except preview.ReplyPreviewError:
                if route!="redirect":
                    raise
                unsafe=True
            if unsafe:
                if route=="redirect":
                    store.takeover(pair,user.account_id,required=True)
                else:
                    store.control(pair,user.account_id,"disabled")
                return
            service.reply_preview_context(user,*pair,inputs[0][0],**options,expected_token=context["token"])
            messages=reply.messages
        pause=_response_delay(context,inputs,messages,adaptive=adaptive)
        trace={"allowed":list(weights) or ["acknowledge"],"action":action,"labels":sorted(labels),
               "demo":mode,"last_inbound_id":inputs[0][0],
               "profile_version":(context["profile"] or {}).get("profile_version"),"intent_route":route}
        store.prepare(pair,user.account_id,job["id"],messages,strategy=action,expected_revision=job["revision"],
                      decision_trace=trace,first_delay=0 if mode else max(0,pause-(monotonic()-started)),
                      generation_token=lease)


async def tick(service,settings):
    with transaction(service.session_factory) as db:
        accounts=list(db.execute(select(PersonaAgentState.senior_id,PersonaAgentState.family_member_id,UserAccount)
            .join(UserAccount,UserAccount.family_member_id==PersonaAgentState.family_member_id)
            .where(UserAccount.is_active.is_(True),PersonaAgentState.status.not_in(("disabled","senior_stopped")))))
    for senior,family,account in accounts:
        user=AuthUser(account_id=account.id,email=account.email,name="代理工作程序",role="family",
                      profile_id=family,is_active=True,created_at=account.created_at)
        try:
            await tick_pair(service,settings,user,(senior,family))
        except (AuthorizationError,ConflictError,preview.ReplyPreviewError):
            continue
        except Exception:
            import logging
            logging.getLogger(__name__).warning("persona_agent_pair_failed")
