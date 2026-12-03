"""Offline import checks and chronological evaluation. No database or model API calls."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.config import settings
from app.conversation_analysis import SESSION_GAP, analyze
from app.models import model_dict
from app.persona_adaptive_profile import add_adaptive_profiles, behavior_overrides, for_generation
from app.persona_agent_intents import message_route
from app.persona_agent_runtime import FIRST_REPLY_SECONDS, _scheduler, build_interaction, retrieve_interaction_turns
from experiments.persona_adaptation.chat_import import ImportIssue, PAIR, import_chat


def sessions(messages):
    blocks=[]
    for row in messages:
        if not blocks or (row.created_at-blocks[-1][-1].created_at).total_seconds()>SESSION_GAP:
            blocks.append([])
        blocks[-1].append(row)
    return [block for block in blocks if any(row.source=="human" for row in block)]


def split_sessions(blocks):
    if len(blocks)<3:
        raise ImportIssue("模型比較至少需要三個有文字的獨立聊天時段")
    train=len(blocks)*3//5
    validate=max(1,len(blocks)//5)
    return {
        "training":blocks[:train],
        "validation":blocks[train:train+validate],
        "test":blocks[train+validate:],
    }


def flatten(blocks):
    return [row for block in blocks for row in block]


def _context(rows, profile=None):
    serialized=[model_dict(row) for row in rows]
    recent_index=[index for index,row in enumerate(rows) if row.source=="human"][-20:]
    if not recent_index:
        return {"older":[],"recent":[],"profile":profile}
    first=recent_index[0]
    # Keep non-text barriers in the evaluation. Removing them would invent
    # adjacent reply pairs on an incomplete archive.
    return {"older":serialized[max(0,first-180):first],"recent":serialized[first:],"profile":profile}


def fit(rows, *, adaptive):
    profile=analyze(rows,timing_allowed=False,include_unknown=False)
    if adaptive and rows:
        add_adaptive_profiles(profile,rows,PAIR,timing_allowed=False,as_of=rows[-1].created_at)
    return profile


def _language(profile, intent):
    return for_generation(profile,intent)["language_profile"]["authenticated_submission"]["family"]


def _behavior(profile):
    return profile["behavior_profile"]["authenticated_submission"]["family"]


def _difference(a,b):
    return round(abs(a-b),4) if a is not None and b is not None else None


def _tokens(facts, name):
    return {entry["text"] for entry in facts.get(name,[])}


def language_scores(prediction, actual):
    style=_language(prediction,"casual")
    known=_language(actual,"casual")
    output={}
    for feature in ("addresses","phrases","particles","terms"):
        left,right=_tokens(style,feature),_tokens(known,feature)
        output[feature+"_jaccard"]=round(len(left&right)/len(left|right),4) if left and right else None
    output["median_length_abs_error"]=_difference(
        style.get("length_chars",{}).get("median"),known.get("length_chars",{}).get("median"))
    output["emoji_ratio_abs_error"]=_difference(style.get("emoji_message_ratio"),known.get("emoji_message_ratio"))
    return output


def strategy_scores(profile, heldout, training_ids):
    observed=build_interaction({"older":[],"recent":[model_dict(row) for row in heldout]},PAIR,window=None)
    eligible=[turn for turn in observed.turns if message_route(turn.senior,turn.inbound_source)=="general"]
    counts=Counter()
    for turn in eligible:
        scores,_,level=profile.predict(turn.labels,"S2")
        ranking=sorted(scores,key=lambda key:(-scores[key],key)) or ["acknowledge"]
        counts["top1"]+=ranking[0] in turn.strategies
        counts["top3"]+=bool(set(ranking[:3])&set(turn.strategies))
        counts["fallback"]+=level in {"generic","personal_fallback"}
        refs=retrieve_interaction_turns(profile,turn.labels)
        counts["retrieval"]+=bool(refs)
        counts["candidates"]+=len(refs)
        counts["outside_training"]+=sum(not set(ref.ref)<=training_ids for ref in refs)
    n=len(eligible)
    return {
        "eligible_observed_turns":n,
        "filtered_by_current_routing":len(observed.turns)-n,
        "top1":round(counts["top1"]/n,4) if n else None,
        "top3":round(counts["top3"]/n,4) if n else None,
        "fallback_turns":counts["fallback"],
        "top1_misses":n-counts["top1"],
        "without_retrieved_examples":n-counts["retrieval"],
        "retrieval_coverage":round(counts["retrieval"]/n,4) if n else None,
        "retrieved_examples":counts["candidates"],
        "examples_outside_training":counts["outside_training"],
    }


def behavior_summary(rows, profile, *, adaptive):
    scheduler=_scheduler(_context(rows,profile),adaptive=adaptive)
    baseline=_behavior(profile).get("explicit_reply_seconds",{})
    estimate=_behavior(profile).get("estimated_reply_seconds",{})
    _,weighted=behavior_overrides(profile) if adaptive else ({},{})
    return {
        "cadence_band":scheduler.band.name,
        "session_limit_seconds":scheduler.duration,
        "sessions_per_week":scheduler.profile.sessions_per_week,
        "first_wait_seconds":FIRST_REPLY_SECONDS,
        "explicit_reply_samples":baseline.get("n",0),
        "explicit_reply_median_seconds":(weighted or baseline).get("median"),
        "explicit_reply_verifiable":baseline.get("n",0)>=3,
        "estimated_reply_samples":estimate.get("n",0),
        "estimated_reply_median_seconds":estimate.get("median"),
        "reply_estimator":"m2" if weighted else "all_history" if baseline.get("median") is not None else "unverifiable",
        "keyboard_speed_basis":"fallback",
        "keyboard_speed_verifiable":False,
        "confidence":scheduler.profile.confidence,
    }


def learning_stages(training_blocks, validation_blocks):
    total=len(training_blocks)
    sizes=sorted({(total*quarter+3)//4 for quarter in range(1,5)})
    held=flatten(validation_blocks)
    observed=fit(held,adaptive=False)
    stages=[]
    prior={}
    for size in sizes:
        rows=flatten(training_blocks[:size])
        interaction=build_interaction(_context(rows),PAIR)
        stage={"sessions":size,
               "text_messages":sum(row.source=="human" for row in rows),
               "learner_text_messages":sum(row.source=="human" and row.sender_role=="family" for row in rows),
               "interaction":{"sample_count":len(interaction.turns),
                              "strategy_counts":dict(interaction.counts(interaction.turns))},
               "validation_s2_and_retrieval":strategy_scores(interaction,held,{str(row.id) for row in rows}),
               "models":{}}
        for name in ("all_history","adaptive"):
            adaptive=name=="adaptive"
            profile=fit(rows,adaptive=adaptive)
            language=_language(profile,"casual")
            metrics=profile["language_profile"].get("adaptive",{}).get("diagnostics",{})
            stage["models"][name]={
                "language_confidence":language["confidence_level"],
                "vocabulary_sizes":{key:len(_tokens(language,key)) for key in ("addresses","phrases","particles","terms")},
                "phrase_recent_weight":metrics.get("phrases",{}).get("recent_weight"),
                "median_length_chars":language.get("length_chars",{}).get("median"),
                "behavior":behavior_summary(rows,profile,adaptive=adaptive),
                "validation_language":language_scores(profile,observed),
                "change_since_previous_stage":language_scores(profile,prior[name]) if name in prior else None,
            }
            prior[name]=profile
        stages.append(stage)
    return stages


def evaluate(imported, *, staged=False):
    split=split_sessions(sessions(imported.messages))
    train=flatten(split["training"])
    trained={name:fit(train,adaptive=name=="adaptive") for name in ("all_history","adaptive")}
    historical=build_interaction(_context(train),PAIR)
    refs={str(row.id) for row in train}
    report={
        "status":"offline_only",
        "quality":dict(imported.quality),
        "split":{name:{"sessions":len(blocks),"text_messages":sum(row.source=="human" for row in flatten(blocks))}
                 for name,blocks in split.items()},
        "models":{name:{"profile_version":profile["profile_version"],"sample_count":profile["sample_count"],
                       "confidence":profile["confidence_level"],"behavior":behavior_summary(train,profile,adaptive=name=="adaptive")}
                  for name,profile in trained.items()},
        "held_out":{},
        "generation":"not_run_offline_import",
    }
    early=flatten(split["training"][:max(1,len(split["training"])//2)])
    report["within_training_change"]={}
    for name,latest in trained.items():
        earlier=fit(early,adaptive=name=="adaptive")
        def checkpoint(rows,profile):
            language=profile["language_profile"].get("adaptive",{})
            return {"sample_count":profile["sample_count"],"behavior":behavior_summary(rows,profile,adaptive=name=="adaptive"),
                    "phrase_recent_weight":language.get("diagnostics",{}).get("phrases",{}).get("recent_weight")}
        report["within_training_change"][name]={"earlier":checkpoint(early,earlier),"later":checkpoint(train,latest),
                                               "language_change":language_scores(earlier,latest)}
    for name in ("validation","test"):
        held=flatten(split[name])
        actual=fit(held,adaptive=False)
        observed_behavior=behavior_summary(held,actual,adaptive=False)
        report["held_out"][name]={
            "observed_behavior":observed_behavior,
            "language":{arm:language_scores(prediction,actual) for arm,prediction in trained.items()},
            "explicit_reply_median_abs_error_seconds":{
                arm:_difference(facts["behavior"]["explicit_reply_median_seconds"],
                                observed_behavior["explicit_reply_median_seconds"])
                for arm,facts in report["models"].items()},
            "s2_and_retrieval":strategy_scores(historical,held,refs),
        }
    if staged:
        report["learning_stages"]=learning_stages(split["training"],split["validation"])
    return report


def compare_learners(first, second, *, staged=False):
    def partition(data):
        return {name:[[row.id for row in block] for block in blocks]
                for name,blocks in split_sessions(sessions(data.messages)).items()}
    if len(first.messages)!=len(second.messages) or partition(first) != partition(second) or any(
            a.created_at != b.created_at or a.sender_role == b.sender_role
            for a,b in zip(first.messages,second.messages,strict=True)):
        raise ImportIssue("兩位學習對象須不同且使用相同的聊天時段切分")
    return {"status":"offline_only","shared_partition":True,
            "primary":evaluate(first,staged=staged),"secondary":evaluate(second,staged=staged)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation",choices=("check","evaluate"))
    parser.add_argument("--input",type=Path,required=True)
    parser.add_argument("--format",choices=("line","csv","json"),required=True)
    parser.add_argument("--consent",type=Path,required=True)
    parser.add_argument("--learner",required=True)
    parser.add_argument("--compare-learner",help="Evaluate the other participant against identical chronological folds")
    parser.add_argument("--timezone",default="Asia/Taipei")
    parser.add_argument("--staged",action="store_true",help="Compare chronological training prefixes on validation data")
    parser.add_argument("--output",type=Path,help="Create a new private aggregate JSON report")
    args=parser.parse_args()
    try:
        zone=ZoneInfo(args.timezone)
        imported=import_chat(args.input,args.consent,args.learner,format=args.format,zone=zone)
        if args.operation=="evaluate":
            if args.compare_learner is None:
                result=evaluate(imported,staged=args.staged)
            else:
                other=import_chat(args.input,args.consent,args.compare_learner,format=args.format,zone=zone)
                result=compare_learners(imported,other,staged=args.staged)
        else:
            result={"status":"format_checked","quality":dict(imported.quality),
                    "sessions":len(sessions(imported.messages))}
        result["responses_credential_configured"]=bool(settings.openai_api_key.strip())
        encoded=json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)+"\n"
        if args.output:
            with os.fdopen(os.open(args.output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w",encoding="utf8") as stream:
                stream.write(encoded)
        else:
            print(encoded,end="")
    except ZoneInfoNotFoundError:
        parser.exit(2,"無法辨認指定的 IANA 時區\n")
    except ImportIssue as exc:
        parser.exit(2,str(exc)+"\n")
    except OSError:
        parser.exit(2,"無法建立報告，請使用新的可寫入路徑\n")


if __name__=="__main__":
    main()
