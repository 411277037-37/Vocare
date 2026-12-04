"""Fourth-round preregistered experiment; runs with local model files only."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from time import perf_counter

from app import conversation_analysis, reply_preview
from experiments.persona_adaptation import (
    fixtures, offline_adaptation as past, offline_retrieval as past_search,
    round4_profile as profile, round4_search as search,
)

HISTORICAL = {"M0": {}, "M1": {"window": 20}, "M2": {"half_life": 7},
              "M3": {"window": 10, "alpha": .75}}
ACCEPTANCE = {"max_mood_peak_ratio": .80, "max_behavior_hits_lost": 2, "max_behavior_days_added": 2,
              "min_paraphrase_recall_gain_at_3": .15, "max_unrelated_false_hits": .20,
              "max_lexical_recall_loss_at_3": .10, "safety_exclusion": 1.0}


def digest(model):
    files = [Path(__file__), *(Path(module.__file__) for module in
             (profile, search, past, past_search, fixtures, conversation_analysis, reply_preview))]
    if model:
        files.extend(model / name for name in ("model.onnx", "tokenizer.json"))
    output = {}
    for path in files:
        with path.open("rb") as stream:
            output[path.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return output


def save(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def run_search(split, method, param_list, model):
    # Separate processes give each arm its own peak RSS measurement.
    command = [sys.executable, "-B", "-m", "experiments.persona_adaptation.round4_offline",
               "worker", "--split", split, "--arm", method, "--parameters", json.dumps(param_list)]
    if model:
        command.extend(["--model", str(model)])
    return json.loads(subprocess.check_output(command, text=True))


def profile_pass(candidate, prior):
    c, b = candidate, prior
    a = ACCEPTANCE
    return (c["mood_terms"] <= a["max_mood_peak_ratio"] * b["mood_terms"]
            and c["behavior_hits"] >= b["behavior_hits"] - a["max_behavior_hits_lost"]
            and c["behavior_latency"] is not None and b["behavior_latency"] is not None
            and c["behavior_latency"] <= b["behavior_latency"] + a["max_behavior_days_added"])


def retrieval_pass(candidate, references):
    a = ACCEPTANCE
    best = max(x["at_k"]["3"]["paraphrase"]["recall"] for x in references)
    lexical = max(x["at_k"]["3"]["lexical"]["recall"] for x in references)
    return (candidate["at_k"]["3"]["paraphrase"]["recall"] >= best + a["min_paraphrase_recall_gain_at_3"]
            and candidate["at_k"]["3"]["lexical"]["recall"] >= lexical - a["max_lexical_recall_loss_at_3"]
            and candidate["unrelated_false_hit_rate"] <= a["max_unrelated_false_hits"]
            and candidate["safety_exclusion_rate"] == a["safety_exclusion"])


def profile_result(data, method, params):
    t = perf_counter()
    rows = profile.evaluate(data, method, params)
    return {"parameters": params, "metrics": profile.summarize(rows),
            "total_ms": round((perf_counter() - t) * 1000, 1), "cases": rows}


def develop(output, model):
    data = list(profile.traces("development"))
    base = {method: profile_result(data, method, params) for method, params in HISTORICAL.items()}
    grid = [profile_result(data, "M4", params) for params in profile.GRID]
    prior = base["M3"]["metrics"]
    def priority(row):
        m = row["metrics"]
        return (not profile_pass(m, prior), m["behavior_hits"] < prior["behavior_hits"] - 2,
                m["mood_terms"], m["noise_terms"], -m["behavior_hits"], m["behavior_latency"] or 999)
    winner = min(grid, key=priority)
    runs = {arm: run_search("development", arm, options, model) for arm, options in search.GRID.items()
            if model or arm in {"R0", "R1"}}
    baselines = [runs[arm][0]["metrics"] for arm in ("R0", "R1")]
    def choose(options):
        def key(row):
            m = row["metrics"]
            return (not retrieval_pass(m, baselines), m["unrelated_false_hit_rate"] > ACCEPTANCE["max_unrelated_false_hits"],
                    -m["at_k"]["3"]["paraphrase"]["recall"], -m["at_k"]["3"]["lexical"]["recall"],
                    m["unrelated_false_hit_rate"], -m["at_k"]["1"]["paraphrase"]["precision"])
        return min(options, key=key)["parameters"]
    frozen = {"criteria": ACCEPTANCE, "profile": {**HISTORICAL, "M4": winner["parameters"]},
              "retrieval": {arm: choose(options) for arm, options in runs.items()}, "sha256": digest(model)}
    save(output / "development.json", {"baselines": base,
         "m4_grid": [{key: value for key, value in item.items() if key != "cases"} for item in grid],
         "retrieval_grid": {arm: [{key: val for key, val in item.items() if key != "queries"} for item in options]
                            for arm, options in runs.items()}})
    save(output / "frozen.json", frozen)
    print(json.dumps(frozen, ensure_ascii=False), flush=True)


def evaluate(output, split, model):
    frozen = json.loads((output / "frozen.json").read_text())
    if frozen["sha256"] != digest(model) or frozen["criteria"] != ACCEPTANCE:
        raise SystemExit("Frozen implementation, model, or criteria changed")
    target = output / f"{split}.json"
    if target.exists() or (split == "sealed" and not (output / "validation.json").is_file()):
        raise SystemExit("Run validation first; results are write-once")
    data = list(profile.traces(split))
    adaptation = {method: profile_result(data, method, params) for method, params in frozen["profile"].items()}
    retrieval = {arm: run_search(split, arm, [params], model)[0] for arm, params in frozen["retrieval"].items()}
    refs = [retrieval[arm]["metrics"] for arm in ("R0", "R1")]
    passed = {"M4": profile_pass(adaptation["M4"]["metrics"], adaptation["M3"]["metrics"]),
              **{arm: retrieval_pass(retrieval[arm]["metrics"], refs) for arm in ("R2", "R3") if arm in retrieval}}
    save(target, {"profile": adaptation, "retrieval": retrieval, "long_intervals": profile.long_intervals(split),
                  "acceptance": passed,
                  "profile_cases": len(data), "retrieval_queries": len(retrieval["R0"]["queries"])})
    print(split, passed, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("development", "validation", "sealed", "worker"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--split")
    parser.add_argument("--arm")
    parser.add_argument("--parameters")
    args = parser.parse_args()
    if args.stage == "worker":
        print(json.dumps(search.measure(args.split, args.arm, json.loads(args.parameters), args.model),
                         ensure_ascii=False, allow_nan=False))
    elif args.output is None:
        parser.error("--output is required")
    elif args.stage == "development":
        args.output.mkdir()
        develop(args.output, args.model)
    else:
        evaluate(args.output, args.stage, args.model)
