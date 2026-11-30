"""Predeclared input-cluster selection on development traces, never formal data."""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

import numpy as np

from eval.final_validation_common import write_json


def load(path: Path) -> tuple[dict, list[dict]]:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    measured = [r for r in rows if not r["warmup"]]
    groups = defaultdict(list)
    for row in measured:
        if row["mode"] == "streaming" and row["status"] == "ok":
            timeline = row["timeline"]
            start, end = timeline.get("first_llm_token_ts"), timeline.get("first_audio_playback_ts")
            if start is not None and end is not None:
                groups[row["pair_id"].rsplit("_r", 1)[0]].append((end - start) * 1000)
    return dict(groups), measured


def select(baseline: Path, candidate: Path) -> dict:
    before, baseline_rows = load(baseline)
    after, candidate_rows = load(candidate)
    common = sorted(before.keys() & after.keys())
    deltas = [float(np.median(after[k]) - np.median(before[k])) for k in common]
    rng = np.random.default_rng(20261003)
    samples = np.asarray(deltas)
    boot = np.median(samples[rng.integers(0, len(samples), size=(10000, len(samples)))], axis=1) if deltas else []
    ci = np.percentile(boot, [2.5, 97.5]).tolist() if deltas else [None, None]
    median_delta = float(np.median(samples)) if deltas else None
    baseline_p95 = float(np.percentile([v for values in before.values() for v in values], 95)) if before else None
    candidate_p95 = float(np.percentile([v for values in after.values() for v in values], 95)) if after else None
    integrity = bool(candidate_rows) and all(r["correct"] for r in candidate_rows)
    # There must be a full 20-input candidate streaming arm, not a conveniently
    # routed subset. Failures remain in the raw result and reject adoption.
    complete = len(after) >= 20 and all(r["status"] == "ok" for r in candidate_rows)
    adopt = bool(complete and integrity and ci[1] is not None and ci[1] < 0
                 and median_delta <= -50 and candidate_p95 <= baseline_p95)
    return {"status": "DEVELOPMENT_ONLY", "baseline": str(baseline), "candidate": str(candidate),
            "metric": "LLM first visible token → actual first-audio callback",
            "per_input_aggregation": "median within each experiment; compare common inputs",
            "common_input_count": len(common), "input_deltas_candidate_minus_baseline_ms": dict(zip(common, deltas)),
            "median_delta_ms": median_delta, "ci95": ci, "bootstrap_seed": 20261003, "bootstrap_samples": 10000,
            "baseline_p95_ms": baseline_p95, "candidate_p95_ms": candidate_p95,
            "candidate_integrity_ok": integrity, "candidate_complete_all_chat": complete,
            "adopt": adopt, "production_choice": "core_clause" if adopt else "unchanged",
            "selection_rule": "20 full candidate inputs; integrity; CI upper < 0; median improvement >= 50 ms; no P95 worsening",
            "baseline_invalid_or_failed": [r["run_id"] for r in baseline_rows if r["status"] != "ok"],
            "candidate_invalid_or_failed": [r["run_id"] for r in candidate_rows if r["status"] != "ok"],
            "not_a_paper_accuracy_or_formal_latency_claim": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = select(args.baseline, args.candidate)
    write_json(args.output, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
