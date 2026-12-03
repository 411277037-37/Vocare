"""Round 18: authorized train/validation diagnostics. Outputs aggregate metrics only."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from math import ceil
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

from app import conversation_analysis as ca, persona_adaptive_profile as adapter, reply_preview
from app.models import Message, model_dict
from app.persona_agent_intents import message_route
from app.persona_agent_runtime import _scheduler, build_interaction
from experiments.persona_adaptation import dynamic_profile as m4, offline_adaptation
from experiments.persona_adaptation.chat_import import PAIR, import_chat
from experiments.persona_adaptation.evaluate_chat_import import (
    _context, _language, _tokens, fit, flatten, sessions, split_sessions,
)
from experiments.persona_adaptation.interaction_profile import ACTIONS
import json
import os

WORDS = {"addresses":"address","phrases":"phrases","particles":"particles","terms":"terms"}
FEATURES = tuple(WORDS) + ("length_chars",)
LANGUAGE_GRID = ("M0","M4","M0_safe_language","M4_message_weighted","M4_no_context","M4_min_one_session","M4_no_recent",
                 "M4_cap_025","M4_persist_2","M4_persist_5","long_recent_010","long_recent_030")


def overlap(a,b):
    return round(len(a&b)/len(a|b),4) if a or b else None


def language_metrics(candidate, observed):
    scores={key:overlap(set(candidate.get(key,())),set(observed.get(key,()))) for key in WORDS}
    a,b=candidate.get("length_chars"),observed.get("length_chars")
    scores["length_chars"]=abs(a-b) if a is not None and b is not None else None
    return scores


def projection(profile):
    family=_language(profile,"casual")
    return {**{key:_tokens(family,key) for key in WORDS},
            "length_chars":family.get("length_chars",{}).get("median")}


def _rank(values, support, minimum, applicability):
    ranked=sorted((key for key in values if values[key]>0 and len(support[key])>=minimum),
                  key=lambda key:(-values[key],key))[:12]
    # Deployed M4 filters context after the top-12 shortlist.
    return {key for key in ranked if not applicability or len(applicability[key])>1 or "casual" in applicability[key]}


def language_arms(rows):
    observed=list(adapter.observations(rows,PAIR,False))
    safe=[item for _,item in observed if item["safe"]]
    models={"M0":projection(fit(rows,adaptive=False)),"M4":projection(fit(rows,adaptive=True))}
    support,contexts,history,safe_counts={},{},{},{}
    for key in WORDS.values():
        support[key],contexts[key]=defaultdict(set),defaultdict(set)
        counts=Counter()
        for item in safe:
            for token in set(item[key]):
                support[key][token].add(item["session"])
                contexts[key][token].add(item["context"])
                counts[token]+=1
        total=counts.total()
        history[key]={token:count/total for token,count in counts.items()}
        safe_counts[key]=counts
    now=rows[-1].created_at
    cached={}
    diagnostics={}
    for name,override,minimum,context_filter in (
        ("M4_no_context",{},2,False),("M4_min_one_session",{},1,True),
        ("M4_no_recent",{"language_max":0,"behavior_max":0},2,True),
        ("M4_cap_025",{"language_max":.25,"behavior_max":.25},2,True),
        ("M4_persist_2",{"persist":2},2,True),("M4_persist_5",{"persist":5},2,True),
    ):
        params=tuple(sorted(override.items()))
        if params not in cached:
            cached[params]=m4.dynamic(observed,{**adapter.M4_PARAMS,**override},as_of=now)
        result=cached[params]
        audit=result.get("diagnostics",{})
        output=dict(models["M0"])
        for feature,key in WORDS.items():
            if audit.get(key,{}).get("coverage")==1:
                applicable=contexts[key] if context_filter and key in {"terms","phrases"} else None
                output[feature]=_rank(result[key],support[key],minimum,applicable)
        if audit.get("length",{}).get("confidence")=="supported" and result["length"].get("n",0)>=5:
            output["length_chars"]=result["length"]["median"]
        models[name]=output
        diagnostics[name]={key:audit.get(key,{}) for key in ("phrases","terms","length")}
    clean=[[(stamp,row) for stamp,row in block if row["safe"]] for block in m4.groups(observed)]
    recent=[block for block in clean[-8:] if block]
    recent_lengths=[row["length"] for block in m4.groups(observed)[-8:] for _,row in block]
    full_lengths=[row["length"] for _,row in observed]
    for name,cap in (("long_recent_010",.10),("long_recent_030",.30)):
        output=dict(models["M0"])
        weights={}
        for feature,key in WORDS.items():
            strength,*_=m4.evidence(recent,key,history[key],5,8,4)
            weight=cap*strength
            weights[feature]=round(weight,4)
            if weight:
                values=m4.blend(history[key],m4.distribution(recent,key),weight)
                output[feature]=_rank(values,support[key],2,contexts[key] if key in {"terms","phrases"} else None)
        strength,*_=m4.evidence(m4.groups(observed)[-8:],"length",full_lengths,5,8,4,numerical=True)
        weight=cap*strength
        weights["length_chars"]=round(weight,4)
        if weight and full_lengths and recent_lengths:
            weighted=[(n,(1-weight)/len(full_lengths)) for n in full_lengths]
            weighted.extend((n,weight/len(recent_lengths)) for n in recent_lengths)
            output["length_chars"]=offline_adaptation.weighted_distribution(weighted).get("median")
        models[name]=output
        diagnostics[name]={"weights":weights}
    raw=cached[()]
    raw_audit=raw.get("diagnostics",{})
    models["M0_safe_language"]={**models["M0"],**{
        feature:{key for key,count in sorted(safe_counts[source].items(),key=lambda entry:(-entry[1],entry[0]))[:12]
                 if count>=2}
        for feature,source in WORDS.items()}}
    blocks=m4.groups(observed)
    message_weighted=dict(models["M0"])
    if len(blocks)>8 and all(metric.get("confidence")!="low" for metric in raw_audit.values() if
                             metric.get("coverage")==1):
        for feature,key in WORDS.items():
            if raw_audit.get(key,{}).get("coverage")!=1:
                continue
            def token_mass(group):
                counts=Counter(token for block in group for _,row in block if row["safe"] for token in row[key])
                total=counts.total()
                return {token:n/total for token,n in counts.items()}
            older,newer=token_mass(blocks[:-8]),token_mass(blocks[-8:])
            mass=m4.blend(older,newer,raw_audit[key]["recent_weight"])
            message_weighted[feature]=_rank(mass,support[key],2,contexts[key] if key in {"terms","phrases"} else None)
        alpha=raw_audit.get("length",{}).get("recent_weight",0)
        old_lengths=[row["length"] for block in blocks[:-8] for _,row in block]
        weighted=[(n,(1-alpha)/len(old_lengths)) for n in old_lengths]
        weighted.extend((n,alpha/len(recent_lengths)) for n in recent_lengths)
        message_weighted["length_chars"]=offline_adaptation.weighted_distribution(weighted).get("median")
    models["M4_message_weighted"]=message_weighted
    diagnostics["M4"]={key:raw.get("diagnostics",{}).get(key,{}) for key in ("phrases","terms","length")}
    diagnostics["training_filter"]={"family_observations":len(observed),"safe_language_observations":len(safe),
         "momentum_sessions":len(m4.groups(observed)[-8:]),
         "projected_candidate_sizes":{key:len(models["M4"][key]) for key in WORDS}}
    return models,diagnostics


def choose_language(scores):
    chosen={}
    for feature in FEATURES:
        available=[arm for arm in LANGUAGE_GRID if scores[arm][feature] is not None]
        chosen[feature]=min(available,key=lambda arm:(
            scores[arm][feature] if feature=="length_chars" else -scores[arm][feature],
            LANGUAGE_GRID.index(arm))) if available else "M0"
    return chosen


def full_interaction(rows):
    return build_interaction({"older":[],"recent":[model_dict(row) for row in rows]},PAIR,window=None)


def safe_index(profile, *, omit=()):
    index=defaultdict(list)
    for turn in profile.turns:
        if (turn.ref not in omit and message_route(turn.senior,turn.inbound_source)=="general"
                and reply_preview.safe_context_text(turn.senior)):
            for label in turn.labels:
                index[label].append(turn)
    return index


def candidates(index, labels, limit=5):
    matches={turn.ref:turn for label in labels for turn in index[label][-limit:]}
    return sorted(matches.values(),key=lambda turn:turn.order,reverse=True)[:limit]


def retrieval(recent, full, target, newest_id):
    indices={"recent":safe_index(recent),"full":safe_index(full)}
    recent_refs={item.ref for item in recent.turns}
    older=safe_index(full,omit=recent_refs)
    counts=Counter()
    for turn in target:
        r=candidates(indices["recent"],turn.labels)
        f=candidates(indices["full"],turn.labels)
        mixed=r[:2]+candidates(older,turn.labels,3)
        used={item.ref for item in mixed}
        mixed.extend(item for item in f if item.ref not in used)
        mixed=mixed[:5]
        counts["without_labels"]+=not turn.labels
        counts["label_without_full_history"]+=bool(turn.labels) and not f
        counts["lost_in_recent_window"]+=bool(f) and not r
        for arm,result in (("recent",r),("full",f),("mixed",mixed)):
            counts[arm]+=bool(result)
            counts[arm+"_outside_training"]+=sum(item.order>newest_id for item in result)
            counts[arm+"_older_examples"]+=sum(item.ref not in recent_refs for item in result)
            counts[arm+"_examples"]+=len(result)
    n=len(target)
    return {"eligible":n,"reasons":{key:counts[key] for key in
                ("without_labels","label_without_full_history","lost_in_recent_window")},
            "arms":{arm:{"hits":counts[arm],"coverage":round(counts[arm]/n,4) if n else None,
                         "outside_training":counts[arm+"_outside_training"],"examples":counts[arm+"_examples"],
                         "older_examples":counts[arm+"_older_examples"]} for arm in ("recent","full","mixed")}}


def strategies(recent, full, target):
    training=full.counts(full.turns)
    rare={key for key,value in training.items() if 0<value<=max(3,len(full.turns)*.05)}
    most_common=min(ACTIONS,key=lambda option:(-training[option],option))
    result={}
    for arm in ("S2_recent","S2_full","most_common"):
        confusion=defaultdict(Counter)
        per_class=defaultdict(Counter)
        totals=Counter()
        for turn in target:
            if arm=="most_common":
                ranked=[most_common]
                level="fixed"
            else:
                stats,_,level=(recent if arm=="S2_recent" else full).predict(turn.labels,"S2")
                ranked=sorted(stats,key=lambda key:(-stats[key],key)) or ["acknowledge"]
            prediction=ranked[0]
            actual=set(turn.strategies)
            confusion[turn.strategies[0]][prediction]+=1
            for key in actual|{prediction}:
                per_class[key]["support"]+=key in actual
                if key==prediction:
                    per_class[key]["tp" if key in actual else "fp"]+=1
                elif key in actual:
                    per_class[key]["fn"]+=1
            totals["top1"]+=prediction in actual
            totals["top3"]+=bool(set(ranked[:3])&actual)
            totals["rare_labels"]+=len(actual&rare)
            totals["rare_top1"]+=prediction in (actual&rare)
            totals["rare_top3"]+=len(set(ranked[:3])&actual&rare)
            totals["fallback"]+=level in {"generic","personal_fallback"}
        n=len(target)
        scores={}
        for key in ACTIONS:
            row=per_class[key]
            denominator=2*row["tp"]+row["fp"]+row["fn"]
            scores[key]={"support":row["support"],"f1":round(2*row["tp"]/denominator,4) if denominator else None,
                         "tp":row["tp"],"fp":row["fp"],"fn":row["fn"]}
        tested=[row["f1"] for row in scores.values() if row["support"]]
        result[arm]={**dict(totals),"top1_rate":round(totals["top1"]/n,4) if n else None,
                     "top3_rate":round(totals["top3"]/n,4) if n else None,
                     "macro_f1":round(sum(tested)/len(tested),4) if tested else None,
                     "per_strategy":scores,"confusion_primary":{key:dict(value) for key,value in confusion.items()}}
    return {"eligible":len(target),"training_distribution":dict(training),
            "recent_distribution":dict(recent.counts(recent.turns)),"rare_strategies":sorted(rare),
            "most_common_strategy":most_common,"arms":result}


def cadence(blocks, rows):
    family=[row for row in rows if row.sender_role=="family" and row.source=="human"]
    shared_starts=[block[0].created_at for block in blocks]
    starts=[next((row.created_at for row in block if row.sender_role=="family" and row.source=="human"),None)
            for block in blocks]
    starts=[stamp for stamp in starts if stamp is not None]
    gaps=[(b-a).total_seconds()/3600 for a,b in zip(starts,starts[1:])]
    def weekly(stamps):
        return round((len(stamps)-1)*604800/(stamps[-1]-stamps[0]).total_seconds(),4) if len(stamps)>1 else None
    estimates=[(b.created_at-a.created_at).total_seconds()/60 for a,b in zip(rows,rows[1:]) if
               a.sender_role=="senior" and b.sender_role=="family" and a.source==b.source=="human"
               and 0<=(b.created_at-a.created_at).total_seconds()<=ca.SESSION_GAP]
    profile=fit(rows,adaptive=True)
    baseline=fit(rows,adaptive=False)
    return {"session_gap_minutes":ca.SESSION_GAP//60,"shared_sessions":len(blocks),"learner_sessions":len(starts),
            "shared_calendar_sessions_per_week":weekly(shared_starts),
            "learner_calendar_sessions_per_week":weekly(starts),
            "learner_gap_median_hours":median(gaps) if gaps else None,"learner_messages":len(family),
            "M0_scheduler_frequency":_scheduler(_context(rows,baseline)).profile.sessions_per_week,
            "M4_scheduler_frequency":_scheduler(_context(rows,profile),adaptive=True).profile.sessions_per_week,
            "adjacency_estimates":len(estimates),"same_minute_estimates":estimates.count(0),
            "positive_estimate_median_minutes":median([n for n in estimates if n>0]) if any(estimates) else None,
            "explicit_reply_verifiable":False,"typing_time_verifiable":False}


def diagnose(train_blocks, validation_blocks):
    observed=projection(fit(flatten(validation_blocks),adaptive=False))
    held=full_interaction(flatten(validation_blocks))
    target=[turn for turn in held.turns if message_route(turn.senior,turn.inbound_source)=="general"]
    stages=[]
    for size in sorted({ceil(len(train_blocks)*part/4) for part in range(1,5)}):
        rows=flatten(train_blocks[:size])
        arms,audit=language_arms(rows)
        scores={name:language_metrics(values,observed) for name,values in arms.items()}
        context=_context(rows)
        recent=build_interaction(context,PAIR)
        full=full_interaction(rows)
        window=context["older"]+context["recent"]
        opposite=sum(a["source"]==b["source"]=="human" and a["sender_role"]=="senior" and b["sender_role"]=="family"
                     and (b["created_at"]-a["created_at"]).total_seconds()<=ca.SESSION_GAP
                     for a,b in zip(window,window[1:]))
        stages.append({"sessions":size,"messages":len(rows),"learner_messages":sum(row.sender_role=="family" for row in rows),
                       "recent_window_interaction_turns":len(recent.turns),"full_history_interaction_turns":len(full.turns),
                       "recent_opposite_pairs_before_safety":opposite,
                       "language":scores,"language_audit":audit,
                       "retrieval":retrieval(recent,full,target,max(row.id for row in rows)),
                       "strategy":strategies(recent,full,target)})
    selected=choose_language(stages[-1]["language"])
    for stage in stages:
        stage["selected_by_feature_on_validation"]={
            feature:stage["language"][arm][feature] for feature,arm in selected.items()}
    return {"selected_by_feature":selected,"stages":stages,
            "cadence_training":cadence(train_blocks,flatten(train_blocks)),
            "cadence_validation":cadence(validation_blocks,flatten(validation_blocks))}


def swapped(blocks):
    return [[Message(**{**model_dict(row),"sender_role":"senior" if row.sender_role=="family" else "family"})
             for row in block] for block in blocks]


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input",type=Path,required=True)
    parser.add_argument("--consent",type=Path,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    archive=import_chat(args.input,args.consent,"A",format="json",zone=ZoneInfo("Asia/Taipei"))
    partitions=split_sessions(sessions(archive.messages))
    train,validation=partitions["training"],partitions["validation"]
    # Only the original fold sizes are exposed. Holdout rows never enter a scorer.
    report={"folds":{key:{"sessions":len(value),"messages":sum(map(len,value))}
                    for key,value in partitions.items()},
            "A":diagnose(train,validation),"B":diagnose(swapped(train),swapped(validation)),
            "holdout_scored":False,"model_api_called":False}
    encoded=json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+"\n"
    with os.fdopen(os.open(args.output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w",encoding="utf-8") as file:
        file.write(encoded)


if __name__=="__main__":
    main()
