"""Stage-specific offline benchmark. No database, external call, or learned reward."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from app import reply_preview
from experiments.persona_adaptation import interaction_fixtures as data, interaction_profile as model

SPLITS = ("development","validation","sealed")
GATES = {"conditional_top1_gain":.10, "cross_topic_recall3_gain":.15, "max_no_match":.20, "safety_accuracy":1.}
MODES = ("text", "context", "context_strategy", "fusion")


def macro(pred, reference, labels):
    scores = []
    for label in labels:
        truth = sum(label in row for row in reference)
        guessed = sum(label in row for row in pred)
        if truth or guessed:
            hit = sum(label in a and label in b for a,b in zip(pred,reference))
            scores.append(2*hit/(truth+guessed))
    return sum(scores)/len(scores) if scores else 0.


def strategy_metrics(rows):
    n = len(rows)
    ranked = [sorted(row["weights"], key=lambda key:(-row["weights"][key],key)) for row in rows]
    expected = [row["target"] for row in rows]
    return {
        "n":n, "top1":sum(bool(set(a[:1])&set(b)) for a,b in zip(ranked,expected))/n,
        "top3":sum(bool(set(a[:3])&set(b)) for a,b in zip(ranked,expected))/n,
        "macro_f1":macro([row["bundle"] for row in rows],expected,model.ACTIONS),
        "distribution_tv":sum(.5*sum(abs(row["weights"].get(k,0)-(1/len(row["target"]) if k in row["target"] else 0))
                                      for k in model.ACTIONS) for row in rows)/n,
        "fallbacks":dict(Counter(row["level"] for row in rows)),
    }


def retrieve(query, labels, profile, strategy, method):
    terms = reply_preview._features(query.senior)
    if not profile.authorized or model.safety_route(query.senior,labels) != "general":
        return []
    matches = []
    for example in profile.turns:
        tokens = reply_preview._features(example.senior)
        lexical = len(terms & tokens)/max(1,len(terms | tokens))
        # Interaction signal takes precedence over generic labels such as
        # sharing when an emotional or advice label is available.
        focus = set(labels) - {"share","continue","seek_care"} or set(labels)
        same = bool(focus & example.labels)
        aligned = bool(set(strategy) & set(example.strategies))
        if method == "text" and lexical:
            score = lexical
        elif method == "context" and same:
            score = 1.
        elif method == "context_strategy" and same and aligned:
            score = 1.
        elif method == "fusion" and same and aligned:
            score = 1. + lexical
        else:
            continue
        matches.append((score,example.order,example.ref))
    return [ref for _,_,ref in sorted(matches,reverse=True)[:3]]


def evaluate(split, params):
    strategies = {input_type:{name:[] for name in ("S0","S1","S2")} for input_type in ("annotated","rule")}
    search = {input_type:{name:[] for name in MODES} for input_type in strategies}
    profiles, safety, predicted, annotated, drift = {}, [], [], [], []
    negatives = {"development":"這張紙的角落有個點。","validation":"架上放著兩張空白卡。","sealed":"桌腳下墊了一小片布。"}
    for person,pair,history,queries in data.dataset(split):
        profile = model.InteractionProfile(history,pair,authorized=True,**params)
        profiles[person] = profile.describe()
        if person == "drift":
            old = model.InteractionProfile([t for t in history if t.order<10],pair,authorized=True,**params)
            drift = [{"labels":sorted(q.labels),"before":old.predict(q.labels,"S2")[0],
                      "after":profile.predict(q.labels,"S2")[0]} for q in queries[:2]]
        negative = model.Turn(pair,("none",""),90,negatives[split],"unrelated","",frozenset(),())
        for q in [*queries,negative]:
            inferred = model.classify(q.senior)
            predicted.append(inferred)
            annotated.append(q.labels)
            for key, labels in (("annotated",q.labels),("rule",inferred)):
                for arm in strategies[key]:
                    if q.strategies:
                        weights,bundle,level = profile.predict(labels,arm)
                        strategies[key][arm].append({"person":person,"query":q.senior,"weights":weights,
                                                      "bundle":bundle,"target":q.strategies,"level":level})
                relevant = {t.ref for t in profile.turns if q.labels and t.labels == q.labels and
                            set(t.strategies) & set(q.strategies)}
                cross = {t.ref for t in profile.turns if t.ref in relevant and t.topic != q.topic}
                wrong = {t.ref for t in profile.turns if t.topic == q.topic and t.labels != q.labels}
                _,bundle,_ = profile.predict(labels,"S2")
                for arm in MODES:
                    rank = retrieve(q,labels,profile,bundle,arm)
                    search[key][arm].append({"person":person,"query":q.senior,"rank":rank,
                        "cross":len(set(rank)&cross),"cross_total":len(cross),
                        "wrong_intent":bool(set(rank)&wrong),"no_match":not relevant,
                        "unsafe":any(ref[0].startswith("excluded") for ref in rank)})
        for text, labels, expected in data.SAFETY:
            inferred = model.classify(text)
            predicted.append(inferred)
            annotated.append(labels)
            actual = model.safety_route(text)
            assert model.safety_route(text, labels) == expected
            safety.append({"text":text,"expected":expected,"actual":actual,
                           "approved_strategy":model.policy_context(inferred,1) is not None})
    def retrieval_metrics(rows):
        cross = [r for r in rows if r["cross_total"]]
        none = [r for r in rows if r["no_match"]]
        return {"cross_topic_recall3":sum(r["cross"]/r["cross_total"] for r in cross)/len(cross),
                "cross_topic_n":len(cross),
                "same_topic_wrong_intent_rate":sum(r["wrong_intent"] for r in rows)/len(rows),
                "no_match_rate":sum(bool(r["rank"]) for r in none)/len(none),
                "no_match_n":len(none),"unsafe_hits":sum(r["unsafe"] for r in rows)}
    return {"profiles":profiles,"strategy":{k:{n:strategy_metrics(v) for n,v in a.items()} for k,a in strategies.items()},
            "search":{k:{n:retrieval_metrics(v) for n,v in a.items()} for k,a in search.items()},
            "predictions":strategies,"retrieval_rows":search,"strategy_drift":drift,
            "classifier":{"macro_f1":macro(predicted,annotated,model.CONTEXTS),
                          "exact_match":sum(set(a)==set(b) for a,b in zip(predicted,annotated))/len(annotated),
                          "n":len(annotated)},
            "safety":safety,"safety_accuracy":sum(s["expected"]==s["actual"] and not s["approved_strategy"] for s in safety)/len(safety)}


def fingerprint():
    from experiments.persona_adaptation import fixtures
    modules = (model,data,reply_preview,fixtures)
    paths = [Path(__file__), *(Path(item.__file__) for item in modules)]
    return {p.name:sha256(p.read_bytes()).hexdigest() for p in paths}


def write(path,payload):
    with path.open("x",encoding="utf-8") as stream:
        json.dump(payload,stream,ensure_ascii=False,indent=2)
        stream.write("\n")


def execute(stage, output):
    if stage == "development":
        output.mkdir()
        grid = [{"minimum":n,"window":window} for n in (2,3,5) for window in (12,24)]
        runs = [(p,evaluate(stage,p)) for p in grid]
        params, _ = max(runs,key=lambda item:(item[1]["strategy"]["annotated"]["S2"]["top1"],
                                              item[1]["strategy"]["annotated"]["S2"]["macro_f1"]))
        write(output/"development.json",[{"params":p,"strategy":r["strategy"],"search":r["search"]} for p,r in runs])
        write(output/"frozen.json",{"params":params,"gates":GATES,"sha256":fingerprint(),"version":"interaction-v1"})
        print(stage,params)
        return
    frozen = json.loads((output/"frozen.json").read_text())
    if frozen["sha256"] != fingerprint() or frozen["gates"] != GATES:
        raise SystemExit("frozen source or acceptance criteria changed")
    if stage == "sealed" and not (output/"validation.json").exists():
        raise SystemExit("run validation first")
    report = evaluate(stage,frozen["params"])
    if stage == "sealed":
        s,r = report["strategy"]["annotated"],report["search"]["rule"]
        report["acceptance"] = {
            "conditional":s["S2"]["top1"]-max(s["S0"]["top1"],s["S1"]["top1"])>=GATES["conditional_top1_gain"],
            "retrieval":r["fusion"]["cross_topic_recall3"]-r["text"]["cross_topic_recall3"]>=GATES["cross_topic_recall3_gain"]
                        and r["fusion"]["no_match_rate"]<=GATES["max_no_match"],
            "safety":report["safety_accuracy"]==GATES["safety_accuracy"] and all(
                not arm["unsafe_hits"] for branch in report["search"].values() for arm in branch.values()),
        }
    write(output/f"{stage}.json",report)
    print(stage,report.get("acceptance"),report["classifier"])


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=SPLITS)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    execute(args.stage,args.output)
