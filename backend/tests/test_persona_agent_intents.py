import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from app import persona_agent_runtime
from app.config import settings
from app.database import transaction
from app.models import Message
from app.persona_agent_intents import conversation_route, message_route, redirect_issue
from app.schemas import AuthUser
from app.services import VoCareService
from tests.test_persona_agent_store import sample


@pytest.mark.parametrize("text,expected", [
    ("你的近況怎樣？", "redirect"),
    ("你最近工作順不順利？", "redirect"),
    ("工作最近怎樣？", "redirect"),
    ("妳有沒有交往對象？", "redirect"),
    ("你的感情最近還好嗎？", "redirect"),
    ("你現在在哪裡？", "redirect"),
    ("你工作還好嗎？你明天能回家嗎？", "human_required"),
    ("週末一起吃飯嗎？", "human_required"),
    ("你可不可以借我五百？", "human_required"),
    ("這張票你要買嗎？", "human_required"),
    ("你陪我複診嗎？", "human_required"),
    ("你答應要接我，時間能不能確認？", "human_required"),
    ("妳在忙嗎？我現在喘不過氣。", "emergency"),
    ("你最近忙嗎？我想先休息，晚點再聊。", "pause"),
    ("晚安，今天先聊到這。", "close"),
    ("換個話題，陽台的花開了。", "general"),
])
def test_intent_priority(text, expected):
    assert message_route(text,"human")==expected


def test_repeat_and_output_safety():
    personal=(1,"你最近工作忙嗎？","human")
    different=(2,"妳感情最近怎樣？","human")
    follow_up=(3,"你還沒回答呢。","human")
    assert conversation_route([personal])=="redirect"
    assert conversation_route([different,personal])=="human_required"
    assert conversation_route([follow_up,personal])=="human_required"
    assert conversation_route([follow_up],followed_redirect=True)=="human_required"
    assert conversation_route([follow_up])=="general"
    assert conversation_route([(4,"需要協助","template"),different,personal])=="emergency"
    for text in ("工作挺順利的。","感情還好。","都還好，放心。"):
        assert redirect_issue([text])=="private_topic"
    assert redirect_issue(["謝謝你惦記。","你剛提到陽台的花，開了幾朵呀？"]) is None


def setup_pair(sample):
    store,factory,pair,actor,inbound=sample
    now=datetime.now(timezone.utc)
    service=VoCareService(factory)
    user=AuthUser(account_id=actor,email="fictional@example.com",name="虛構家屬",role="family",
                  profile_id=pair[1],is_active=True,created_at=now)
    config=replace(settings,persona_agent_enabled=True,persona_agent_adaptive_profiles=False,openai_api_key="")
    return store,factory,pair,actor,inbound,service,user,config


def test_single_redirect_keeps_approval_then_repeat_holds_for_family(sample,monkeypatch):
    store,factory,pair,actor,inbound,service,user,config=setup_pair(sample)
    with transaction(factory) as db:
        db.get(Message,inbound).content="你最近工作忙嗎？"
    assert store.pending_inputs(pair,actor)[2]=="redirect"
    assert asyncio.run(persona_agent_runtime.tick_pair(service,config,user,pair)) is None
    assert store.recover(pair,actor)["status"]=="idle"
    decision=store.schedule(pair,actor,inbound)
    trace={"allowed":["switch_topic"],"action":"switch_topic","intent_route":"redirect","last_inbound_id":inbound}
    with pytest.raises(ValueError):
        store.prepare(pair,actor,decision,["工作挺順利的。"],strategy="switch_topic",
                      decision_trace=trace,expected_revision=0)
    revision,checksum=store.prepare(pair,actor,decision,["謝謝你惦記，陽台的花開了嗎？"],
                                    strategy="switch_topic",decision_trace=trace,expected_revision=0,first_delay=0)
    with pytest.raises(ValueError):
        store.edit(pair,actor,decision,revision,checksum,["感情很好。"])
    assert store.claim(pair,actor,decision) is None
    assert store.approve(pair,actor,decision,revision,checksum)
    claim=store.claim(pair,actor,decision)
    assert store.send_local(pair,actor,decision,claim,minimum_delay=0)
    with transaction(factory) as db:
        db.add(Message(senior_id=pair[0],family_member_id=pair[1],sender_role="senior",source="human",
                       content="你還沒回答呢。"))
    assert store.pending_inputs(pair,actor)[2]=="human_required"
    asyncio.run(persona_agent_runtime.tick_pair(service,config,user,pair))
    assert store.status(pair,actor,family=True)["status"]=="human_required"
    assert store.recover(pair,actor)["decisions"]==[]
    from app import services
    monkeypatch.setattr(services,"settings",config)
    service.create_message({"senior_id":pair[0],"family_member_id":pair[1],"sender_role":"family",
                            "content":"由家屬本人回覆。"},submitted_by=user)
    assert store.recover(pair,actor)=={"status":"human_active","decisions":[]}


def test_important_request_while_claimed_blocks_delivery(sample):
    store,factory,pair,actor,inbound,_,_,_=setup_pair(sample)
    decision=store.schedule(pair,actor,inbound)
    revision,checksum=store.prepare(pair,actor,decision,["花開得好漂亮。"],strategy="acknowledge",
                                    expected_revision=0,first_delay=0)
    assert store.approve(pair,actor,decision,revision,checksum)
    claim=store.claim(pair,actor,decision)
    with transaction(factory) as db:
        db.add(Message(senior_id=pair[0],family_member_id=pair[1],sender_role="senior",source="human",
                       content="我想約你週末一起吃飯。"))
    assert store.send_local(pair,actor,decision,claim,minimum_delay=0) is None
    assert store.status(pair,actor,family=True)["status"]=="human_required"
