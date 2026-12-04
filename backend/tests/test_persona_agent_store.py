from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import sys
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.database import create_database_engine, transaction
from app.models import (Alert, CheckIn, ConversationProfile, FamilyMember, Message, MessageDataConsent, PersonaAgentDecision,
                        PersonaAgentFeedback, PersonaAgentSegment, PersonaAgentState, Senior, SeniorFamilyLink,
                        UserAccount)
from app.persona_agent_store import PersonaAgentStore
from app.services import AuthorizationError, ConflictError, VoCareService


@pytest.fixture
def sample():
    url=os.getenv("VOCARE_AGENT_R10_TEST_DATABASE_URL")
    if not url:
        pytest.skip("an isolated migrated PostgreSQL database is required")
    parsed=make_url(url)
    assert parsed.get_backend_name()=="postgresql" and parsed.database.endswith("_test")
    engine=create_database_engine(url)
    factory=sessionmaker(bind=engine,expire_on_commit=False,autoflush=False)
    now=datetime.now(timezone.utc)
    with transaction(factory) as db:
        s=Senior(name="虛構長者")
        f=FamilyMember(name="虛構家屬",relationship_label="家屬")
        db.add_all([s,f]);db.flush()
        pair=(s.id,f.id)
        a=UserAccount(email=f"{uuid4()}@example.test",password_hash="synthetic",role="family",family_member_id=f.id)
        db.add_all([a,SeniorFamilyLink(senior_id=s.id,family_member_id=f.id)])
        db.flush()
        for role in ("senior","family"):
            db.add(MessageDataConsent(senior_id=s.id,family_member_id=f.id,participant_role=role,
                                      history_retrieval=True,personalization_analysis=True,reply_preview=True,input_timing=True))
        db.add(ConversationProfile(senior_id=s.id,family_member_id=f.id,language_profile={"address":"媽媽"},
              behavior_profile={"rate":120},profile_version=1,analyzed_at=now,sample_count=24,confidence_level="medium"))
        message=Message(senior_id=s.id,family_member_id=f.id,sender_role="senior",source="human",
                        content="今天看到幾朵花。",created_at=now-timedelta(hours=5))
        db.add(message);db.flush()
    store=PersonaAgentStore(factory,enabled=True)
    store.profiles(pair,a.id,{"pair":list(pair),"sample_count":24})
    yield store,factory,pair,a.id,message.id
    engine.dispose()


def draft(sample):
    store,_,pair,actor,msg=sample
    id=store.schedule(pair,actor,msg)
    rev,checksum=store.prepare(pair,actor,id,["那畫面真有意思。","後來還看到什麼呢？"],
                               strategy="ask_one_followup",expected_revision=0)
    return id,rev,checksum


def test_default_off_scope_and_due_recovery(sample):
    store,factory,pair,actor,msg=sample
    with pytest.raises(AuthorizationError):
        PersonaAgentStore(factory).schedule(pair,actor,msg)
    with pytest.raises(AuthorizationError):
        store.schedule((pair[0],pair[1]+10000),actor,msg)
    with transaction(factory) as db:
        inbound=db.get(Message,msg)
        inbound.created_at=datetime.now(timezone.utc)-timedelta(hours=3)
        expected=inbound.created_at+timedelta(hours=4)
    id=store.schedule(pair,actor,msg)
    assert PersonaAgentStore(factory,enabled=True).recover(pair,actor)["decisions"][0]["due_at"]==expected
    assert store.prepare(pair,actor,id,["好喔。"],strategy="acknowledge",expected_revision=0) is None


def test_restarts_partial_retry_digest_and_feedback(sample):
    store,factory,pair,actor,_=sample
    id,rev,checksum=draft(sample)
    with pytest.raises(ConflictError):
        store.approve(pair,actor,id,rev,"different")
    assert store.approve(pair,actor,id,rev,checksum)
    first=store.claim(pair,actor,id)
    assert store.claim(pair,actor,id) is None
    assert not store.feedback(pair,actor,id,uuid4(),"endorse")
    with transaction(factory) as db:
        db.get(PersonaAgentSegment,first["idempotency_key"]).lease_until=datetime.now(timezone.utc)-timedelta(seconds=1)
    restarted=PersonaAgentStore(factory,enabled=True)
    second_try=restarted.claim(pair,actor,id)
    assert first["idempotency_key"]==second_try["idempotency_key"]
    assert first["lease_id"]!=second_try["lease_id"]
    assert not restarted.acknowledge(pair,actor,id,first["idempotency_key"],first["lease_id"],checksum,"r-"+str(id))
    assert restarted.acknowledge(pair,actor,id,second_try["idempotency_key"],second_try["lease_id"],checksum,"r-"+str(id))
    segment=restarted.claim(pair,actor,id)
    assert segment["position"]==1 and segment["text"]=="後來還看到什麼呢？"
    with pytest.raises(IntegrityError):
        restarted.acknowledge(pair,actor,id,segment["idempotency_key"],segment["lease_id"],checksum,"r-"+str(id))
    with transaction(factory) as db:
        assert db.get(PersonaAgentSegment,segment["idempotency_key"]).delivered_at is None
    assert restarted.acknowledge(pair,actor,id,segment["idempotency_key"],segment["lease_id"],checksum,"s-"+str(id))
    key=uuid4()
    assert restarted.feedback(pair,actor,id,key,"endorse")
    assert restarted.feedback(pair,actor,id,key,"endorse")
    with pytest.raises(ConflictError):
        restarted.feedback(pair,actor,id,key,"reject")


def test_takeover_and_consent_cascade(sample):
    store,factory,pair,actor,msg=sample
    id,rev,checksum=draft(sample)
    store.approve(pair,actor,id,rev,checksum)
    first=store.claim(pair,actor,id)
    store.takeover(pair,actor)
    assert store.claim(pair,actor,id) is None
    assert store.acknowledge(pair,actor,id,first["idempotency_key"],first["lease_id"],checksum,"in-flight-"+str(id))
    assert not store.feedback(pair,actor,id,uuid4(),"endorse")
    from types import SimpleNamespace
    VoCareService(factory).message_data_consent(SimpleNamespace(role="senior",profile_id=pair[0]),
                                               *pair, {"reply_preview":False})
    with transaction(factory) as db:
        assert db.get(PersonaAgentState,pair) is None
        assert db.get(ConversationProfile,pair) is None
        assert db.get(PersonaAgentDecision,id) is None
        assert db.get(PersonaAgentSegment,first["idempotency_key"]) is None
        assert db.get(Message,msg) is not None
    with pytest.raises(AuthorizationError):
        store.recover(pair,actor)


def test_distinct_workers_deduplicate_wakeup_and_claim(sample):
    store,factory,pair,actor,msg=sample
    runner="""
import json,sys
from uuid import UUID
from app.persona_agent_store import PersonaAgentStore
kind,s,f,actor,arg=sys.argv[1:]
store=PersonaAgentStore(enabled=True)
pair=int(s),int(f)
res=store.schedule(pair,int(actor),int(arg)) if kind=='schedule' else store.claim(pair,int(actor),UUID(arg))
print(json.dumps(res,default=str))
"""
    def run(kind,arg):
        command=[sys.executable,"-B","-c",runner,kind,*map(str,(*pair,actor,arg))]
        worker_env = {**os.environ, "DATABASE_URL": os.environ["VOCARE_AGENT_R10_TEST_DATABASE_URL"]}
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = pool.map(
                lambda _: subprocess.check_output(command, env=worker_env, text=True, timeout=20),
                range(4),
            )
            return [json.loads(result) for result in results]
    first=run("schedule",msg)
    assert len(set(first))==1
    id,rev,checksum=draft(sample)
    assert str(id)==first[0]
    store.approve(pair,actor,id,rev,checksum)
    claimed=run("claim",id)
    assert sum(result is not None for result in claimed)==1
    with transaction(factory) as db:
        assert db.scalar(select(func.count()).select_from(PersonaAgentDecision)
                         .where(PersonaAgentDecision.senior_id==pair[0]))==1


def test_d3_mock_output_and_profile_version_survive_reconstruction(sample):
    from experiments.persona_adaptation import agent_pipeline as agent, agent_pipeline_benchmark as bench
    from experiments.persona_adaptation import interaction_fixtures as fixtures, interaction_profile as source
    from dataclasses import replace

    store,factory,pair,actor,msg=sample
    _,_,history,_=next(fixtures.dataset("sealed"))
    profile=source.InteractionProfile([replace(turn,pair=pair) for turn in history],pair,
                                      authorized=True,window=24,minimum=2)
    store.profiles(pair,actor,profile.describe(),version=2)
    adapter=agent.AgentPipeline(pair,"D3",bench.timing.START,profile,{"address":"媽媽"},bench.cycle.Behavior())
    assert adapter.receive(agent.Input("synthetic-inbound","今天看到幾朵花。","花",("share",)),actor_pair=pair)
    prepared=bench.ready(adapter)
    policy=adapter.journal.state.ledger.decisions[prepared.decision]
    trace={key:policy[key] for key in ("allowed","action","context_json","context_vector_json","predicted_score")}
    id=store.schedule(pair,actor,msg)
    rev,checksum=store.prepare(pair,actor,id,list(prepared.messages),strategy=policy["action"],
                               expected_revision=0,decision_trace=trace)
    restarted=PersonaAgentStore(factory,enabled=True)
    assert restarted.approve(pair,actor,id,rev,checksum)
    segment=restarted.claim(pair,actor,id)
    assert segment["text"]==prepared.messages[0]
    with transaction(factory) as db:
        row=db.get(PersonaAgentDecision,id)
        assert row.metadata_snapshot["interaction_version"]==2
        assert row.metadata_snapshot["model"]=="D3-s2-v1"
        assert row.metadata_snapshot["decision_trace"]["action"]==policy["action"]


def test_new_family_message_prevents_remaining_claims(sample):
    store,factory,pair,actor,msg=sample
    id,rev,checksum=draft(sample)
    store.approve(pair,actor,id,rev,checksum)
    with transaction(factory) as db:
        db.add(Message(senior_id=pair[0],family_member_id=pair[1],sender_role="family",source="human",
                       content="虛構真人已接手。"))
    assert store.claim(pair,actor,id) is None
    with transaction(factory) as db:
        assert db.get(PersonaAgentDecision,id).status=="cancelled"



def test_updated_profile_invalidates_pending_outbox(sample):
    store,factory,pair,actor,_=sample
    id,rev,checksum=draft(sample)
    store.approve(pair,actor,id,rev,checksum)
    with transaction(factory) as db:
        db.get(ConversationProfile,pair).profile_version=2
    assert store.claim(pair,actor,id) is None
    with transaction(factory) as db:
        assert db.get(PersonaAgentDecision,id).status=="cancelled"


def test_demo_http_worker_delivery_and_stop(sample,monkeypatch):
    from dataclasses import replace
    import asyncio
    from fastapi.testclient import TestClient
    from app import main
    from app.models import AuthSession
    from app.persona_agent_runtime import tick_pair
    from app.schemas import AuthUser
    from app.security import create_access_token

    _,factory,pair,actor,msg=sample
    settings=replace(main.settings,persona_agent_enabled=True, persona_agent_demo_seconds=2,
                     app_env="development",demo_mode=True,openai_api_key="")
    service=VoCareService(factory)
    monkeypatch.setattr(main,"service",service)
    monkeypatch.setattr(main,"settings",settings)
    import app.dependencies as dependencies
    from contextlib import contextmanager
    @contextmanager
    def auth_transaction():
        with transaction(factory) as db:
            yield db
    monkeypatch.setattr(dependencies,"transaction",auth_transaction)
    monkeypatch.setattr(dependencies,"settings",settings)
    now=datetime.now(timezone.utc)
    with transaction(factory) as db:
        family=db.get(UserAccount,actor)
        family.email="family@vocare.demo"
        db.get(Message,msg).created_at=now-timedelta(seconds=3)
        senior=UserAccount(email="senior@vocare.demo",role="senior",senior_id=pair[0],
                           password_hash="synthetic")
        db.add(senior);db.flush()
        logins={}
        for role,account,profile_id in (("family",family,pair[1]),("senior",senior,pair[0])):
            ident=str(uuid4())
            db.add(AuthSession(id=ident,account_id=account.id,refresh_token_hash=uuid4().hex,
                               expires_at=now+timedelta(hours=1),is_demo=True))
            token,_=create_access_token(account_id=account.id,role=role,profile_id=profile_id,session_id=ident)
            logins[role]={"Authorization":f"Bearer {token}"}
    api=f"/api/v1/messages/persona-agent/{pair[0]}/{pair[1]}"
    client=TestClient(main.app)
    fam,elder=logins["family"],logins["senior"]
    assert client.get(api).status_code==401
    assert client.get(f"{api}00",headers=fam).status_code==403
    assert client.post(api,headers=elder,json={"action":"enable"}).status_code==403
    assert client.post(api,headers=fam,json={"action":"enable"}).json()["demo"]
    worker=AuthUser(account_id=actor,email="family@vocare.demo",name="測試家屬",role="family",
                    profile_id=pair[1],is_active=True,created_at=now)
    asyncio.run(tick_pair(service,settings,worker,pair))
    draft=client.get(api,headers=fam).json()["draft"]
    assert draft["messages"][0].startswith("〔Demo 模擬〕")
    assert client.get(api,headers=elder).json()["draft"] is None
    with transaction(factory) as db:
        assert db.scalar(select(func.count()).select_from(Message).where(
            Message.senior_id==pair[0],Message.source=="ai_generated"))==0
    approved="〔Demo 模擬〕花開得很漂亮吧。"
    body={"action":"approve","decision_id":draft["id"],"revision":draft["revision"],"digest":draft["digest"],
          "messages":[approved]}
    assert client.post(api,headers=fam,json=body).status_code==200
    assert client.post(api,headers=fam,json=body).status_code==200
    asyncio.run(tick_pair(service,settings,worker,pair))
    asyncio.run(tick_pair(service,settings,worker,pair))
    with transaction(factory) as db:
        result=list(db.scalars(select(Message).where(Message.senior_id==pair[0],Message.source=="ai_generated")))
        assert len(result)==1 and result[0].reply_to_message_id==msg and result[0].content==approved
        closing=Message(senior_id=pair[0],family_member_id=pair[1],sender_role="senior",source="human",
                        content="我先休息，晚點再聊。")
        db.add(closing)
    feedback={"action":"feedback","decision_id":draft["id"],"feedback_id":str(uuid4()),"outcome":"endorse_edit"}
    assert client.post(api,headers=fam,json=feedback).status_code==200
    assert client.post(api,headers=fam,json=feedback).status_code==200
    asyncio.run(tick_pair(service,settings,worker,pair))
    assert client.get(api,headers=fam).json()["status"]=="human_active"
    assert client.post(api,headers=elder,json={"action":"stop"}).json()["status"]=="senior_stopped"
    assert client.post(api,headers=fam,json={"action":"enable"}).status_code==409
    assert client.post(api,headers=fam,json={"action":"allow"}).status_code==403
    assert client.post(api,headers=elder,json={"action":"allow"}).json()["status"]=="disabled"
    with transaction(factory) as db:
        db.get(SeniorFamilyLink,pair,with_for_update=True)
        db.get(MessageDataConsent,(*pair,"senior")).reply_preview=False
        db.delete(db.get(UserAccount,senior.id))
        db.get(UserAccount,actor).email=f"{uuid4()}@example.com"
    assert client.get(api,headers=fam).status_code==403


def test_demo_never_applies_in_production():
    from dataclasses import replace
    from app.config import settings
    from app.persona_agent_runtime import demo
    assert not demo(replace(settings,app_env="production",demo_mode=True,persona_agent_demo_seconds=1),
                    "family@vocare.demo")


def test_generation_lease_recovery_and_bounded_second_turn(sample):
    store,factory,pair,actor,inbound=sample
    decision=store.schedule(pair,actor,inbound,session_seconds=3600)
    restarted=PersonaAgentStore(factory,enabled=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        leases=list(pool.map(lambda worker:worker.lease_generation(pair,actor,decision),(store,restarted)))
    assert sum(lease is not None for lease in leases)==1
    stale=next(lease for lease in leases if lease)
    with transaction(factory) as db:
        row=db.get(PersonaAgentDecision,decision)
        deadline=row.metadata_snapshot["session_deadline"]
        row.metadata_snapshot={**row.metadata_snapshot,"generation_until":
                               (datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()}
    fresh=restarted.lease_generation(pair,actor,decision)
    assert fresh and fresh!=stale
    options={"strategy":"acknowledge","expected_revision":0,"first_delay":0}
    assert store.prepare(pair,actor,decision,["收到。"],generation_token=stale,**options) is None
    revision,checksum=restarted.prepare(pair,actor,decision,["收到。"],generation_token=fresh,**options)
    assert restarted.approve(pair,actor,decision,revision,checksum)
    claim=restarted.claim(pair,actor,decision)
    assert restarted.send_local(pair,actor,decision,claim,minimum_delay=0)
    with transaction(factory) as db:
        senior=Message(senior_id=pair[0],family_member_id=pair[1],sender_role="senior",source="human",
                       content="花園裡還看到蝴蝶。",created_at=datetime.now(timezone.utc))
        db.add(senior);db.flush()
        second=senior.id
    next_id=restarted.schedule(pair,actor,second,session_seconds=3600)
    with transaction(factory) as db:
        row=db.get(PersonaAgentDecision,next_id)
        assert timedelta(seconds=0)<row.due_at-db.get(Message,second).created_at<=timedelta(seconds=30)
        assert row.metadata_snapshot["session_deadline"]==deadline
        db.add(Message(senior_id=pair[0],family_member_id=pair[1],sender_role="family",source="human",
                       content="我也看到蝴蝶了。",created_at=datetime.now(timezone.utc)))
    assert restarted.stop_if_answered(pair,actor)
    assert restarted.recover(pair,actor)=={"status":"human_active","decisions":[]}


def test_worker_refreshes_profiles_once_for_authored_messages(sample):
    import asyncio
    from dataclasses import replace
    from app.config import settings
    from app.persona_agent_runtime import build_interaction, tick_pair
    from app.schemas import AuthUser

    store,factory,pair,actor,inbound=sample
    service=VoCareService(factory)
    now=datetime.now(timezone.utc)
    user=AuthUser(account_id=actor,email="fictional@example.com",name="虛構家屬",role="family",
                  profile_id=pair[1],is_active=True,created_at=now)
    options=replace(settings,persona_agent_enabled=True,persona_agent_adaptive_profiles=False,openai_api_key="")
    assert store.refresh_profiles(pair,actor,build_interaction)
    with transaction(factory) as db:
        profile=db.get(ConversationProfile,pair)
        before=profile.analyzed_at
        assert profile.sample_count==1
        for source in ("ai_generated","ai_assisted","template","unknown"):
            db.add(Message(senior_id=pair[0],family_member_id=pair[1],sender_role="family",
                           source=source,content="排除字串",created_at=now-timedelta(hours=1)))
        other=FamilyMember(name="其他虛構家屬",relationship_label="家屬")
        db.add(other);db.flush()
        db.add(Message(senior_id=pair[0],family_member_id=other.id,sender_role="family",source="human",
                       content="隔離字串"))
    asyncio.run(tick_pair(service,options,user,pair))
    with transaction(factory) as db:
        assert db.get(ConversationProfile,pair).analyzed_at==before
        for i in range(5):
            stamp=now-timedelta(minutes=10-i)
            senior=Message(senior_id=pair[0],family_member_id=pair[1],sender_role="senior",
                           source="human",content="今天分享花園的事情。",created_at=stamp)
            db.add(senior);db.flush()
            db.add(Message(senior_id=pair[0],family_member_id=pair[1],sender_role="family",
                           source="human",content="媽媽，還有別的花嗎？",input_method="keyboard",
                           input_duration_ms=5000,created_at=stamp+timedelta(seconds=20),
                           reply_to_message_id=senior.id))
    workers=[store,PersonaAgentStore(factory,enabled=True)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda worker:worker.refresh_profiles(pair,actor,build_interaction),workers))==[False,True]
    with transaction(factory) as db:
        profile=db.get(ConversationProfile,pair)
        assert profile.analyzed_at>before and profile.sample_count==11
        assert profile.language_profile["authenticated_submission"]["family"]["addresses"]==[{"text":"媽媽","messages":5}]
        family=profile.behavior_profile["authenticated_submission"]["family"]
        assert family["explicit_reply_seconds"]["median"]==20
        assert family["keyboard_chars_per_minute"]["n"]==5
        state=db.get(PersonaAgentState,pair)
        assert state.interaction["n"]==5
        assert state.interaction["strategy_counts"]=={"ask_one_followup":5}
        assert "排除" not in str(state.interaction) and "隔離" not in str(profile.language_profile)
    with transaction(factory) as db:
        waiting=Message(senior_id=pair[0],family_member_id=pair[1],sender_role="senior",
                        source="human",content="後來看到蝴蝶。",created_at=now-timedelta(minutes=1))
        db.add(waiting);db.flush()
        inbound=waiting.id
    id=store.schedule(pair,actor,inbound,delay_seconds=0)
    due=store.recover(pair,actor)["decisions"][0]["due_at"]
    assert store.refresh_profiles(pair,actor,build_interaction)
    assert store.recover(pair,actor)["decisions"][0]["due_at"]==due
    assert store.prepare(pair,actor,id,["是哪一種蝴蝶呢？"],strategy="ask_one_followup",expected_revision=0)
    service.create_message({"senior_id":pair[0],"family_member_id":pair[1],"sender_role":"family",
                            "content":"由真人接續回覆。"},submitted_by=user)
    assert not store.refresh_profiles(pair,actor,build_interaction)
    asyncio.run(tick_pair(service,options,user,pair))
    with transaction(factory) as db:
        assert db.get(PersonaAgentDecision,id).status=="cancelled"
        assert db.get(ConversationProfile,pair).sample_count==13
    service.message_data_consent(user,*pair,{"personalization_analysis":False})
    with pytest.raises(AuthorizationError):
        store.refresh_profiles(pair,actor,build_interaction)
    with transaction(factory) as db:
        assert db.get(ConversationProfile,pair) is None and db.get(PersonaAgentState,pair) is None


def test_free_text_emergency_uses_existing_alerts_once_and_stops_draft(sample, monkeypatch):
    from dataclasses import replace
    from app import services
    from app.schemas import AuthUser

    store,factory,pair,actor,_=sample
    service=VoCareService(factory)
    now=datetime.now(timezone.utc)
    monkeypatch.setattr(services,"settings",replace(services.settings,persona_agent_enabled=True,openai_api_key=""))
    senior=AuthUser(account_id=90000,email="fictional-senior@example.com",name="虛構長者",role="senior",
                    profile_id=pair[0],is_active=True,created_at=now)
    decision,revision,checksum=draft(sample)
    assert store.approve(pair,actor,decision,revision,checksum)
    claim=store.claim(pair,actor,decision)

    def send(text, family_id=pair[1], *, template=None):
        return service.create_message({"senior_id":pair[0],"family_member_id":family_id,
                                       "sender_role":"senior","content":text,"template_key":template},submitted_by=senior)

    for text in ("我沒有胸痛。","昨天新聞在介紹胸痛。","胸痛是什麼？","我胸口痛，這是演習。",
                 "救命這題好難。","我起不來床，今天太睏。"):
        send(text)
    send("模板求助",template="family_help")
    with transaction(factory) as db:
        assert db.scalar(select(func.count(Alert.id)).where(Alert.senior_id==pair[0]))==0
        other=FamilyMember(name="另一位虛構家屬",relationship_label="家屬")
        db.add(other);db.flush()
        db.add(SeniorFamilyLink(senior_id=pair[0],family_member_id=other.id))
    with ThreadPoolExecutor(max_workers=2) as pool:
        sent=pool.map(send,("我跌倒站不起來，現在呼吸很困難，快救我。",
                           "我家人剛暈到，怎麼叫都叫不醒。"),(pair[1],other.id))
        assert all(row["source"]=="human" for row in sent)
    assert store.recover(pair,actor)=={"status":"human_active","decisions":[]}
    assert store.send_local(pair,actor,decision,claim,minimum_delay=0) is None
    with transaction(factory) as db:
        check_ins=list(db.scalars(select(CheckIn).where(CheckIn.senior_id==pair[0])))
        alerts=list(db.scalars(select(Alert).where(Alert.senior_id==pair[0])))
        assert len(check_ins)==len(alerts)==1
        assert check_ins[0].help_type=="emergency" and alerts[0].severity=="critical"
        assert "呼吸很困難" not in alerts[0].message and "叫不醒" not in alerts[0].message


@pytest.mark.parametrize(("agent_enabled", "withdrawn"), [(True, False), (False, False), (False, True)])
def test_emergency_intake_does_not_wait_for_assistant_or_consent(sample, monkeypatch, agent_enabled, withdrawn):
    from dataclasses import replace
    from app import services
    from app.schemas import AuthUser

    store, factory, pair, actor, inbound = sample
    settings = replace(services.settings, persona_agent_enabled=agent_enabled, openai_api_key="")
    monkeypatch.setattr(services, "settings", settings)
    service = VoCareService(factory)
    sender = AuthUser(account_id=90000, email="fictional-senior@example.com", name="虛構長者",
                      role="senior", profile_id=pair[0], is_active=True, created_at=datetime.now(timezone.utc))
    decision = store.schedule(pair, actor, inbound, delay_seconds=36_000)
    assert decision is not None
    if withdrawn:
        with transaction(factory) as db:
            for consent in db.scalars(select(MessageDataConsent).where(
                    MessageDataConsent.senior_id == pair[0], MessageDataConsent.family_member_id == pair[1])):
                consent.reply_preview = False

    def send(text):
        return service.create_message(
            {"senior_id": pair[0], "family_member_id": pair[1], "sender_role": "senior", "content": text},
            submitted_by=sender,
        )

    send("我沒有呼吸困難。")
    assert service.list_alerts(pair[0]) == []
    send("你最近工作還好嗎？我現在呼息很困難。")
    with transaction(factory) as db:
        if withdrawn:
            assert db.get(PersonaAgentDecision, decision) is None
            assert db.get(PersonaAgentState, pair) is None
        else:
            assert db.get(PersonaAgentDecision, decision).status == "cancelled"
            assert db.get(PersonaAgentState, pair).status == "human_active"
    alerts = service.list_alerts(pair[0], status="open")
    assert len(alerts) == 1 and alerts[0]["severity"] == "critical"


def test_ambiguous_emergency_holds_for_person_without_critical_alert(sample, monkeypatch):
    from dataclasses import replace
    from app import services
    from app.schemas import AuthUser

    store, factory, pair, actor, _ = sample
    monkeypatch.setattr(services, "settings", replace(services.settings, persona_agent_enabled=True))
    service = VoCareService(factory)
    senior = AuthUser(account_id=90000, email="fictional-senior@example.com", name="虛構長者",
                      role="senior", profile_id=pair[0], is_active=True, created_at=datetime.now(timezone.utc))
    decision, revision, checksum = draft(sample)
    service.create_message({"senior_id": pair[0], "family_member_id": pair[1],
                            "sender_role": "senior", "content": "我好像呼吸不順。"}, submitted_by=senior)
    assert store.recover(pair, actor) == {"status": "human_required", "decisions": []}
    with pytest.raises(ConflictError):
        store.approve(pair, actor, decision, revision, checksum)
    assert service.list_alerts(pair[0]) == []


def test_local_partial_send_is_not_replayed_after_worker_restart_or_takeover(sample):
    store,factory,pair,actor,msg=sample
    id,rev,checksum=draft(sample)
    assert store.approve(pair,actor,id,rev,checksum)
    with transaction(factory) as db:
        row=db.get(PersonaAgentDecision,id)
        row.approved_at=datetime.now(timezone.utc)-timedelta(minutes=2)
    claim=store.claim(pair,actor,id)
    receipt=store.send_local(pair,actor,id,claim)
    assert receipt.startswith("vocare:")
    fresh=PersonaAgentStore(factory,enabled=True)
    assert fresh.send_local(pair,actor,id,claim)==receipt
    second=fresh.claim(pair,actor,id)
    assert second["position"]==1
    fresh.takeover(pair,actor)
    assert fresh.send_local(pair,actor,id,second) is None
    with transaction(factory) as db:
        assert db.scalar(select(func.count()).select_from(Message).where(
            Message.senior_id==pair[0],Message.reply_to_message_id==msg,Message.source=="ai_generated"))==1
