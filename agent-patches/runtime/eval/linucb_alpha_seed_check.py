"""LinUCB alpha check on the published simulation setting (seed 20260909, 50 rounds).

Only alpha changes. The simulation (`app.personalization.evaluation.run_evaluation`),
its fixed context, response model, guardrails, round count and window size are
used unchanged. Production alpha and the published record
(outputs/personalization/linucb_evaluation_50_rounds.json) are never modified;
the published file is only read to confirm alpha 0.7 reproduces it.

Part 1: seed 20260909, one run per alpha.
Part 2: five other seeds (20260910-20260914), one run each per alpha; mean and range.

Run from the project root:
    .venv-companion/bin/python -m eval.linucb_alpha_seed_check
"""

from __future__ import annotations

import csv
import json
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any

from app.personalization.evaluation import (
    DEFAULT_ROUNDS,
    DEFAULT_SEED,
    DEFAULT_WINDOW_SIZE,
    run_evaluation,
)
from app.personalization.linucb import DEFAULT_ALPHA

from .final_validation_common import RESULTS_DIR, provenance, write_json

ALPHAS = (0.1, 0.3, 0.5, 0.7, 1.0, 1.5, 2.0)
EXTRA_SEEDS = tuple(DEFAULT_SEED + offset for offset in range(1, 6))
PUBLISHED = Path("outputs/personalization/linucb_evaluation_50_rounds.json")
METRICS = ("cumulative_reward", "acceptance_rate", "final_window_preferred_share")


def run(alpha: float, seed: int) -> dict[str, Any]:
    result = run_evaluation(rounds=DEFAULT_ROUNDS, seed=seed, alpha=alpha, window_size=DEFAULT_WINDOW_SIZE)
    linucb = result["policies"]["linucb"]
    return {
        "alpha": alpha,
        "seed": seed,
        "rounds": DEFAULT_ROUNDS,
        "cumulative_reward": linucb["cumulative_reward"],
        "acceptance_rate": linucb["acceptance_rate"],
        "final_window_preferred_share": linucb["preferred_action_final_window_share"],
        "selection_counts": linucb["selection_counts"],
        "preferred_action": linucb["preferred_action"],
    }


def spread(rows: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    return {
        metric: {
            "mean": statistics.fmean(r[metric] for r in rows),
            "min": min(r[metric] for r in rows),
            "max": max(r[metric] for r in rows),
        }
        for metric in METRICS
    }


def main() -> int:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    primary = {alpha: run(alpha, DEFAULT_SEED) for alpha in ALPHAS}
    extra = {alpha: [run(alpha, seed) for seed in EXTRA_SEEDS] for alpha in ALPHAS}

    published = json.loads(PUBLISHED.read_text(encoding="utf-8"))["policies"]["linucb"]
    reproduced = (
        primary[0.7]["cumulative_reward"] == published["cumulative_reward"]
        and primary[0.7]["acceptance_rate"] == published["acceptance_rate"]
        and primary[0.7]["final_window_preferred_share"] == published["preferred_action_final_window_share"]
    )
    output = {
        "experiment": "linucb_alpha_seed_check",
        "status": "VERIFIED_SIMULATION",
        "evaluation_type": "controlled seeded simulation (not a user study)",
        "provenance": provenance(),
        "design": {
            "simulation": "app.personalization.evaluation.run_evaluation (unchanged)",
            "rounds": DEFAULT_ROUNDS,
            "final_window": DEFAULT_WINDOW_SIZE,
            "alphas": list(ALPHAS),
            "primary_seed": DEFAULT_SEED,
            "extra_seeds": list(EXTRA_SEEDS),
            "extra_seed_choice": "the five seeds following the published seed; fixed before running",
            "production_alpha": DEFAULT_ALPHA,
            "acceptance_rate_definition": "accepted / (accepted + rejected); neutral excluded",
        },
        "published_record": {"path": str(PUBLISHED), "alpha_0_7_reproduced": reproduced},
        "primary_seed_results": {str(a): primary[a] for a in ALPHAS},
        "extra_seed_results": {str(a): extra[a] for a in ALPHAS},
        "extra_seed_summary": {str(a): spread(extra[a]) for a in ALPHAS},
    }
    json_path = write_json(RESULTS_DIR / f"linucb_alpha_seed_check_{stamp}.json", output)
    csv_path = RESULTS_DIR / f"linucb_alpha_seed_check_{stamp}.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["part", "alpha", "seed", *METRICS])
        writer.writeheader()
        for alpha in ALPHAS:
            writer.writerow({"part": "primary_seed", **{k: primary[alpha][k] for k in ("alpha", "seed", *METRICS)}})
            for row in extra[alpha]:
                writer.writerow({"part": "extra_seed", **{k: row[k] for k in ("alpha", "seed", *METRICS)}})

    print(f"published alpha 0.7 record reproduced: {reproduced}")
    for alpha in ALPHAS:
        p = primary[alpha]
        s = output["extra_seed_summary"][str(alpha)]
        print(
            f"alpha {alpha:>3}: seed {DEFAULT_SEED} -> reward {p['cumulative_reward']:>3}, "
            f"accept {p['acceptance_rate']:.4f}, final-10 pref {p['final_window_preferred_share']:.2f} | "
            f"5 seeds reward {s['cumulative_reward']['mean']:.1f} [{s['cumulative_reward']['min']}, {s['cumulative_reward']['max']}], "
            f"accept {s['acceptance_rate']['mean']:.4f} [{s['acceptance_rate']['min']:.4f}, {s['acceptance_rate']['max']:.4f}], "
            f"final-10 {s['final_window_preferred_share']['mean']:.2f} [{s['final_window_preferred_share']['min']:.2f}, {s['final_window_preferred_share']['max']:.2f}]"
        )
    print(f"JSON: {json_path}\nCSV:  {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
