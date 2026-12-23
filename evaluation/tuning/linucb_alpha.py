"""LinUCB exploration coefficient on unused seeds (docs/final-research/parameter-tuning/PROTOCOL.md §6).

    <venv python> evaluation/tuning/linucb_alpha.py --workers 8

The 18 synthetic seniors and the environment are those of evaluation/extended/linucb_extended.py, imported unchanged;
only the seeds (3001–3050) and the grid are new. Every alpha meets the same situations and reply draws per seed, so
alphas are compared in pairs. The replies are hand-written probabilities, not people.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "evaluation/extended"))
import linucb_extended as lx  # noqa: E402
import stats  # noqa: E402

ALPHAS = (0.1, 0.3, 0.5, 0.7, 1.0, 1.5, 2.0, 3.0)
SEEDS = tuple(range(3001, 3051))
OUT = REPO / "docs/final-research/parameter-tuning/results/linucb_alpha.json"


def one(profile, alpha, seed):
    run = lx.run(profile, f"linucb_a{alpha}", seed)
    return profile, alpha, seed, run["average_reward"], run["inappropriate_rate"], run["violation_rate"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    started = time.perf_counter()
    with multiprocessing.Pool(args.workers) as pool:
        rows = pool.starmap(one, [(p, a, s) for s in SEEDS for p in lx.PROFILES for a in ALPHAS], chunksize=8)
    reward = {(p, a, s): r for p, a, s, r, _, _ in rows}
    # One seed's mean over the 18 seniors is one sample.
    per_seed = {a: [statistics.fmean(reward[p, a, s] for p in lx.PROFILES) for s in SEEDS] for a in ALPHAS}
    report = {"seeds": [SEEDS[0], SEEDS[-1]], "profiles": list(lx.PROFILES), "horizon": lx.HORIZON,
              "alphas": {str(a): {**stats.mean_ci(per_seed[a]),
                                  "minus_0.7": stats.mean_ci([x - y for x, y in zip(per_seed[a], per_seed[0.7])]),
                                  "worst_profile": min(((p, statistics.fmean(reward[p, a, s] - reward[p, 0.7, s] for s in SEEDS))
                                                        for p in lx.PROFILES), key=lambda i: i[1]),
                                  "inappropriate_rate": statistics.fmean(r[4] for r in rows if r[1] == a),
                                  "violation_rate": statistics.fmean(r[5] for r in rows if r[1] == a),
                                  "by_profile": {p: statistics.fmean(reward[p, a, s] for s in SEEDS) for p in lx.PROFILES}}
                         for a in ALPHAS},
              "seconds": round(time.perf_counter() - started, 1), "nature": "synthetic seniors, not real users"}
    OUT.write_text(json.dumps(report, ensure_ascii=False, indent=1))
    for a, r in report["alphas"].items():
        d = r["minus_0.7"]
        print(a, round(r["mean"], 4), "vs 0.7", round(d["mean"], 4), [round(d["lower"], 4), round(d["upper"], 4)],
              r["worst_profile"], "violations", r["violation_rate"])
    print("seconds", report["seconds"])


if __name__ == "__main__":
    main()
