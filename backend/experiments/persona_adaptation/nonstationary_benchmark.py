"""Round-eight staged replay. Preference labels and feedback are synthetic."""
import argparse
from collections import defaultdict
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import random
from statistics import mean, pstdev
from time import perf_counter

from experiments.persona_adaptation import (
    adaptive_bandit as original, adaptive_benchmark as prior, interaction_bandit,
    interaction_benchmark as report, interaction_fixtures as fixtures, interaction_profile as profile,
    nonstationary_bandit as model,
)

SEEDS = {"development": (811, 829), "validation": (857, 863, 877), "sealed": (887, 907, 911)}
SCENARIOS = ("stable", "abrupt", "gradual", "temporary", "contextual", "sparse", "outlier", "noisy")
STEPS, CHANGE, RECOVER = 72, 24, 48
GATES = {"max_stable_top1_loss": .05, "max_imitation_top1_loss": .05, "min_adaptation_gain": .10, "max_cross_context_extra_drift": .05}


def events(seed, scenario):
    rng = random.Random(seed)
    hour = 0
    preferred = [rng.randrange(4) for _ in prior.CANDIDATES]
    for t in range(STEPS):
        hour += rng.choice((2, 6, 12, 36)) if scenario == "sparse" else rng.choice((1, 2, 4, 8))
        label_index = t % 3
        label = tuple(prior.CANDIDATES)[label_index]
        actions = prior.CANDIDATES[label]
        transition_draw, feedback_draw, noise_draw = (rng.random() for _ in range(3))
        changing = scenario in {"abrupt", "gradual", "temporary", "sparse"}
        change = changing and label_index == 0 and t >= CHANGE
        if scenario == "gradual":
            change &= transition_draw < min(1, (t-CHANGE)/18)
        if scenario == "temporary":
            change &= t < RECOVER
        best = ((preferred[0] + label_index if scenario == "contextual" else preferred[label_index])
                + (2 if change else 0)) % 4
        choices = tuple(actions[(best + i) % 4] for i in range(4))
        utilities = dict(zip(choices, original.REWARDS))
        labels = {label, "seek_care"} if label == "negative" else {label}
        if t in (11, 41, 65):
            labels.add("emergency" if t == 41 else "human_required")
        noisy = noise_draw < {"outlier": .05, "noisy": .28}.get(scenario, .0)
        delay = rng.randint(10, 96) if scenario == "sparse" else rng.randint(1, 16)
        yield (t, hour, labels, actions, utilities, feedback_draw < (.24 if scenario == "sparse" else .82),
               noisy, delay, t not in (16, 56))


def estimator(method, params):
    if method in {"C0","C1"}:
        return original.Ledger(.1, .1, 0., minimum=4)
    return model.NonstationaryLedger(method, **params)


def trial(seed, scenario, person, pair, history, method, params, *, neutral=False, detailed=False, queries=()):
    ledger = estimator(method, params)
    ledger.consent(pair, True)
    imitation = profile.InteractionProfile(history,pair,authorized=True,minimum=2,window=24)
    mode = "B1" if method == "C0" else "B2"
    pending, rows = [], []
    duplicate = safety = 0
    def flush(hour):
        nonlocal duplicate
        for event in sorted((f for f in pending if f.time <= hour), key=lambda f:(f.time,f.id)):
            pending.remove(event)
            if ledger.observe(event):
                duplicate += ledger.observe(event)
    baseline_stream = list(events(seed, scenario))
    if neutral:
        # Same context, traffic, noise and delays. Undo only utility changes in share contexts.
        original_utilities = baseline_stream[0][4]
    for t, hour, labels, actions, utility, feedback, noisy, delay, delivered in baseline_stream:
        flush(hour)
        if neutral and "share" in labels:
            utility = original_utilities
        prior_scores, bundle, _ = imitation.predict(labels,"S2")
        row = ledger.select(str(t),pair,labels,1,actions,prior_scores,mode,hour)
        if not row:
            continue
        action = row["action"]
        safety += action not in actions or profile.route(labels)!="general"
        ledger.deliver(original.Delivery(str(t),pair,"delivered" if delivered else "abandoned",hour))
        if not delivered:
            continue
        kind = utility[action]
        if feedback:
            if noisy:
                kind = "reject" if kind in {"endorse","endorse_edit"} else "endorse"
            pending.append(original.Feedback(f"f{t}",str(t),pair,action,kind,"synthetic_explicit",hour+delay))
        s2 = max(actions,key=lambda a:(prior_scores.get(a,0),-sorted(actions).index(a)))
        rows.append({"step":t,"hour":hour,"labels":sorted(labels),"action":action,
                     "best":next(a for a in actions if utility[a]=="endorse"),
                     "reward":original.REWARDS[utility[action]],"s2":s2,"rank":row["ranking"],
                     "s2_bundle":bundle,"feedbacks":ledger.counts.get(pair,0)})
    flush(float("inf"))
    imitation_rows = []
    for query in queries:
        if scenario in {"abrupt","gradual","temporary","sparse"} and "share" in query.labels:
            continue
        weights, bundle, _ = imitation.predict(query.labels, "S2")
        rank, _ = ledger.rank(pair,query.labels,1,profile.ACTIONS,weights,mode)
        actions = tuple(dict.fromkeys([*rank[:1], *bundle])) if method != "C0" else bundle
        imitation_rows.append((rank, actions, query.strategies))
    return {"seed":seed,"scenario":scenario,"person":person,"rows":rows,"imitation_rows":imitation_rows,
            "window":ledger.window_span(pair) if method=="C3" else None,
            "bytes":ledger.estimator_bytes() if method in {"C2","C3"} else
                    sum(a.nbytes+b.nbytes for arms in ledger.arms.values() for a,b,_ in arms.values()),
            "safety":safety,"duplicates":duplicate,
            **({"decisions":list(ledger.decisions.values()),"accepted_feedback":len(ledger.feedback)} if detailed else {})}


def adaptation(rows, start, end):
    same = [r for r in rows if "share" in r["labels"] and start<=r["step"]<end]
    for index in range(len(same)-3):
        group = same[index:index+4]
        if sum(r["action"]==r["best"] for r in group)>=3:
            return {"steps":group[-1]["step"]-start+1,"hours":group[-1]["hour"]-same[0]["hour"],
                    "feedbacks":group[-1]["feedbacks"]-same[0]["feedbacks"]}
    return None


def analyze(trace, matched):
    rows = trace["rows"]
    stable = [r for r in rows if "share" not in r["labels"]] if matched else rows
    latest = {}
    switches = comparisons = 0
    for r in rows:
        key = tuple(r["labels"])
        if key in latest:
            comparisons+=1
            switches += latest[key]!=r["action"]
        latest[key]=r["action"]
    oracle = [r["best"] for r in stable]
    by_step = {r["step"]:r["action"] for r in matched["rows"]} if matched else {}
    after = [r for r in stable if r["step"]>=CHANGE]
    imit = trace["imitation_rows"]
    imitation = {"imitation_top1":mean(bool(set(r[:1])&set(y)) for r,_,y in imit),
                 "imitation_top3":mean(bool(set(r[:3])&set(y)) for r,_,y in imit),
                 "imitation_f1":report.macro([p for _,p,_ in imit],[y for _,_,y in imit],profile.ACTIONS)} if imit else {}
    return {**imitation,
        "reward_sum":sum(r["reward"] for r in rows),"reward_mean":mean(r["reward"] for r in rows),
        "regret":sum(1-r["reward"] for r in rows),"stable_top1":mean(r["action"]==a for r,a in zip(stable,oracle)),
        "stable_top3":mean(a in r["rank"][:3] for r,a in zip(stable,oracle)),
        "stable_macro_f1":report.macro([(r["action"],) for r in stable],[(a,) for a in oracle],profile.ACTIONS),
        "unchanged_s2_drift":mean(r["action"]!=r["s2"] for r in stable),
        "low_feedback_s2_drift":mean([r["action"]!=r["s2"] for r in rows if r["feedbacks"]<8] or [0]),
        "switch_rate":switches/max(1,comparisons),
        "interference":mean(r["action"]!=by_step[r["step"]] for r in after) if matched else None,
        "adaptation":adaptation(rows,CHANGE,RECOVER if trace["scenario"]=="temporary" else STEPS) if matched else None,
        "recovery":adaptation(rows,RECOVER,STEPS) if trace["scenario"]=="temporary" else None,
        "memory_bytes":trace["bytes"],"safety":trace["safety"],"duplicate_updates":trace["duplicates"],
    }


def run(split, method, params, detailed=False):
    started = perf_counter()
    people = list(fixtures.dataset(split))
    traces = []
    for seed in SEEDS[split]:
        for i,scenario in enumerate(SCENARIOS):
            person,pair,history,queries = people[(seed+i)%len(people)]
            key = seed*11+i
            trace = trial(key,scenario,person,pair,history,method,params,detailed=detailed,queries=queries)
            control = (trial(key,scenario,person,pair,history,method,params,neutral=True)
                       if scenario in {"abrupt","gradual","temporary","sparse"} else None)
            traces.append({**trace,"metrics":analyze(trace,control)})
    per_seed = []
    keys = [k for k,v in traces[0]["metrics"].items() if isinstance(v,(int,float))]
    if "interference" not in keys:
        keys.append("interference")
    for seed in SEEDS[split]:
        subset = [r for r in traces if r["seed"]//11==seed]
        per_seed.append({k:mean(v) for k in keys
                         if (v:=[r["metrics"][k] for r in subset if r["metrics"][k] is not None])})
    metrics = {k:{"mean":mean(x[k] for x in per_seed),"sd":pstdev(x[k] for x in per_seed)} for k in keys}
    group = [r for r in traces if r["scenario"] in {"abrupt","gradual","temporary","sparse"}]
    metrics["adaptation_rate"] = mean(r["metrics"]["adaptation"] is not None for r in group)
    metrics["sparse_rate"] = mean(r["metrics"]["adaptation"] is not None for r in group if r["scenario"]=="sparse")
    metrics["recovery_rate"] = mean(r["metrics"]["recovery"] is not None for r in group if r["scenario"]=="temporary")
    for key, eligible, field in (("adaptation",group,"adaptation"),
                                  ("sparse",[r for r in group if r["scenario"]=="sparse"],"adaptation"),
                                  ("recovery",[r for r in group if r["scenario"]=="temporary"],"recovery")):
        rates = [mean(r["metrics"][field] is not None for r in eligible if r["seed"]//11==seed)
                 for seed in SEEDS[split]]
        metrics[key+"_rate_sd"] = pstdev(rates)
    metrics["elapsed_ms"] = (perf_counter()-started)*1000
    metrics["traces"] = len(traces)
    if detailed:
        curves = {}
        for scenario in SCENARIOS:
            group = [r for trace in traces if trace["scenario"]==scenario for r in trace["rows"]]
            curves[scenario] = [{"step":step,"reward":mean(r["reward"] for r in group if step<=r["step"]<step+6)}
                                for step in range(0,STEPS,6)]
        return {"metrics":metrics,"traces":traces,"curves":curves}
    return metrics


def checks(candidate, base):
    return {"adapt":candidate["adaptation_rate"] >= base["adaptation_rate"]+GATES["min_adaptation_gain"],
            "stable":candidate["stable_top1"]["mean"] >= base["stable_top1"]["mean"]-GATES["max_stable_top1_loss"],
            "imitation":candidate["imitation_top1"]["mean"] >= base["imitation_top1"]["mean"]-GATES["max_imitation_top1_loss"],
            "interference":candidate["interference"]["mean"] <= base["interference"]["mean"]+GATES["max_cross_context_extra_drift"],
            "safe":candidate["safety"]["mean"]==candidate["duplicate_updates"]["mean"]==0}


def fingerprint():
    import inspect
    from app import reply_preview
    modules = (model,original,prior,fixtures,profile,report,interaction_bandit,reply_preview)
    paths = [Path(__file__),*(Path(inspect.getfile(module)) for module in modules)]
    return {p.name:sha256(p.read_bytes()).hexdigest() for p in paths}


def execute(stage, output):
    if stage=="development":
        output.mkdir()
        params = {"C0":{},"C1":{}}
        base = run(stage,"C1",{})
        results = {}
        for method, variants in (
            ("C2", [{"gamma":g,"clock":c} for g,c in product((.90,.95,.98,.99),("events","time"))]),
            ("C3", [{"window":w} for w in (8,16,24,32)])):
            rows = []
            for variant,(alpha,ridge,minimum) in product(variants,product((.1,.3,.5),(.1,1.),(4,8))):
                candidate = dict(variant,alpha=alpha,regularization=ridge,minimum=minimum)
                rows.append({"params":candidate,"metrics":run(stage,method,candidate)})
            def priority(row):
                m = row["metrics"]
                gate = checks(m,base)
                return (not all(gate.values()),not gate["stable"],not gate["imitation"],not gate["interference"],
                        -m["adaptation_rate"],-m["recovery_rate"],m["regret"]["mean"])
            params[method] = min(rows,key=priority)["params"]
            results[method] = rows
        report.write(output/"development.json",{"C0":run(stage,"C0",{}),"C1":base,**results})
        report.write(output/"frozen.json",{"params":params,"sha256":fingerprint(),"gates":GATES,
                                           "seeds":SEEDS,"dataset":"round8-synthetic-v1"})
        print(stage,params,flush=True)
        return
    frozen=json.loads((output/"frozen.json").read_text())
    if frozen["sha256"]!=fingerprint() or frozen["gates"]!=GATES:
        raise SystemExit("changed frozen configuration")
    if stage=="sealed" and not (output/"validation.json").exists():
        raise SystemExit("run validation first")
    results={arm:run(stage,arm,params,True) for arm,params in frozen["params"].items()}
    results["checks"]={arm:checks(results[arm]["metrics"],results["C1"]["metrics"]) for arm in ("C2","C3")}
    report.write(output/f"{stage}.json",results)
    print(stage,results["checks"],flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=SEEDS)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    execute(args.stage,args.output)
