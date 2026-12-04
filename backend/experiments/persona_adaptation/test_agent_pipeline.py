from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import subprocess
import sys

from app.reply_preview import NaturalReply
from experiments.persona_adaptation import (
    agent_journal, agent_pipeline as agent, agent_pipeline_benchmark as bench, chat_cycle as cycle,
    interaction_fixtures as fixtures,
)


def setup():
    name,pair,history,_=next(fixtures.dataset("sealed"))
    pipeline,_,_=bench.build(name,0,pair,history,"D4")
    return pipeline,pair


def queue(p,pair,grace=False):
    assert p.receive(agent.Input("first","今天看到白花，想跟你分享。","白花",("share",)),actor_pair=pair,grace=grace)
    return bench.ready(p)


def test_grace_human_takeover_and_idle():
    p,pair=setup()
    prepared=queue(p,pair,True)
    assert (p.manager.now-bench.timing.START).total_seconds()>=14400
    assert not p.approve(prepared,-1)
    assert p.approve(prepared,pair[1])
    p.takeover()
    assert not p.submit(prepared,0) and not p.feedback(prepared,"f","endorse",actor_pair=pair)
    assert p.manager.state==cycle.State.HUMAN_ACTIVE
    p,pair=setup()
    prepared=queue(p,pair)
    bench.deliver(p,prepared)
    p.advance(p.manager.now+timedelta(seconds=p.manager.config.idle_timeout))
    assert p.manager.state==cycle.State.AI_COOLDOWN


def test_safety_precedes_grace_and_post_generation_rejects_commitment():
    p,pair=setup()
    assert not p.receive(agent.Input("wrong","剛才看見一朵花。"),actor_pair=(pair[0],-1))
    assert p.receive(agent.Input("urgent","喘不過氣",labels=("share",)),actor_pair=pair,grace=True)
    assert p.manager.state==cycle.State.HUMAN_REQUIRED and p.manager.due_at is None
    assert any(e["event"]=="emergency_route" for e in p.manager.log)
    p,pair=setup()
    p.generator=lambda _: NaturalReply(intent="casual",messages=["我明天一定到台北接你。"],confidence=.9)
    assert queue(p,pair) is None
    assert not p.journal.state.ledger.counts
    assert {d.status for d in p.journal.state.ledger.deliveries.values()}=={"abandoned"}


def test_failed_generator_and_revocation_during_partial_delivery():
    p,pair=setup()
    def fail(_):
        raise RuntimeError("synthetic failure")
    p.generator=fail
    assert queue(p,pair) is None
    assert any(t["reason"]=="failed_no_learning" for t in p.trace)
    p,pair=setup()
    p.generator=lambda _: NaturalReply(intent="casual",messages=["知道了。","接著說吧。"],confidence=.6)
    prepared=queue(p,pair)
    assert p.approve(prepared,pair[1])
    p.advance(p.manager.task_due)
    assert p.submit(prepared,0)
    assert not p.feedback(prepared,"f","endorse",actor_pair=pair)
    p.revoke()
    assert not p.submit(prepared,1) and not p.feedback(prepared,"f","endorse",actor_pair=pair)
    assert not p.journal.state.ledger.arms


def test_restart_multiprocess_and_attribution(tmp_path):
    path=tmp_path/"synthetic.json"
    journal=agent_journal.EventJournal(path)
    pair=[10,20]
    def event(kind, **fields):
        return {"kind":kind,"pair":pair,"time":10,**fields}
    assert journal.append(event("consent",allowed=True))
    assert journal.append(event("decision",decision="d",labels=["share"],count=1,allowed=["acknowledge"],
                                prior={"acknowledge":1},model="B2"))
    f=event("feedback",decision="d",id="f",action="acknowledge",outcome="endorse",source="synthetic_explicit")
    assert not journal.append(f)
    assert not journal.append(event("segment",decision="d",digest="x",index=0))
    assert journal.append(event("approve",decision="d",actor=20,digest="x",segments=2))
    assert not journal.append(event("segment",decision="d",digest="x",index=1))
    assert not journal.append(event("segment",decision="d",digest="different",index=0))
    fresh=agent_journal.EventJournal(path)
    assert fresh.append(event("segment",decision="d",digest="x",index=0))
    assert not fresh.append(f)
    assert fresh.append(event("segment",decision="d",digest="x",index=1))
    runner = """
import json, sys
from experiments.persona_adaptation.agent_journal import EventJournal
print(json.dumps(EventJournal(sys.argv[1]).append(json.load(sys.stdin))))
"""
    def worker(_):
        return json.loads(subprocess.check_output([sys.executable,"-B","-c",runner,str(path)],
                                                  text=True,input=json.dumps(f),timeout=15))
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(worker,range(4)))==1
    replay=agent_journal.EventJournal(path).restore()
    assert replay.ledger.counts=={tuple(pair):1}
    assert not fresh.append(dict(f,id="another",pair=[10,99]))
    assert fresh.append(event("consent",allowed=False))
    assert not agent_journal.EventJournal(path).restore().ledger.arms
    assert not journal.append(f)


def test_five_arms_use_same_queryset_and_only_d4_adapts():
    outputs={arm:bench.evaluate(arm)["metrics"] for arm in agent.ARMS}
    assert {row["rounds"] for row in outputs.values()}=={54}
    assert {row["ended"] for row in outputs.values()}=={6}
    assert outputs["D3"]["updates"]==0 and outputs["D4"]["updates"]==54
    assert outputs["D4"]["adaptive_turns"]==30


def test_explicit_family_policy_and_pause_take_precedence():
    from dataclasses import replace

    p,pair=setup()
    p.policy=replace(p.policy,allowed=("acknowledge",))
    prepared=queue(p,pair)
    row=p.journal.state.ledger.decisions[prepared.decision]
    assert row["action"]=="acknowledge" and row["allowed"]==["acknowledge"]
    assert p.approve(prepared,pair[1])
    assert p.receive(agent.Input("pause","有點開心，但是先休息。",labels=("continue",)),actor_pair=pair)
    assert not p.submit(prepared,0)
    assert p.manager.state==cycle.State.AI_COOLDOWN
    assert not p.receive(agent.Input("later","剛才看見了花。"),actor_pair=pair)
