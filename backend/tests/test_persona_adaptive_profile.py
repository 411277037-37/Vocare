import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from app import persona_adaptive_profile as adaptive, persona_agent_runtime as runtime, reply_preview
from app.config import settings
from app.conversation_analysis import analyze
from app.database import transaction
from app.models import ConversationProfile, Message, PersonaAgentDecision, PersonaAgentState
from app.persona_agent_store import PersonaAgentStore
from app.schemas import AuthUser
from app.services import AuthorizationError, VoCareService
from tests.test_persona_agent_store import sample


def timeline(now, pair, *, changes=0, interval=1, topic=False, transient=False):
    rows=[]
    for index in range(24+changes):
        at=now-timedelta(days=(33-index)*interval)
        phrase="慢慢說喔"
        inbound="今天看到一株新芽。"
        if index>=24:
            phrase="不用多講" if transient else "挺有意思"
        if topic and index%3==0:
            phrase="讓我陪你"
            inbound="今天有些孤單，想跟你聊。"
        reply=180 if index>=24 else 20
        def append(role,text,stamp,**values):
            item=Message(id=len(rows)+1,senior_id=pair[0],family_member_id=pair[1],source="human",
                         sender_role=role,content=text,created_at=stamp,**values)
            rows.append(item)
            return item.id
        parent=append("senior",inbound,at)
        for offset in (0,2):
            append("family","媽媽，"+phrase+"。",at+timedelta(seconds=reply+offset),
                   reply_to_message_id=parent if not offset else None,
                   input_duration_ms=3000 if index>=24 else 6000,input_method="keyboard")
    return rows


def calculate(rows,pair,now,*,allowed=True):
    values=analyze(rows,timing_allowed=allowed,include_unknown=False)
    adaptive.add_adaptive_profiles(values,rows,pair,timing_allowed=allowed,as_of=now)
    return values


def phrase_weights(profile):
    return {item["text"]:item["weight"] for item in profile["language_profile"]["adaptive"]["family"]["phrases"]}


def insert_sessions(db, rows):
    ids={}
    for row in rows:
        if row.reply_to_message_id:
            row.reply_to_message_id=ids[row.reply_to_message_id]
        external_id=row.id
        row.id=None
        db.add(row)
        db.flush()
        ids[external_id]=row.id


def test_adaptation_stability_low_frequency_and_context():
    now=datetime.now(timezone.utc)
    pair=(515,516)
    initial=calculate(timeline(now,pair),pair,now)
    burst=calculate(timeline(now,pair,changes=1,transient=True),pair,now)
    durable=calculate(timeline(now,pair,changes=8),pair,now)
    weekly=calculate(timeline(now,pair,changes=8,interval=7),pair,now-timedelta(days=10))
    assert phrase_weights(initial)=={"慢慢說喔":1}
    assert phrase_weights(burst)=={"慢慢說喔":pytest.approx(.99)}
    assert phrase_weights(durable)=={"挺有意思":.6,"慢慢說喔":.4}
    assert phrase_weights(weekly)["挺有意思"]==.6
    assert adaptive.behavior_overrides(weekly)[1]=={}
    snapshot=durable["language_profile"]["adaptive"]
    assert snapshot["diagnostics"]["phrases"]["recent_weight"]==.6
    assert snapshot["diagnostics"]["phrases"]["persistence"]==5
    contextual=calculate(timeline(now,pair,changes=8,topic=True),pair,now)
    emotional=adaptive.for_generation(contextual,"emotional")["language_profile"]["authenticated_submission"]["family"]
    daily=adaptive.for_generation(contextual,"life_update")["language_profile"]["authenticated_submission"]["family"]
    assert "讓我陪你" in str(emotional["context_preferences"])
    assert "讓我陪你" not in str(daily)
    short_rows=timeline(now,pair)[-6:]
    short=calculate(short_rows,pair,now,allowed=False)
    assert adaptive.behavior_overrides(short)==({}, {})
    assert adaptive.for_generation(short,"life_update") is short


def test_active_prior_survives_gap_and_model_exception_uses_baseline(monkeypatch):
    now=datetime.now(timezone.utc)
    pair=(525,526)
    rows=timeline(now-timedelta(days=60),pair,changes=8)
    before=calculate(rows,pair,now-timedelta(days=60))
    resumed=timeline(now,pair,changes=8)[-3:]
    for row in resumed:
        row.id+=1000
        if row.reply_to_message_id:
            row.reply_to_message_id+=1000
        if row.sender_role=="family":
            row.content="媽媽，不用多講。"
    after=calculate(rows+resumed,pair,now)
    assert phrase_weights(after)==phrase_weights(before)
    assert after["language_profile"]["adaptive"]["diagnostics"]["phrases"]["confidence"]=="low"
    def broken(*args,**kwargs):
        raise ValueError("synthetic failure")
    monkeypatch.setattr(adaptive.m4,"dynamic",broken)
    fallback=calculate(rows,pair,now)
    assert fallback["language_profile"]["adaptive"]["status"]=="model_error"
    assert adaptive.for_generation(fallback,"life_update") is fallback
    assert adaptive.behavior_overrides(fallback)[1]["median"]==180


def test_postgres_switch_and_worker_use_adaptive_profile(sample,monkeypatch):
    store,factory,pair,actor,original=sample
    now=datetime.now(timezone.utc)
    service=VoCareService(factory)
    user=AuthUser(account_id=actor,email="fictional@example.com",name="虛構家屬",role="family",
                  profile_id=pair[1],is_active=True,created_at=now)
    rows=timeline(now,pair,changes=8)
    with transaction(factory) as db:
        db.get(Message,original).created_at=now-timedelta(days=90)
        insert_sessions(db,rows)
        for source in ("ai_generated","ai_assisted","template","unknown"):
            db.add(Message(senior_id=pair[0],family_member_id=pair[1],source=source,sender_role="family",
                           content="隔離詞彙",created_at=now-timedelta(hours=7)))
        inbound=Message(senior_id=pair[0],family_member_id=pair[1],source="human",sender_role="senior",
                        content="今天看到花園開了新花。",created_at=now-timedelta(hours=5))
        db.add(inbound);db.flush()
        message_id=inbound.id
    options={"recent":20,"examples":5,"search":180}
    assert store.refresh_profiles(pair,actor,runtime.build_interaction)
    old=service.reply_preview_context(user,*pair,message_id,**options)
    restarted=PersonaAgentStore(factory,enabled=True)
    assert restarted.refresh_profiles(pair,actor,runtime.build_interaction,adaptive=True)
    assert not store.refresh_profiles(pair,actor,runtime.build_interaction,adaptive=True)
    new=service.reply_preview_context(user,*pair,message_id,**options)
    assert old["profile"]["profile_version"]==1 and new["profile"]["profile_version"]==2
    assert old["profile"]["sample_count"]==new["profile"]["sample_count"]==98
    assert phrase_weights(new["profile"])=={"挺有意思":.6,"慢慢說喔":.4}
    assert "隔離詞彙" not in str(new["profile"]["language_profile"])
    inputs=[(message_id,new["current"]["content"],"human")]
    messages=["那片花園聽起來很有意思。"]
    assert runtime._response_delay(old,inputs,messages,adaptive=False)==30
    assert runtime._response_delay(new,inputs,messages,adaptive=True)==120
    assert runtime._scheduler(new,adaptive=True).profile.reply_seconds==180
    baseline=reply_preview.model_payload(old)
    projected=reply_preview.model_payload(runtime._generation_context(new,adaptive=True))
    assert baseline["profiles"]["language_profile"]["family"]["phrases"][0]["text"]=="慢慢說喔"
    assert projected["profiles"]["language_profile"]["family"]["phrases"][0]["text"]=="挺有意思"
    assert projected["profiles"]["behavior_profile"]["family"]["explicit_reply_seconds"]["median"]==180
    labels=runtime.interaction.classify(new["current"]["content"])
    strategy=runtime.build_interaction(old,pair).predict(labels,"S2")[1]
    assert runtime.build_interaction(new,pair).predict(labels,"S2")[1]==strategy

    # Capture the actual worker request and planned delay. These doubles do not
    # measure language quality or exercise a remote model.
    model=AsyncMock(return_value=reply_preview.NaturalReply(intent="life_update",messages=messages,confidence=.8))
    review=AsyncMock(return_value=reply_preview.SafetyReview(decision="allow",issues=[]))
    monkeypatch.setattr(reply_preview,"request_natural",model)
    monkeypatch.setattr(reply_preview,"request_review",review)
    enabled=replace(settings,persona_agent_enabled=True,persona_agent_adaptive_profiles=True,openai_api_key="synthetic")
    asyncio.run(runtime.tick_pair(service,enabled,user,pair))
    assert model.await_args.args[0]["profiles"]==projected["profiles"]
    assert model.await_args.args[0]["strategy"]==strategy
    job=store.recover(pair,actor)["decisions"][0]
    assert job["status"]=="review" and job["due_at"]==new["current"]["created_at"]+timedelta(hours=4)
    assert store.status(pair,actor,family=True)["draft"]["messages"]==messages
    with transaction(factory) as db:
        decision=db.get(PersonaAgentDecision,job["id"])
        assert decision.metadata_snapshot["first_delay"]==pytest.approx(120,abs=1)
        assert decision.metadata_snapshot["decision_trace"]["profile_version"]==2
    assert not store.refresh_profiles(pair,actor,runtime.build_interaction,adaptive=False)
    store.takeover(pair,actor)
    assert store.recover(pair,actor)=={"status":"human_active","decisions":[]}
    assert store.refresh_profiles(pair,actor,runtime.build_interaction,adaptive=False)
    with transaction(factory) as db:
        profile=db.get(ConversationProfile,pair)
        assert profile.profile_version==1 and "adaptive" not in profile.language_profile
    assert store.refresh_profiles(pair,actor,runtime.build_interaction,adaptive=True)
    assert store.status(pair,actor,family=True)["status"]=="human_active"
    service.message_data_consent(user,*pair,{"personalization_analysis":False})
    with pytest.raises(AuthorizationError):
        store.refresh_profiles(pair,actor,runtime.build_interaction,adaptive=True)
    with transaction(factory) as db:
        assert db.get(ConversationProfile,pair) is None and db.get(PersonaAgentState,pair) is None


@pytest.mark.parametrize("interval",[1,7],ids=["daily","weekly"])
def test_postgres_worker_updates_m4_after_new_sessions(sample,interval):
    _,factory,pair,actor,original=sample
    now=datetime.now(timezone.utc)
    service=VoCareService(factory)
    user=AuthUser(account_id=actor,email="fictional@example.com",name="虛構家屬",role="family",
                  profile_id=pair[1],is_active=True,created_at=now)
    options=replace(settings,persona_agent_enabled=True,persona_agent_adaptive_profiles=True,openai_api_key="")
    batches=(
        timeline(now,pair,interval=interval),
        timeline(now,pair,changes=1,interval=interval,transient=True)[-3:],
        timeline(now,pair,changes=9,interval=interval)[25*3:],
    )
    # The transient session remains in the all-time anchor once outside the
    # recent window. Its vocabulary stays out of the user-facing candidates.
    expected=({"慢慢說喔":1},{"慢慢說喔":pytest.approx(.99)},{"挺有意思":.6,"慢慢說喔":.384})
    for rows,weights in zip(batches,expected):
        with transaction(factory) as db:
            db.get(Message,original).created_at=now-timedelta(days=365)
            insert_sessions(db,rows)
        asyncio.run(runtime.tick_pair(service,options,user,pair))
        with transaction(factory) as db:
            profile=db.get(ConversationProfile,pair)
            assert phrase_weights({"language_profile":profile.language_profile})==weights
            version=profile.analyzed_at
        restarted=PersonaAgentStore(factory,enabled=True)
        assert not restarted.refresh_profiles(pair,actor,runtime.build_interaction,adaptive=True)
        with transaction(factory) as db:
            assert db.get(ConversationProfile,pair).analyzed_at==version
    with transaction(factory) as db:
        result=db.get(ConversationProfile,pair).behavior_profile["adaptive"]["m2"]
        if interval==1:
            assert result["explicit_reply_seconds"]["median"]==180
        else:
            assert result["confidence"]=="low" and result["explicit_reply_seconds"]=={}
