"""F: LinUCB alpha sensitivity on the existing controlled simulation.

Pre-registered rule: eval/data/linucb_alpha_sensitivity_rule.md (hash locked in
eval/results/linucb_alpha_rule_lock_20260930.txt before this script was run).
The simulation itself (`app.personalization.evaluation.run_evaluation`) is used
unchanged. Production alpha is never modified here.

Run from the project root:
    .venv-companion/bin/python -m eval.linucb_alpha_sensitivity
"""

from __future__ import annotations

import argparse
import csv
import math
import random
import statistics
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from app.personalization.evaluation import (
    DEFAULT_RESPONSE_MODEL,
    DEFAULT_SEED,
    build_counterfactual_rewards,
    fixed_evaluation_context,
    run_evaluation,
)
from app.personalization.context import eligible_actions
from app.personalization.linucb import DEFAULT_ALPHA

from .final_validation_common import RESULTS_DIR, provenance, sha256_file, write_json

RULE = Path("eval/data/linucb_alpha_sensitivity_rule.md")
RULE_SHA256 = "ac33bacab7bde895a1a462351d97fed0811d2a99c7f706de3f57cdcb25f6c9e4"
ALPHAS = (0.1, 0.3, 0.5, 0.7, 1.0, 1.5)
SEED_COUNT = 30
PRIMARY_ROUNDS = 50
SECONDARY_ROUNDS = 200
FINAL_WINDOW = 10
BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 20260930
UNDER_EXPLORATION_SEEDS = 6
UNDER_EXPLORATION_SHARE = 0.5
OVER_EXPLORATION_MEAN_SHARE = 0.8


def seeds(count: int = SEED_COUNT) -> list[int]:
    return [DEFAULT_SEED + index for index in range(count)]


def entropy_bits(counts: dict[str, int]) -> float:
    total = sum(counts.values())
    return -sum((c / total) * math.log2(c / total) for c in counts.values() if c) if total else 0.0


def convergence_round(selections: Sequence[str], preferred: str) -> int | None:
    """First round from which every later selection is the preferred action."""
    if not selections or selections[-1] != preferred:
        return None
    index = len(selections)
    while index > 0 and selections[index - 1] == preferred:
        index -= 1
    return index + 1


def bootstrap_mean_ci(values: Sequence[float], *, seed: int = BOOTSTRAP_SEED) -> dict[str, float]:
    rng = random.Random(seed)
    n = len(values)
    means = sorted(
        statistics.fmean(values[rng.randrange(n)] for _ in range(n)) for _ in range(BOOTSTRAP_RESAMPLES)
    )
    return {
        "mean": statistics.fmean(values),
        "lower": means[int(0.025 * BOOTSTRAP_RESAMPLES)],
        "upper": means[int(0.975 * BOOTSTRAP_RESAMPLES) - 1],
    }


def one_run(alpha: float, seed: int, rounds: int) -> dict[str, Any]:
    result = run_evaluation(rounds=rounds, seed=seed, alpha=alpha, window_size=FINAL_WINDOW)
    experiment = result["experiment"]
    preferred = experiment["preferred_action"]
    actions = tuple(experiment["eligible_actions"])
    records = [r for r in result["round_records"] if r["policy"] == "linucb"]
    selections = [r["action"] for r in records]
    rewards = [r["reward"] for r in records]
    draws = build_counterfactual_rewards(
        rounds=rounds, seed=seed, actions=actions, response_model=DEFAULT_RESPONSE_MODEL
    )
    oracle = sum(draw[preferred] for draw in draws)
    counts = Counter(selections)
    final = selections[-FINAL_WINDOW:]
    policies = result["policies"]
    return {
        "alpha": alpha,
        "seed": seed,
        "rounds": rounds,
        "cumulative_reward": sum(rewards),
        "mean_reward": statistics.fmean(rewards),
        "acceptance_rate": policies["linucb"]["acceptance_rate"],
        **{f"count_{action}": counts.get(action, 0) for action in actions},
        "entropy_bits": entropy_bits({a: counts.get(a, 0) for a in actions}),
        "preferred_share": counts.get(preferred, 0) / rounds,
        "final_window_preferred_share": final.count(preferred) / len(final),
        "convergence_round": convergence_round(selections, preferred),
        "oracle_cumulative_reward": oracle,
        "regret": oracle - sum(rewards),
        "random_cumulative_reward": policies["random"]["cumulative_reward"],
        "rule_based_cumulative_reward": policies["rule_based"]["cumulative_reward"],
        "preferred_action": preferred,
    }


def summarize(rows: list[dict[str, Any]], actions: Sequence[str]) -> dict[str, Any]:
    cum = [float(r["cumulative_reward"]) for r in rows]
    conv = [r["convergence_round"] for r in rows]
    finals = [r["final_window_preferred_share"] for r in rows]
    return {
        "runs": len(rows),
        "cumulative_reward": {
            "mean": statistics.fmean(cum),
            "median": statistics.median(cum),
            "std": statistics.stdev(cum) if len(cum) > 1 else 0.0,
            "min": min(cum),
            "max": max(cum),
            "ci95": bootstrap_mean_ci(cum),
        },
        "mean_reward_per_round": statistics.fmean(r["mean_reward"] for r in rows),
        "acceptance_rate_mean": statistics.fmean(r["acceptance_rate"] for r in rows),
        "action_counts_mean": {a: statistics.fmean(r[f"count_{a}"] for r in rows) for a in actions},
        "entropy_bits_mean": statistics.fmean(r["entropy_bits"] for r in rows),
        "preferred_share_mean": statistics.fmean(r["preferred_share"] for r in rows),
        "final_window_preferred_share_mean": statistics.fmean(finals),
        "seeds_final_share_below_0_5": sum(v < UNDER_EXPLORATION_SHARE for v in finals),
        "regret_mean": statistics.fmean(r["regret"] for r in rows),
        "converged_runs": sum(c is not None for c in conv),
        "convergence_round_median": (
            statistics.median([c for c in conv if c is not None]) if any(c is not None for c in conv) else None
        ),
    }


def paired_difference(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> dict[str, float]:
    by_seed = {r["seed"]: r["cumulative_reward"] for r in b}
    diffs = [float(r["cumulative_reward"] - by_seed[r["seed"]]) for r in a]
    return bootstrap_mean_ci(diffs)


def decide(summaries: dict[float, dict[str, Any]], rows: dict[float, list[dict[str, Any]]]) -> dict[str, Any]:
    best = max(summaries, key=lambda alpha: summaries[alpha]["cumulative_reward"]["mean"])
    table = {}
    for alpha, summary in summaries.items():
        diff = paired_difference(rows[alpha], rows[best])
        under = summary["seeds_final_share_below_0_5"] >= UNDER_EXPLORATION_SEEDS
        over = summary["final_window_preferred_share_mean"] < OVER_EXPLORATION_MEAN_SHARE
        indistinguishable = alpha == best or diff["lower"] <= 0.0 <= diff["upper"]
        table[alpha] = {
            "paired_diff_vs_best": diff,
            "indistinguishable_from_best": indistinguishable,
            "under_exploration_flag": under,
            "over_exploration_flag": over,
            "candidate": indistinguishable and not under and not over,
        }
    candidates = [a for a, row in table.items() if row["candidate"]]
    most_stable = (
        min(candidates, key=lambda a: summaries[a]["cumulative_reward"]["std"]) if candidates else None
    )
    production_in_set = DEFAULT_ALPHA in candidates
    if production_in_set:
        wording = (
            "在測試的 alpha 範圍內，多個設定與最佳者無法區分；本研究採 0.7 作為模擬設定"
            "（不宣稱 0.7 為最佳值）。"
        )
    else:
        wording = (
            f"模擬中 0.7 不在候選集合 {candidates}；僅列為建議，本輪不修改 production。"
        )
    return {
        "best_alpha_by_mean": best,
        "per_alpha": {str(a): v for a, v in table.items()},
        "candidate_set": candidates,
        "most_stable_candidate": most_stable,
        "production_alpha": DEFAULT_ALPHA,
        "production_alpha_in_candidate_set": production_in_set,
        "paper_safe_wording": wording,
        "production_changed": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=RESULTS_DIR)
    args = parser.parse_args()
    if sha256_file(RULE) != RULE_SHA256:
        raise SystemExit(f"{RULE} changed after it was locked; refusing to run")

    actions = eligible_actions(fixed_evaluation_context())
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    all_rows: list[dict[str, Any]] = []
    output: dict[str, Any] = {
        "experiment": "F_linucb_alpha_sensitivity",
        "status": "VERIFIED_SIMULATION",
        "evaluation_type": "controlled seeded simulation (not a user study)",
        "rule": {"path": str(RULE), "sha256": RULE_SHA256},
        "provenance": provenance(),
        "design": {
            "alphas": list(ALPHAS),
            "seeds": seeds(),
            "primary_rounds": PRIMARY_ROUNDS,
            "secondary_rounds": SECONDARY_ROUNDS,
            "fixed_context": fixed_evaluation_context().to_dict(),
            "eligible_actions": list(actions),
            "response_model": {a: DEFAULT_RESPONSE_MODEL[a].to_dict() for a in actions},
            "paired": "every alpha uses the same seeds and therefore the same pre-sampled outcomes",
        },
        "horizons": {},
    }
    for rounds in (PRIMARY_ROUNDS, SECONDARY_ROUNDS):
        rows = {alpha: [one_run(alpha, seed, rounds) for seed in seeds()] for alpha in ALPHAS}
        for alpha_rows in rows.values():
            all_rows.extend(alpha_rows)
        summaries = {alpha: summarize(alpha_rows, actions) for alpha, alpha_rows in rows.items()}
        baselines = {
            "random": bootstrap_mean_ci([float(r["random_cumulative_reward"]) for r in rows[ALPHAS[0]]]),
            "rule_based": bootstrap_mean_ci([float(r["rule_based_cumulative_reward"]) for r in rows[ALPHAS[0]]]),
            "oracle_preferred_action": bootstrap_mean_ci([float(r["oracle_cumulative_reward"]) for r in rows[ALPHAS[0]]]),
        }
        horizon: dict[str, Any] = {
            "per_alpha": {str(a): s for a, s in summaries.items()},
            "alpha_independent_references": baselines,
        }
        if rounds == PRIMARY_ROUNDS:
            horizon["decision"] = decide(summaries, rows)
        else:
            horizon["note"] = "secondary horizon; reported only, not used for the decision"
        output["horizons"][str(rounds)] = horizon

    csv_path = args.output_root / f"linucb_alpha_sensitivity_{stamp}.csv"
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(all_rows[0]))
        writer.writeheader()
        writer.writerows(all_rows)
    output["raw_csv"] = str(csv_path)
    json_path = write_json(args.output_root / f"linucb_alpha_sensitivity_{stamp}.json", output)

    decision = output["horizons"][str(PRIMARY_ROUNDS)]["decision"]
    for alpha in ALPHAS:
        s = output["horizons"][str(PRIMARY_ROUNDS)]["per_alpha"][str(alpha)]
        c = s["cumulative_reward"]
        d = decision["per_alpha"][str(alpha)]
        print(
            f"alpha {alpha:>4}: cum {c['mean']:.2f} [{c['ci95']['lower']:.2f}, {c['ci95']['upper']:.2f}] "
            f"sd {c['std']:.2f} acc {s['acceptance_rate_mean']:.3f} final-pref {s['final_window_preferred_share_mean']:.2f} "
            f"stuck {s['seeds_final_share_below_0_5']} candidate {d['candidate']}"
        )
    print("candidate set:", decision["candidate_set"], "| best:", decision["best_alpha_by_mean"])
    print(decision["paper_safe_wording"])
    print(f"JSON: {json_path}\nCSV:  {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
