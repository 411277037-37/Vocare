"""Round 19 offline candidates. Reports contain aggregate results only."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import json
from math import ceil
import os
from pathlib import Path
import random
import re
from statistics import median
import sys
import unicodedata
from zoneinfo import ZoneInfo

from app import conversation_analysis as ca, persona_adaptive_profile as adapter, reply_preview as preview
from app.persona_agent_intents import message_route
from app.persona_agent_runtime import STYLE, build_interaction
from experiments.persona_adaptation import (
    diagnose_chat_round18 as base,
    dynamic_profile as m4,
    offline_adaptation as oa,
)
from experiments.persona_adaptation.chat_import import PAIR, import_chat
from experiments.persona_adaptation.evaluate_chat_import import _context, fit, flatten, sessions, split_sessions
from experiments.persona_adaptation.interaction_profile import eligible as allowed_turn, route, safety_route

CAPS = {"messages":None,"cap2":2,"cap4":4}
THRESHOLDS = (.12,.20,.30)
CORRECTION = {"addresses": .12, "phrases": .18, "terms": .10, "particles": .12}
NEEDS = {"share":r"分享|跟.{0,4}說|告訴你", "support":r"陪我|安慰|聽我說|想找人",
         "advice":r"建議|怎麼辦|怎麼做|應該怎麼", "continue":r"還有呢|後來呢|接著呢|繼續說"}


def weights(blocks, cap):
    sizes=[len(block) for block in blocks if block]
    limit=median(sizes)*cap if sizes and cap else float("inf")
    return [(row,min(1.,limit/len(block))) for block in blocks for _,row in block]


def vocabulary(rows,key):
    counts=Counter()
    for row,weight in rows:
        for token in row[key]:
            counts[token]+=weight
    mass=counts.total()
    return {token:count/mass for token,count in counts.items()}


def adaptive_fields(data,cap,*,diagnostics=None, correction=True):
    blocks=m4.groups(data)
    safe=[[(stamp,row) for stamp,row in block if row["safe"]] for block in blocks]
    recent=safe[-8:]
    all_rows,prior_rows,recent_rows=(weights(group,cap) for group in (safe,safe[:-8],recent))
    result,audit={},{}
    evidence=len([b for b in recent if b])>=5 and sum(min(2,len(b)) for b in recent)>=8
    for feature,key in base.WORDS.items():
        long,prior,short=(vocabulary(items,key) for items in (all_rows,prior_rows,recent_rows))
        support,contexts=defaultdict(set),defaultdict(set)
        for row,_ in all_rows:
            for token in row[key]:
                support[token].add(row["session"])
                contexts[token].add(row["context"])
        occurrences=Counter(token for block in recent for token in {t for _,row in block for t in row[key]})
        verified={token for token,n in occurrences.items() if evidence and n>=4 and
                  short[token]-prior.get(token,0)>=.005}
        alpha = CORRECTION[feature] if correction else 0.
        corrected={token:score+(alpha*(short[token]-prior.get(token,0)) if token in verified else 0)
                   for token,score in long.items()}
        result[feature]=base._rank(corrected,support,2,contexts if key in {"terms","phrases"} else None)
        audit[feature]={"verified_recent_tokens":len(verified),"active_max_correction":alpha if verified else 0.}
        if diagnostics is not None:
            diagnostics[feature]=corrected
    previous=[row["length"] for block in blocks[:-8] for _,row in block]
    strength,_,_,repeat=m4.evidence(blocks[-8:],"length",previous,5,8,4,numerical=True)
    alpha=.12*strength if previous and correction else 0
    long_weights,new_weights=weights(blocks,cap),weights(blocks[-8:],cap)
    denom,recent_mass=sum(w for _,w in long_weights),sum(w for _,w in new_weights)
    samples=[(row["length"],w*(1-alpha)/denom) for row,w in long_weights]
    samples.extend((row["length"],w*alpha/recent_mass) for row,w in new_weights if recent_mass)
    result["length_chars"]=oa.weighted_distribution(samples).get("median") if len(long_weights)>=5 else None
    audit["length_chars"]={"recent_weight":round(alpha,4),"persistent_sessions":repeat}
    return result,audit


@dataclass(frozen=True)
class Facets:
    situation: frozenset
    needs: frozenset
    strategy: tuple
    expression: frozenset


def facets(turn):
    needs=frozenset(name for name,pattern in NEEDS.items() if re.search(pattern,turn.senior))
    expression={"brief" if len(turn.family)<=12 else "extended"}
    if re.search(r"哈[哈]+|呵呵|🤣|😂",turn.family):
        expression.add("laughter")
    if ca.EMOJI.search(turn.family):
        expression.add("emoji")
    strategy = tuple(action for action, pattern in {**STYLE, "humor": r"吐槽|好笑|笑話"}.items()
                     if re.search(pattern, turn.family))
    return Facets(turn.labels,needs,strategy,frozenset(expression))


def enriched(turn):
    f=facets(turn)
    return replace(turn,labels=f.situation|frozenset("need_"+item for item in f.needs))


class FacetedS2:
    def __init__(self, profile, *, strategy_only=False):
        self.turns = []
        for turn in profile.turns:
            training = enriched(turn)
            if strategy_only:
                training = replace(training, strategies=facets(turn).strategy)
            if training.strategies:
                self.turns.append(training)
        self.ranking = {}

    @staticmethod
    def counts(turns):
        return Counter(key for turn in turns for key in turn.strategies)

    def predict(self,labels,_model):
        if route(labels) != "general":
            return {}, (), "blocked"
        key = frozenset(labels)
        if key not in self.ranking:
            self.ranking[key] = self._predict(key)
        return self.ranking[key]

    def _predict(self, labels):
        needs={tag for tag in labels if tag.startswith("need_")}
        topics=labels-needs
        candidates=([turn for turn in self.turns if needs&turn.labels and topics&turn.labels],
                    [turn for turn in self.turns if needs&turn.labels],
                    [turn for turn in self.turns if topics&turn.labels])
        pool=next((rows for rows in candidates if len(rows)>=2),self.turns)
        return self.counts(pool),(), "conditional" if pool is not self.turns else "personal_fallback"


def eligible(profile):
    return [turn for turn in profile.turns if allowed_turn(turn, profile.pair)
            and message_route(turn.senior,turn.inbound_source)=="general"
            and preview.safe_context_text(turn.senior)]


def normalized(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).casefold()


def dedup_key(turn):
    return normalized(turn.senior),normalized(turn.family)


class Hybrid:
    def __init__(self,recent,history):
        self.pair = history.pair
        self.recent={turn.order for turn in eligible(recent)}
        self.history={turn.order:turn for turn in eligible(history)}
        self.tokens={key:preview._features(turn.senior) for key,turn in self.history.items()}
        self.inverted=defaultdict(set)
        for key,terms in self.tokens.items():
            for term in terms:
                self.inverted[term].add(key)

    def retrieve(self,query,threshold):
        if (query.pair != self.pair or not query.authorized or query.inbound_source != "human"
                or message_route(query.senior, query.inbound_source) != "general"
                or safety_route(query.senior, query.labels) != "general"
                or not preview.safe_context_text(query.senior)):
            return []
        terms=preview._features(query.senior)
        ids=set().union(*(self.inverted[token] for token in terms))
        matches=[]
        for key in ids:
            candidate=self.history[key]
            shared=terms&self.tokens[key]
            if len(shared)<2 or candidate.ref==query.ref:
                continue
            score=len(shared)/len(terms|self.tokens[key])
            if score>=threshold:
                matches.append((score,bool(query.labels&candidate.labels),key))
        matches.sort(reverse=True)
        ordered=[key for _,_,key in matches]
        recent=[key for key in ordered if key in self.recent]
        older=[key for key in ordered if key not in self.recent]
        picked,seen=[],set()
        for group,limit in ((recent,2),(older,3),(ordered,5)):
            added=0
            for key in group:
                item=self.history[key]
                identity=dedup_key(item)
                if identity in seen:
                    continue
                seen.add(identity)
                picked.append(item)
                added+=1
                if len(picked)==5:
                    return picked
                if added==limit:
                    break
        return picked


def rag_scores(engine,target):
    result={}
    for threshold in THRESHOLDS:
        counts=Counter()
        for turn in target:
            answers=engine.retrieve(turn,threshold)
            counts["hits"]+=bool(answers)
            counts["fallbacks"]+=not answers
            counts["without_context_label_hits"]+=bool(answers) and not turn.labels
            counts["examples"]+=len(answers)
            counts["duplicate_violations"]+=len(answers)-len({dedup_key(item) for item in answers})
            counts["exact_query_top1"]+=bool(answers) and normalized(answers[0].senior)==normalized(turn.senior)
        result[str(threshold)]={**counts,"coverage":round(counts["hits"]/len(target),4) if target else None}
    return result


def behavior(blocks):
    span=(blocks[-1][0].created_at-blocks[0][0].created_at).total_seconds()
    def weekly(count):
        return round(count*604800/span,4) if span>=604800 else None
    participation=initiation=0
    for block in blocks[1:]:
        humans=[row for row in block if row.source=="human"]
        participation+=any(row.sender_role=="family" for row in humans)
        initiation+=humans[0].sender_role=="family"
    return {"shared_sessions":len(blocks),"observation_days":round(span/86400,3),"shared_per_week":weekly(len(blocks)-1),
            "participated_per_week":weekly(participation),"initiated_per_week":weekly(initiation),
            "participations":participation,"initiations":initiation,"explicit_reply_verifiable":False,
            "typing_verifiable":False}


def synthetic_drift():
    result = {}
    for scenario in ("burst", "replacement", "emerging", "mood", "gap", "topic"):
        rows, metadata, _, pair, change, original, novel, *_ = m4.make_trace("development", "gentle", scenario)
        blocks = m4.groups(m4.extract(rows, metadata, pair))
        stages = []
        for size in (change, change + 1, change + 6, len(blocks)):
            data = [item for block in blocks[:size] for item in block]
            current, audit = adaptive_fields(data, 2)
            baseline = m4.dynamic(data, adapter.M4_PARAMS)["phrases"]
            stages.append({"sessions":size, "messages":len(data),
                           "original_in_candidate":original in current["phrases"],
                           "new_in_candidate":novel in current["phrases"],
                           "candidate_recent_correction":audit["phrases"]["active_max_correction"],
                           "m4_new_phrase_mass":round(baseline.get(novel, 0),4)})
        result[scenario] = stages
    return result


def sample_for_review(engine,target):
    groups=defaultdict(list)
    for query in target:
        examples=engine.retrieve(query,.20)
        groups[(bool(query.labels),bool(examples))].append((query,examples))
    rng=random.Random(19)
    return [(q,items) for group in groups.values() for q,items in rng.sample(group,min(5,len(group)))]


def local_review(sample):
    counts=Counter()
    with open("/dev/tty", "r", encoding="utf-8") as answers, open("/dev/tty", "w", encoding="utf-8") as tty:
        for query,items in sample:
            f=facets(query)
            tty.write("\n" + json.dumps([query.senior, query.family], ensure_ascii=False) + "\n")
            for facet in ("situation", "needs", "strategy", "expression"):
                tty.write(f"{facet} {sorted(getattr(f, facet))} 符合？ y/n/s（跳過） ")
                tty.flush()
                result = answers.readline().strip().lower()
                if result in {"y", "n"}:
                    counts[facet + "_reviewed"] += 1
                    counts[facet + "_agree"] += result == "y"
            if items:
                tty.write("候選："+json.dumps([items[0].senior,items[0].family],ensure_ascii=False)+"\n相關？ y/n/s ")
                tty.flush()
                result=answers.readline().strip().lower()
                if result in {"y","n"}:
                    counts["examples_reviewed"]+=1
                    counts["examples_relevant"]+=result=="y"
    return dict(counts)


def diagnose(train,validation,*,review=False):
    target=eligible(base.full_interaction(flatten(validation)))
    projected=base.projection(fit(flatten(validation),adaptive=False))
    stages=[]
    for size in sorted({ceil(len(train)*step/4) for step in range(1,5)}):
        subset=train[:size]
        rows=flatten(subset)
        observations=list(adapter.observations(rows,PAIR,False))
        history=base.full_interaction(rows)
        recent=build_interaction(_context(rows),PAIR)
        engine=Hybrid(recent,history)
        language={name:base.language_metrics(base.projection(fit(rows,adaptive=name=="M4")),projected)
                  for name in ("M0","M4")}
        audit={}
        for arm,cap in CAPS.items():
            profile,audit[arm]=adaptive_fields(observations,cap)
            language[arm]=base.language_metrics(profile,projected)
        profile, audit["cap2_no_correction"] = adaptive_fields(observations, 2, correction=False)
        language["cap2_no_correction"] = base.language_metrics(profile, projected)
        strategy=base.strategies(recent,history,target)
        enriched_target = [enriched(turn) for turn in target]
        for name, strategy_only in (("S2_faceted", False), ("S2_strategy_only", True)):
            candidate = FacetedS2(history, strategy_only=strategy_only)
            evaluated = base.strategies(recent, candidate, enriched_target)
            strategy["arms"][name] = evaluated["arms"]["S2_full"]
            strategy[name + "_training"] = len(candidate.turns)
            strategy[name + "_rare_strategies"] = evaluated["rare_strategies"]
        target_facets = list(map(facets, target))
        labelled = Counter("unknown" if not (f.situation or f.needs) else "labelled" for f in target_facets)
        stages.append({"sessions":size,"messages":len(rows),"language":language,"language_audit":audit,
            "rag_baseline":base.retrieval(recent,history,target,max(row.id for row in rows)),
            "rag_threshold":rag_scores(engine,target),"strategy":strategy,
            "rag_index":{"history":len(engine.history),"recent":len(engine.recent)},
            "faceted_context_counts":dict(labelled),
            "unknown_strategy_labels":sum(not f.strategy for f in target_facets), "behavior":behavior(subset)})
    sample=sample_for_review(engine,target)
    review_result=local_review(sample) if review else {"status":"pending_human_review","planned_sample":len(sample)}
    return {"stages":stages,"validation_behavior":behavior(validation),"review":review_result}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ("input","consent","output"):
        parser.add_argument("--"+arg,type=Path,required=True)
    parser.add_argument("--review-local",action="store_true",help="Optional on-device interactive annotation")
    args=parser.parse_args()
    if args.review_local and not sys.stdin.isatty():
        parser.error("人工複核須在本機互動終端執行")
    dataset=import_chat(args.input,args.consent,"A",format="json",zone=ZoneInfo("Asia/Taipei"))
    folds=split_sessions(sessions(dataset.messages))
    train,validation=folds["training"],folds["validation"]
    result={"fold_sizes":{key:len(value) for key,value in folds.items()},"holdout_scored":False,
            "synthetic_drift":synthetic_drift(),
            "A":diagnose(train,validation,review=args.review_local),
            "B":diagnose(base.swapped(train),base.swapped(validation),review=args.review_local)}
    with os.fdopen(os.open(args.output,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w",encoding="utf-8") as file:
        json.dump(result,file,ensure_ascii=False,allow_nan=False,indent=2)
        file.write("\n")


if __name__=="__main__":
    main()
