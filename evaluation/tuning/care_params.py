"""CareConfig tuning on the near-threshold decision points (docs/final-research/parameter-tuning/PROTOCOL.md).

    PY=<voice project>/.venv-companion/bin/python
    HF_HUB_OFFLINE=1 $PY evaluation/tuning/care_params.py components     # production code: components of every point
    $PY evaluation/tuning/care_params.py tune                            # dev only: sweeps and the chosen values
    $PY evaluation/tuning/care_params.py holdout                         # the holdout, once, for the chosen values
    HF_HUB_OFFLINE=1 $PY evaluation/tuning/care_params.py verify         # production code end to end, 194 scenarios

Every score component, exclusion and gate comes from app/care itself: each point is built in an empty SQLite store,
its earlier questions are delivered and answered through MemoryCareService, and the last sentence is evaluated. Only
the weighted sum and the comparison with the threshold are recomputed, which is what makes 20,000 weightings cheap;
`verify` checks that the production service makes the same decisions with the same configuration.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import random
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
# Another copy of the runtime (the one before the 2026-12-22 changes) can be verified with CARE_RUNTIME=<folder>.
RUNTIME = Path(os.environ.get("CARE_RUNTIME", REPO / "agent-patches/runtime")).resolve()
sys.path.insert(0, str(RUNTIME))
DATASET = HERE / "data/care_points_v1.json"
OUT = REPO / "docs/final-research/parameter-tuning/results"
FEATURES = ("relevance", "importance", "temporal_urgency", "followup_need", "confidence", "recency", "user_preference",
            "context_suitability")
THRESHOLDS = np.round(np.arange(0.30, 0.801, 0.01), 2)
HALF_LIVES = (3.0, 5.0, 7.0, 10.0, 14.0, 21.0)
SEED = 20261222
# The hand-set values in use until 2026-12-22; "current" below always means these.
HAND_SET, HAND_SET_PENALTY, HAND_SET_THRESHOLD = np.array([.20, .15, .15, .15, .10, .10, .05, .10]), 0.30, 0.55
TOP = 50


# --- production code -------------------------------------------------------------------------------------------------
def environment(device: str):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from app.agent.executor import care_block_reason
    from app.memory.semantic import MemorySemanticRetriever
    from app.rag.embedder import MultilingualE5Embedder
    return care_block_reason, MemorySemanticRetriever(MultilingualE5Embedder(device=device))


def play(point, now0, tmp, env, config, sims=None):
    """The point's store with its history, and the decision for its last sentence under `config`."""
    from app.care.service import CareDecision, MemoryCareService, care_question
    from app.memory.storage import MemoryStore
    care_block_reason, retriever = env
    store = MemoryStore(Path(tmp) / f"{point['id']}-{random.random()}.db")
    store.initialize(now=now0 - timedelta(days=60))
    ids = []
    for spec in point["memories"]:
        said = now0 - timedelta(days=spec["said_days"])
        event = now0 + timedelta(hours=spec["event_h"]) if spec["event_h"] is not None else None
        ids.append(store.save_memory({
            "type": spec["kind"], "content": spec["content"], "personalization": {"score": 2, "reason": "p"},
            "future_relevance": {"score": 2, "reason": "p"}, "persistence": {"score": spec["persistence"], "reason": "p"},
            "confidence": spec["confidence"], "sensitive": spec["sensitive"],
            "event_time": event.astimezone(timezone.utc).isoformat() if event else None, "relation": "new",
            "target_memory_id": None, "observed_at": said.astimezone(timezone.utc).isoformat()},
            spec["total"], spec["content"].replace("使用者", "我"), now=said))
        retriever.index_memory_store(store, ids[-1], spec["content"], now=said)
    care = MemoryCareService(store, config=config)
    if point["low_frequency"]:
        care.set_preferences(frequency="low")
    for past in sorted(point["history"], key=lambda h: -h["days_ago"]):
        at = now0 - timedelta(days=past["days_ago"])
        seen = care.evaluate("早安", now=at, route="chat", opening=True)
        [target] = [c for c in seen.candidates if c.memory_id == ids[past["memory"]]]
        # The earlier question is part of the setting (its state is what matters), so 「said today」 may not stop it.
        assert target.reason in {"eligible", "mentioned_today"}, (point["id"], target.reason)
        assert care.mark_delivered(CareDecision(True, "played", candidate=target), care_question(target, at), now=at)
        reply = {None: "我等一下要去市場", "not_improved": "還是一樣", "deferred": "之後再說吧"}[past["answer"]]
        care.observe(reply, now=at + timedelta(minutes=2))
    blocked = care_block_reason(point["text"])
    feedback = care.observe(point["text"], now=now0)
    if sims is None:
        with store.transaction() as connection:
            found = retriever.search([point["text"]], connection=connection, top_k=64, min_score=0.0, now=now0)
        sims = {ids.index(int(m.memory["id"])): float(m.score) for m in found}
    decision = care.evaluate(point["text"], now=now0, route="chat",
                             blocked_reason=blocked or ("just_answered_care" if feedback else None),
                             semantic_scores={ids[i]: s for i, s in sims.items()}, opening=point["opening"])
    return ids, decision, sims


def load():
    data = json.loads(DATASET.read_text())
    return data["points"], datetime.fromisoformat(data["clock"])


def components(args):
    from app.care.config import DEFAULT_CARE_CONFIG
    points, now0 = load()
    env = environment(args.device)
    rows = []
    with tempfile.TemporaryDirectory(prefix="vocare-care-tuning-") as tmp:
        for point in points:
            ids, decision, sims = play(point, now0, tmp, env, DEFAULT_CARE_CONFIG)
            cands = []
            for c in decision.candidates:
                latest = c.components["recency"]
                cands.append({"memory": ids.index(c.memory_id), "kind": c.kind, "eligible": c.eligible, "reason": c.reason,
                              "similarity": c.similarity, "age_days": -7.0 * float(np.log2(latest)),
                              "score": c.score, **{f: c.components[f] for f in FEATURES},
                              "repetition_penalty": c.components["repetition_penalty"]})
            rows.append({"id": point["id"], "candidates": cands, "reason": decision.reason,
                         "triggered": decision.triggered, "sims": sims,
                         "memory": ids.index(decision.candidate.memory_id) if decision.triggered else None})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "components.json").write_text(json.dumps(rows, ensure_ascii=False))
    print("points", len(rows), "with no candidate", sum(not r["candidates"] for r in rows),
          "blocked", {r["reason"] for r in rows if not r["triggered"]})


# --- recomputed decisions --------------------------------------------------------------------------------------------
class Bench:
    """The points of one split as arrays: at most two candidates each."""

    def __init__(self, split):
        points, _ = load()
        rows = {r["id"]: r for r in json.loads((OUT / "components.json").read_text())}
        self.points = [p for p in points if p["split"] == split]
        n = len(self.points)
        self.x = np.zeros((n, 2, len(FEATURES)))
        self.rep, self.age, self.sim = np.zeros((n, 2)), np.zeros((n, 2)), np.full((n, 2), -1.0)
        self.valid, self.index = np.zeros((n, 2), bool), np.full((n, 2), -1)
        self.lexical = np.zeros((n, 2))
        self.low = np.array([p["low_frequency"] for p in self.points])
        self.ask = np.array([p["ask"] for p in self.points])
        self.which = np.array([-1 if p["which"] is None else p["which"] for p in self.points])
        self.family = np.array([p["family"] for p in self.points])
        self.cluster = np.array([p["memories"][0]["content"] for p in self.points])
        gates = {"score_above_threshold", "below_threshold", "context_not_suitable", "no_eligible_candidate", "no_candidate"}
        for i, p in enumerate(self.points):
            row = rows[p["id"]]
            open_turn = row["reason"] in gates
            for j, c in enumerate(row["candidates"][:2]):
                self.x[i, j] = [c[f] for f in FEATURES]
                self.rep[i, j], self.age[i, j] = c["repetition_penalty"], c["age_days"]
                self.valid[i, j], self.index[i, j] = c["eligible"] and open_turn, c["memory"]
                if c["similarity"] is not None:
                    self.sim[i, j] = c["similarity"]
                semantic = min(1.0, max(0.0, (self.sim[i, j] - 0.85) / 0.07))
                self.lexical[i, j] = c["relevance"] if c["relevance"] > semantic + 1e-9 else 0.0
        self.greeting = np.array([p["opening"] for p in self.points])

    def features(self, *, half_life=7.0, floor=0.85, span=0.07):
        x = self.x.copy()
        x[:, :, FEATURES.index("recency")] = 0.5 ** (self.age / half_life)
        if (floor, span) != (0.85, 0.07):
            rel = np.maximum(np.clip((self.sim - floor) / span, 0, 1), self.lexical)
            x[:, :, FEATURES.index("relevance")] = rel
            mid = ~self.greeting
            x[mid, :, FEATURES.index("context_suitability")] = np.where(rel[mid] >= 0.5, 0.8, 0.3)
        return x

    def decide(self, weights, penalty, threshold, *, bump=0.1, gate=0.5, x=None):
        x = self.x if x is None else x
        score = np.clip(x @ np.asarray(weights) - penalty * self.rep, 0, 1)
        usable = self.valid & (x[:, :, FEATURES.index("context_suitability")] >= gate)
        score = np.where(usable, score, -1.0)
        best = score.argmax(axis=1)
        top = score.max(axis=1)
        limit = threshold + np.where(self.low, bump, 0.0)
        asked = top >= limit - 1e-12
        return asked, np.where(asked, self.index[np.arange(len(best)), best], -1), top

    def correct(self, decision):
        asked, memory, _ = decision
        return (asked == self.ask) & (~asked | (self.which < 0) | (memory == self.which))


def balanced(bench, ok, keep=None):
    keep = np.ones(len(ok), bool) if keep is None else keep
    sides = []
    for side in (True, False):
        accuracy = [ok[m].mean() for f in dict.fromkeys(bench.family[bench.ask == side])
                    if (m := (bench.family == f) & keep).any()]
        sides.append(float(np.mean(accuracy)))
    return sum(sides) / 2


def plateau(values, scores):
    """The longest run of consecutive values at the best score (within rounding) and its middle."""
    best, runs, run = max(scores), [], []
    for value, score in zip(values, scores):
        if score >= best - 1e-9:
            run.append(value)
        elif run:
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    longest = max(runs, key=len)
    return {"best": float(best), "from": float(longest[0]), "to": float(longest[-1]),
            "chosen": round(float((longest[0] + longest[-1]) / 2), 3)}


def sweep_threshold(bench, weights, penalty, **kw):
    return [balanced(bench, bench.correct(bench.decide(weights, penalty, t, **kw))) for t in THRESHOLDS]


def by_family(bench, ok):
    return {f: [int(ok[bench.family == f].sum()), int((bench.family == f).sum())] for f in dict.fromkeys(bench.family)}


def tune(_args):
    bench = Bench("dev")
    weights, penalty, threshold = HAND_SET, HAND_SET_PENALTY, HAND_SET_THRESHOLD
    base_ok = bench.correct(bench.decide(weights, penalty, threshold))
    report = {"n": len(bench.ask), "current": {"threshold": threshold, "balanced": balanced(bench, base_ok),
                                               "families": by_family(bench, base_ok)}}
    curve = sweep_threshold(bench, weights, penalty)
    report["threshold"] = {"grid": THRESHOLDS.tolist(), "balanced": curve, **plateau(THRESHOLDS, curve)}
    chosen = report["threshold"]["chosen"]
    report["threshold"]["families"] = by_family(bench, bench.correct(bench.decide(weights, penalty, chosen)))
    single = {}
    for t_name, t in (("at_current_threshold", threshold), ("at_chosen_threshold", chosen)):
        score = lambda **kw: balanced(bench, bench.correct(bench.decide(  # noqa: E731,B023
            kw.pop("w", weights), kw.pop("p", penalty), t, **kw)))  # noqa: B023
        single[t_name] = {
            "repetition_penalty": {f"{p:.2f}": score(p=p) for p in np.arange(0, 0.61, 0.05)},
            "recency_half_life_days": {str(h): score(x=bench.features(half_life=h)) for h in HALF_LIVES},
            "semantic_floor_span": {f"{f:.2f}/{s:.2f}": score(x=bench.features(floor=f, span=s))
                                    for f in (0.82, 0.83, 0.84, 0.85, 0.86, 0.87, 0.88) for s in (0.03, 0.05, 0.07, 0.10)},
            "min_context_suitability": {f"{g:.1f}": score(gate=g) for g in (0.0, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0)},
            "low_frequency_bump": {f"{b:.2f}": score(bump=b) for b in (0, .05, .1, .15, .2, .25, .3)}}
    report["one_at_a_time"] = single

    # Weights: 20,000 draws around the current ones, each with its own threshold; five folds over memory contents.
    rng = np.random.default_rng(SEED)
    draws = np.vstack([weights, rng.dirichlet(weights * 30, 10_000), rng.dirichlet(weights * 100, 10_000)])
    penalties = np.concatenate([[penalty], rng.uniform(0, 0.6, 20_000)])
    clusters = sorted(set(bench.cluster))
    random.Random(SEED).shuffle(clusters)
    fold = np.array([clusters.index(c) % 5 for c in bench.cluster])
    table = np.zeros((len(draws), len(THRESHOLDS), 6), dtype=np.float32)   # five training folds, and all of dev
    keeps = [fold != k for k in range(5)] + [np.ones(len(fold), bool)]
    # balanced() for every keep as one weight vector per point
    weight_of = []
    for keep in keeps:
        w = np.zeros(len(fold))
        for side in (True, False):
            fams = [f for f in dict.fromkeys(bench.family[bench.ask == side]) if ((bench.family == f) & keep).any()]
            for f in fams:
                m = (bench.family == f) & keep
                w[m] = 0.5 / len(fams) / m.sum()
        weight_of.append(w)
    weight_of = np.array(weight_of).T
    for i, (w, p) in enumerate(zip(draws, penalties)):
        _, _, top = decision = bench.decide(w, p, -5.0)
        right = (bench.which < 0) | (decision[1] == bench.which)
        limit = THRESHOLDS[:, None] + np.where(bench.low, 0.1, 0.0)
        asked = top[None, :] >= limit - 1e-12
        ok = (asked == bench.ask) & (~asked | right)
        table[i] = ok @ weight_of
    # Revision R1: the mean over threshold ± 0.02 instead of one point, and the average of the 50 best draws.
    def smooth(curves):
        padded = np.pad(curves, ((0, 0), (2, 2)), mode="edge")
        return np.mean([padded[:, i:i + curves.shape[1]] for i in range(5)], axis=0)

    def choose(k):
        curves = smooth(table[:, :, k])
        top = np.argsort(-curves.max(axis=1), kind="stable")[:TOP]
        w, p = draws[top].mean(axis=0), float(penalties[top].mean())
        w = np.round(w / w.sum(), 2)
        w[int(np.argmax(w))] += round(1.0 - w.sum(), 2)
        p = round(p, 2)
        own = smooth(np.array([[balanced(bench, bench.correct(bench.decide(w, p, t)), keeps[k]) for t in THRESHOLDS]]))[0]
        return w, p, plateau(THRESHOLDS, own.tolist())

    def choose_threshold(k):
        return plateau(THRESHOLDS, smooth(table[:1, :, k])[0].tolist())

    folds = []
    for k in range(5):
        test = fold == k
        w, p, spot = choose(k)
        only = choose_threshold(k)["chosen"]
        folds.append({"fold": k, "n": int(test.sum()),
                      "weights_and_threshold": balanced(bench, bench.correct(bench.decide(w, p, spot["chosen"])), test),
                      "threshold_only": balanced(bench, bench.correct(bench.decide(weights, penalty, only)), test),
                      "current": balanced(bench, base_ok, test), "threshold_only_value": only,
                      "threshold": spot["chosen"], "repetition_penalty": p, "weights": w.round(2).tolist()})
    w, p, spot = choose(5)
    chosen_ok = bench.correct(bench.decide(w, p, spot["chosen"]))
    report["threshold_smoothed"] = choose_threshold(5)
    report["weights"] = {
        "draws": len(draws), "averaged": TOP, "cross_validation": folds,
        "cv_mean": {key: float(np.mean([f[key] for f in folds])) for key in ("weights_and_threshold", "threshold_only", "current")},
        "single_best_point": float(table[:, :, 5].max()),
        "chosen": {"weights": dict(zip(FEATURES, w.round(2).tolist())), "repetition_penalty": p, "threshold": spot["chosen"],
                   "plateau": spot, "balanced": balanced(bench, chosen_ok), "families": by_family(bench, chosen_ok),
                   "curve": [balanced(bench, bench.correct(bench.decide(w, p, t))) for t in THRESHOLDS]}}
    (OUT / "dev.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print("threshold", {k: report["threshold"][k] for k in ("best", "from", "to", "chosen")}, report["threshold_smoothed"])
    print("weights", json.dumps({k: v for k, v in report["weights"].items()}, ensure_ascii=False))


def paired(bench, a, b, resamples=10_000):
    """Balanced(a) − balanced(b), resampling memory contents."""
    rng = np.random.default_rng(SEED)
    names = sorted(set(bench.cluster))
    member = np.array([[c == n for c in bench.cluster] for n in names])
    families = [(side, bench.family == f) for side in (True, False) for f in dict.fromkeys(bench.family[bench.ask == side])]
    diffs = []
    for _ in range(resamples):
        w = rng.multinomial(len(names), [1 / len(names)] * len(names)) @ member
        sides = {True: [], False: []}
        for side, m in families:
            total = w[m].sum()
            if total:
                sides[side].append(((a[m].astype(float) - b[m]) * w[m]).sum() / total)
        if sides[True] and sides[False]:
            diffs.append((np.mean(sides[True]) + np.mean(sides[False])) / 2)
    return {"diff": balanced(bench, a) - balanced(bench, b), "lower": float(np.quantile(diffs, .025)),
            "upper": float(np.quantile(diffs, .975)), "clusters": len(names), "resamples": len(diffs)}


def holdout(_args):
    path = OUT / "holdout.json"
    if path.exists():
        raise SystemExit("the holdout was already scored; it is used once")
    dev, bench = json.loads((OUT / "dev.json").read_text()), Bench("holdout")
    weights, penalty = HAND_SET, HAND_SET_PENALTY
    chosen = dev["weights"]["chosen"]
    setups = {"current": (weights, penalty, 0.55), "threshold": (weights, penalty, dev["threshold"]["chosen"]),
              "threshold_smoothed": (weights, penalty, dev["threshold_smoothed"]["chosen"]),
              "weights": (np.array([chosen["weights"][f] for f in FEATURES]), chosen["repetition_penalty"], chosen["threshold"])}
    ok = {name: bench.correct(bench.decide(*setup)) for name, setup in setups.items()}
    report = {"n": len(bench.ask), "setups": {}}
    for name, right in ok.items():
        asked = bench.decide(*setups[name])[0]
        report["setups"][name] = {
            "threshold": float(setups[name][2]), "balanced": balanced(bench, right), "accuracy": float(right.mean()),
            "asked_when_it_should_not": [int(asked[~bench.ask].sum()), int((~bench.ask).sum())],
            "silent_when_it_should_ask": [int((~asked[bench.ask]).sum()), int(bench.ask.sum())],
            "families": by_family(bench, right)}
    report["threshold_vs_current"] = paired(bench, ok["threshold"], ok["current"])
    report["threshold_smoothed_vs_current"] = paired(bench, ok["threshold_smoothed"], ok["current"])
    report["weights_vs_current"] = paired(bench, ok["weights"], ok["current"])
    report["weights_vs_threshold"] = paired(bench, ok["weights"], ok["threshold"])
    report["curve_after_the_choice"] = {"grid": THRESHOLDS.tolist(), "balanced": sweep_threshold(bench, weights, penalty),
                                        "balanced_chosen_weights": sweep_threshold(bench, setups["weights"][0], setups["weights"][1])}
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in report.items() if k != "curve_after_the_choice"}, ensure_ascii=False, indent=1))


def verify(args):
    """Production service with each configuration: the 346 points and the 194 locked scenarios."""
    from app.care.config import CareConfig, CareWeights
    dev = json.loads((OUT / "dev.json").read_text())
    base = CareConfig(threshold=HAND_SET_THRESHOLD, weights=CareWeights(
        **dict(zip(FEATURES, HAND_SET.tolist())), repetition_penalty=HAND_SET_PENALTY))
    chosen = dev["weights"]["chosen"]
    raw = np.array([chosen["weights"][f] for f in FEATURES])
    raw = raw / raw.sum()
    configs = {"current": base, "threshold": dataclasses.replace(base, threshold=dev["threshold"]["chosen"]),
               "weights": dataclasses.replace(base, threshold=chosen["threshold"], weights=CareWeights(
                   **dict(zip(FEATURES, raw.tolist())), repetition_penalty=chosen["repetition_penalty"]))}
    points, now0 = load()
    env = environment(args.device)
    sys.path.insert(0, str(REPO / "evaluation/extended"))
    import carescore_ablation as ca
    data = json.loads(ca.DATASET.read_text())
    start = datetime.fromisoformat(data["clock_start"])
    labels = json.loads((REPO / "docs/final-research/extended-evaluation/results/carescore/ai_label/labels.json").read_text())
    ai = {s: {t["n"]: t.get("appropriate") for t in row["verdict"]["turns"] if isinstance(t, dict) and "n" in t}
          for s, row in labels["rows"].items()}
    cached = {r["id"]: {int(k): v for k, v in r["sims"].items()} for r in json.loads((OUT / "components.json").read_text())}
    if args.only:
        configs = {args.only: configs[args.only]}
    report, sims = {}, {}
    with tempfile.TemporaryDirectory(prefix="vocare-care-verify-") as tmp:
        for name, config in configs.items():
            entry = {"threshold": config.threshold}
            for split in ("dev", "holdout"):
                bench = Bench(split)
                w = np.array([getattr(config.weights, f) for f in FEATURES])
                asked, memory, _ = bench.decide(w, config.weights.repetition_penalty, config.threshold)
                same = 0
                for i, point in enumerate(bench.points):
                    ids, decision, _ = play(point, now0, tmp, env, config, sims=cached[point["id"]])
                    got = ids.index(decision.candidate.memory_id) if decision.triggered else -1
                    same += decision.triggered == bool(asked[i]) and got == memory[i]
                entry[split] = {"same_as_recomputed": [same, len(bench.points)]}
            ca.make_config = lambda _n, c=config: c
            stats = {"right": 0, "scored": 0, "asked": 0, "should_ask": 0, "false": 0, "should_not": 0, "repeats": 0,
                     "expired": 0, "ai_right": 0, "ai_scored": 0}
            wrong = []
            for scenario in data["scenarios"]:
                result = ca.run_scenario({"care_block_reason": env[0], "retriever": env[1]}, scenario, f"full-{name}", start,
                                         Path(tmp), sims)
                stats["repeats"] += sum(bool(f) for f in ca.repeat_flags(result, scenario))
                for n, t in enumerate(result["turns"], 1):
                    stats["expired"] += t["expired_at_trigger"]
                    label = ai.get(scenario["id"], {}).get(n)
                    if label is not None:
                        stats["ai_scored"] += 1
                        stats["ai_right"] += label == t["triggered"]
                    if t["expect"] is None:
                        continue
                    right = t["expect"] == t["triggered"] and (
                        not t["triggered"] or t["expect_memory"] is None or t["memory"] == t["expect_memory"])
                    stats["scored"] += 1
                    stats["right"] += right
                    stats["should_ask" if t["expect"] else "should_not"] += 1
                    stats["asked"] += t["expect"] and t["triggered"]
                    stats["false"] += not t["expect"] and t["triggered"]
                    if not right:
                        wrong.append([scenario["id"], n, t["text"], t["reason"]])
            entry["locked_194"] = {**{k: int(v) for k, v in stats.items()}, "wrong": wrong}
            report[name] = entry
            print(name, json.dumps({**entry, "locked_194": stats}, ensure_ascii=False, default=int), flush=True)
    (OUT / f"verify{args.tag}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1, default=int))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("components", "tune", "holdout", "verify"))
    parser.add_argument("--device", default="mps")
    parser.add_argument("--tag", default="")
    parser.add_argument("--only", choices=("current", "threshold", "weights"))
    args = parser.parse_args()
    {"components": components, "tune": tune, "holdout": holdout, "verify": verify}[args.step](args)
