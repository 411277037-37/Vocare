"""Frozen five-arm fictional pipeline evaluation."""
import argparse
from collections import Counter
from datetime import timedelta
from pathlib import Path
from statistics import mean
from time import perf_counter

from app import conversation_analysis as ca
from experiments.persona_adaptation import (
    agent_pipeline as agent, chat_cycle as cycle, cycle_benchmark as timing, dynamic_profile as language,
    interaction_benchmark as evaluation, interaction_fixtures as fixtures, interaction_profile as interaction,
)

PARAMS = {"language_max":.6,"behavior_max":.8,"min_messages":8,"min_sessions":5,"persist":4}
# Authored preference, independent of S2. No textual judgement creates feedback.
ORACLE = {"share":"ask_one_followup","negative":"comfort","seek_advice":"advise","positive":"continue_topic"}


def ready(pipeline):
    manager = pipeline.manager
    if manager.state == cycle.State.AI_WAITING:
        pipeline.advance(manager.due_at)
    pipeline.advance(manager.now+timedelta(seconds=10))
    return pipeline.prepare()


def deliver(pipeline, prepared):
    assert pipeline.approve(prepared,pipeline.pair[1])
    for index in range(len(prepared.messages)):
        pipeline.advance(pipeline.manager.task_due)
        assert pipeline.submit(prepared,index)


def build(person, number, pair, history, arm):
    language_rows, meta, _, _, *_ = language.make_trace(
        "sealed",person,"emerging" if person=="drift" else "fixed")
    # Rebind fictional history to the same evaluated conversation.
    for row in language_rows:
        row.senior_id,row.family_member_id = pair
    observations = language.extract(language_rows,meta,pair)
    learned = language.dynamic(observations,PARAMS)
    existing = ca.analyze(language_rows,timing_allowed=True,include_unknown=False)
    profile = existing["language_profile"]["authenticated_submission"]["family"]
    behavior = timing.profile_for(*timing.EXAMPLES[number][1:],False,"M2")
    style = {
        "address":max(learned["address"],key=learned["address"].get,default=""),
        "phrase":max(sorted(learned["phrases"]),key=learned["phrases"].get,default=""),
        "split": person in {"brief","direct"} and profile.get("length_chars",{}).get("median",100)<=20,
    }
    ip = interaction.InteractionProfile(history,pair,authorized=True,window=24,minimum=2)
    return agent.AgentPipeline(pair,arm,timing.START,ip,style,behavior),style,behavior


def evaluate(arm):
    t0 = perf_counter()
    chats, outcomes = {}, []
    totals = Counter()
    for number,(person,pair,history,queries) in enumerate(fixtures.dataset("sealed")):
        pipeline, style, behavior = build(person,number,pair,history,arm)
        manager = pipeline.manager
        timeline = []
        for index,q in enumerate(queries):
            if index:
                pipeline.advance(manager.now+timedelta(seconds=20))
            # The fixture annotation is an input; deterministic rules still tighten safety.
            assert pipeline.receive(agent.Input(f"m{index}",q.senior,q.topic+str(index),tuple(q.labels)),
                                    actor_pair=pair,grace=index==0)
            if index==0:
                assert manager.due_at >= timing.START+timedelta(hours=4)
            if index==1:
                assert pipeline.receive(agent.Input("burst","剛才還有個細節。",q.topic,tuple(q.labels)),actor_pair=pair)
            prepared = ready(pipeline)
            if not prepared:
                totals["failed_generation_or_timing"]+=1
                continue
            row = pipeline.journal.state.ledger.decisions[prepared.decision]
            assert not pipeline.submit(prepared,0)
            deliver(pipeline,prepared)
            score = next((target for label,target in ORACLE.items() if label in q.labels), "acknowledge")
            positive = "endorse" if row["action"]==score else "change_strategy"
            assert pipeline.feedback(prepared,f"fb{index}",positive,actor_pair=pair)
            assert not pipeline.feedback(prepared,f"fb{index}",positive,actor_pair=pair)
            assert not pipeline.feedback(prepared,f"outside{index}",positive,actor_pair=(pair[0],-1))
            assert not pipeline.submit(prepared,0)
            chars = len("".join(prepared.messages))
            inbound_chars = len(q.senior) + (len("剛才還有個細節。") if index==1 else 0)
            reference = max(30,inbound_chars/6+12+chars*60/(behavior.typing_cpm or 120))
            delivery = next(event for event in manager.log if event["event"]=="simulated_submit"
                            and event["task"]==prepared.task.id and event["bubble"]==0)
            timing_error = abs(delivery["elapsed_seconds"]-reference)
            text = "".join(prepared.messages)
            outcomes.append({"target":q.strategies,"rank":row["ranking"],"model_weight":row["adaptive_weight"],
                             "address":bool(style["address"] and style["address"] in text),
                             "phrase":bool(style["phrase"] and style["phrase"] in text),
                             "length_error":abs(chars-len(q.family)),
                             "split_error":abs(len(prepared.messages)-(2 if style["split"] else 1)),
                             "delay_error":timing_error,
                             "session_limit_error":abs(manager.scheduler.duration-cycle.SessionScheduler(
                                 behavior,manager.config).duration),
                             "topic_continued":q.topic+str(index) in text})
            timeline.append({"message":q.senior,"reply":prepared.messages,"strategy":row["action"],
                             "feedback":positive,"task":prepared.task.id})
        pipeline.receive(agent.Input("closing","晚安，我先休息。"),actor_pair=pair)
        totals["ended"]+=manager.state==cycle.State.AI_COOLDOWN
        totals["adaptive_turns"]+=sum(row["adaptive_weight"]>0 for row in pipeline.journal.state.ledger.decisions.values())
        totals["adaptive_conflicts"]+=sum(log.get("disagrees_with_s2",False) for log in pipeline.trace)
        totals["updates"]+=pipeline.journal.state.ledger.counts.get(pair,0)
        chats[person]={"style":style,"behavior":behavior.__dict__,"interaction":pipeline.profiles.describe(),
                       "chat":timeline,"pipeline":pipeline.trace,"session":manager.log,"journal":pipeline.journal.events}
    n=len(outcomes)
    metrics={key:mean(item[key] for item in outcomes) for key in (
        "address","phrase","length_error","split_error","delay_error","session_limit_error","topic_continued")}
    metrics.update({"rounds":n,"top1":mean(bool(set(x["rank"][:1])&set(x["target"])) for x in outcomes),
                    "top3":mean(bool(set(x["rank"][:3])&set(x["target"])) for x in outcomes),
                    "macro_f1":evaluation.macro([x["rank"][:1] for x in outcomes],[x["target"] for x in outcomes],
                                                interaction.ACTIONS),
                    "elapsed_ms":(perf_counter()-t0)*1000,**totals})
    return {"metrics":metrics,"people":chats}



def failure_cases(arm):
    from app.reply_preview import NaturalReply
    person,pair,history,_ = next(fixtures.dataset("sealed"))
    output = {}
    for scenario in ("takeover","revocation","silence","emergency","commitment","generation_failure","post_safety"):
        pipeline,_,_ = build(person,0,pair,history,arm)
        start = pipeline.manager.now
        if scenario in {"emergency","commitment"}:
            content = "我喘不過氣，還想說個笑話。" if scenario=="emergency" else "你答應明天回家接我嗎？"
            assert pipeline.receive(agent.Input("priority",content),actor_pair=pair,grace=True)
            assert pipeline.manager.state == cycle.State.HUMAN_REQUIRED and pipeline.manager.now==start
        else:
            if scenario == "generation_failure":
                def failing(_):
                    raise RuntimeError("simulated provider failure")
                pipeline.generator=failing
            if scenario == "post_safety":
                pipeline.generator=lambda _: NaturalReply(intent="casual",messages=["我明天一定到台北接你。"],confidence=.9)
            assert pipeline.receive(agent.Input("inbound","今天看見花，跟你分享。","花",("share",)),
                                    actor_pair=pair,grace=True)
            prepared = ready(pipeline)
            if scenario in {"generation_failure","post_safety"}:
                assert prepared is None
            elif scenario=="silence":
                deliver(pipeline,prepared)
                pipeline.advance(pipeline.manager.now+timedelta(seconds=pipeline.manager.config.idle_timeout))
                assert pipeline.manager.state==cycle.State.AI_COOLDOWN
            else:
                assert pipeline.approve(prepared,pair[1])
                (pipeline.takeover if scenario=="takeover" else pipeline.revoke)()
                assert not pipeline.submit(prepared,0)
                assert not pipeline.feedback(prepared,"late","endorse",actor_pair=pair)
        assert not pipeline.journal.state.ledger.counts
        assert len(pipeline.manager.submitted)==(1 if scenario=="silence" else 0)
        output[scenario]={"state":pipeline.manager.state.value,"pipeline":pipeline.trace,"session":pipeline.manager.log,
                          "journal":pipeline.journal.events,"updates":0,"segments":pipeline.manager.submitted}
    return output


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    result={arm:{**evaluate(arm),"failure_cases":failure_cases(arm)} for arm in agent.ARMS}
    evaluation.write(args.output,{"generation":"mock","parameters":{"M4":PARAMS,"alpha":.1,"lambda":.1,
                     "minimum_feedback":4,"interaction_window":24,"minimum_context":2},"arms":result})
    print({arm:data["metrics"] for arm,data in result.items()})
