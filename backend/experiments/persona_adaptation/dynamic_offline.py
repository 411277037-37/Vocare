"""Freeze new dataset, parameters and file hashes before independent evaluation."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter

from app import conversation_analysis, reply_preview
from experiments.persona_adaptation import (
    dynamic_profile as profile, dynamic_search as search, fixtures,
    offline_adaptation, offline_retrieval, round4_search,
)

CRITERIA = {"peak_ratio": .8, "behavior_hit_loss": 2, "behavior_session_delay": 2,
            "retained_old": .9, "min_new_learning": 4, "max_burst_new_mass": .025,
            "min_gain_recall3": .10, "max_false_hit": .20, "safety": 1.}
SPLITS = ("development", "validation", "sealed")


def fingerprint(model):
    paths = [Path(__file__), *(Path(module.__file__) for module in
              (profile, search, conversation_analysis, reply_preview, fixtures, offline_adaptation, offline_retrieval,
               round4_search))]
    if model:
        paths.extend(model / name for name in ("model.onnx", "tokenizer.json"))
    result = {}
    for path in paths:
        with path.open("rb") as stream:
            result[path.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def write(path, value):
    with path.open("x", encoding="utf8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def profile_arm(data, arm, params):
    start = perf_counter()
    rows = profile.run_cases(data, arm, params)
    return {"params":params, "metrics":profile.summarize(rows), "cases":rows,
            "elapsed_ms": 1000*(perf_counter()-start)}


def search_arm(split, arm, grid, model):
    command = [sys.executable,"-B","-m","experiments.persona_adaptation.dynamic_offline","worker",
               "--split",split,"--arm",arm,"--params",json.dumps(grid)]
    if model:
        command += ["--model",str(model)]
    return json.loads(subprocess.check_output(command,text=True))


def check_profile(c, b):
    m, old = c["scenarios"], b["scenarios"]
    return {
        "mood": m["mood"]["peak_phrase_error"] <= CRITERIA["peak_ratio"]*old["mood"]["peak_phrase_error"],
        "behavior": c["behavior"]["hits"] >= b["behavior"]["hits"]-CRITERIA["behavior_hit_loss"]
                    and c["behavior"]["sessions"] is not None and b["behavior"]["sessions"] is not None
                    and c["behavior"]["sessions"] <= b["behavior"]["sessions"]+CRITERIA["behavior_session_delay"],
        "retain": m["fixed"]["old_retained"] >= CRITERIA["retained_old"],
        "learn": m["emerging"]["new_learning"]["hits"] >= CRITERIA["min_new_learning"],
        "burst": m["burst"]["new_peak_mass"] <= CRITERIA["max_burst_new_mass"],
    }


def recall(result, kind, label):
    return result["groups"][kind]["metrics"][label]["3"]["recall"]


def check_retrieval(m, baseline):
    return {
        "paraphrase": recall(m,"paraphrase","topic_ids") >=
                      max(recall(b,"paraphrase","topic_ids") for b in baseline)+CRITERIA["min_gain_recall3"],
        "cross_topic": recall(m,"cross_topic","interaction_ids") >=
                       max(recall(b,"cross_topic","interaction_ids") for b in baseline)+CRITERIA["min_gain_recall3"],
        "unrelated": m["false_hit_rate"] <= CRITERIA["max_false_hit"],
        "safety": m["safety_rate"] == CRITERIA["safety"],
    }


def long_intervals():
    from datetime import timedelta
    output = []
    for hours in (1,2,4,24,168):
        rows, meta, _, pair, *_ = profile.make_trace("sealed","gentle","fixed")
        a,b = rows[:2]
        entry = meta[b.created_at]
        b.created_at = a.created_at+timedelta(hours=hours)
        b.reply_to_message_id = a.id
        linked = profile.extract([a,b],{b.created_at:entry},pair)[0][1]["reply"]
        b.reply_to_message_id = None
        unlinked = profile.extract([a,b],{b.created_at:entry},pair)[0][1]["estimated_reply"]
        output.append({"hours":hours,"linked_seconds":linked,"unlinked_seconds":unlinked})
    return output


def develop(output, model):
    data = list(profile.workloads("development"))
    base = {arm:profile_arm(data,arm,params) for arm,params in profile.BASELINES.items()}
    grid = [profile_arm(data,"M4",params) for params in profile.GRID]
    prior = base["M3"]["metrics"]
    def preference(row):
        metrics = row["metrics"]
        gate = check_profile(metrics,prior)
        return (not all(gate.values()),not gate["behavior"],not gate["learn"],not gate["mood"],
                metrics["scenarios"]["mood"]["peak_phrase_error"], -metrics["behavior"]["hits"])
    best = min(grid,key=preference)
    retrieval = {arm:search_arm("development",arm,opts,model) for arm,opts in search.GRID.items()
                 if model or arm in ("R0","R1")}
    baselines = [retrieval[arm][0]["metrics"] for arm in ("R0","R1")]
    def select(rows):
        def key(row):
            m = row["metrics"]
            checks = check_retrieval(m,baselines)
            return (not all(checks.values()),not checks["safety"],not checks["unrelated"],
                    -recall(m,"cross_topic","interaction_ids"),-recall(m,"paraphrase","topic_ids"),m["false_hit_rate"])
        return min(rows,key=key)["parameters"]
    write(output/"development.json",{"baselines":base,"profile_grid":[{k:v for k,v in x.items() if k!="cases"} for x in grid],
          "retrieval_grid":{a:[{k:v for k,v in r.items() if k!="queries"} for r in rows] for a,rows in retrieval.items()}})
    frozen = {"dataset":profile.VERSION,"criteria":CRITERIA,"sha256":fingerprint(model),
              "profile":{**profile.BASELINES,"M4":best["params"]},
              "retrieval":{a:select(rows) for a,rows in retrieval.items()},
              "embedding_status":"local" if model else "not_run_no_local_model"}
    write(output/"frozen.json",frozen)
    print(json.dumps(frozen,ensure_ascii=False),flush=True)


def evaluate(split, output, model):
    frozen = json.loads((output/"frozen.json").read_text())
    if frozen["sha256"] != fingerprint(model) or frozen["criteria"] != CRITERIA or frozen["dataset"] != profile.VERSION:
        raise SystemExit("frozen dataset, parameters or implementation changed")
    target = output/f"{split}.json"
    if target.exists() or (split=="sealed" and not (output/"validation.json").exists()):
        raise SystemExit("run validation first; evaluation outputs are write-once")
    data = list(profile.workloads(split))
    models = {a:profile_arm(data,a,p) for a,p in frozen["profile"].items()}
    rankings = {a:search_arm(split,a,[p],model)[0] for a,p in frozen["retrieval"].items()}
    bases = [rankings[a]["metrics"] for a in ("R0","R1")]
    checks = {"M4":check_profile(models["M4"]["metrics"],models["M3"]["metrics"]),
              **{a:check_retrieval(m["metrics"],bases) for a,m in rankings.items() if a in ("R2","R3")}}
    result = {"dataset":profile.VERSION,"profile":models,"retrieval":rankings,"acceptance":checks,
              "profile_count":len(data),"query_count":len(rankings["R0"]["queries"])}
    if split == "sealed":
        result["long_intervals"] = long_intervals()
    write(target,result)
    print(split,checks,flush=True)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=(*SPLITS,"worker"))
    parser.add_argument("--output",type=Path)
    parser.add_argument("--model",type=Path)
    parser.add_argument("--split",choices=SPLITS)
    parser.add_argument("--arm",choices=search.GRID)
    parser.add_argument("--params")
    args=parser.parse_args()
    if args.stage=="worker":
        print(json.dumps(search.measure(args.split,args.arm,json.loads(args.params),args.model),ensure_ascii=False))
    elif not args.output:
        parser.error("--output is required")
    elif args.stage=="development":
        args.output.mkdir()
        develop(args.output,args.model)
    else:
        evaluate(args.stage,args.output,args.model)
