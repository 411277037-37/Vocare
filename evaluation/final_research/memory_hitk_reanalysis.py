"""Re-score the frozen memory retrieval runs at Hit@1/3/5/10/16 and MRR@16.

No model is called. The input is the per-query output already saved by `python -m evaluation.memory_benchmark`
(`retrieval_raw.jsonl`: the rank of the gold memory among at most 16 returned candidates, or null). The 2026-12-01
summary only reported K = 1, 4, 8, 16; this script derives the other cut-offs from the same rows and checks that the
shared K values match the original summary exactly.

Usage:
    python3 evaluation/final_research/memory_hitk_reanalysis.py \
        --run before=<dir of memory_benchmark_20261201_v2> --run after=<dir of memory_benchmark_20261202_after> \
        --output docs/final-research/results/memory_hitk.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

CUTS = (1, 3, 5, 10, 16)


def score(rows: list[dict]) -> dict:
    sizes: dict[int, dict] = {}
    for size in sorted({int(row["store_size"]) for row in rows}):
        positive = [row for row in rows if row["store_size"] == size and row["gold"] is not None]
        negative = [row for row in rows if row["store_size"] == size and row["gold"] is None]
        ranks = [row["rank"] for row in positive]
        hits = {k: sum(1 for rank in ranks if rank is not None and rank <= k) for k in CUTS}
        mrr = sum(1.0 / rank for rank in ranks if rank is not None) / len(ranks)
        sizes[size] = {
            "positive_queries": len(positive),
            "hit_at": {str(k): {"hits": hits[k], "rate": round(hits[k] / len(positive), 4)} for k in CUTS},
            "mrr_at_16": round(mrr, 4),
            "missed_at_16": sorted(row["id"] for row in positive if row["rank"] is None),
            "out_of_scope_queries": len(negative),
            "out_of_scope_with_candidates": sum(1 for row in negative if row["candidate_count"] > 0),
            "out_of_scope_ids_with_candidates": sorted(row["id"] for row in negative if row["candidate_count"] > 0),
        }
    return sizes


def check_against_summary(run_dir: Path, sizes: dict) -> list[str]:
    """The K values the original summary reported must come out identical."""
    summary = json.loads((run_dir / "retrieval_summary.json").read_text(encoding="utf-8"))
    problems = []
    for size, values in summary["sizes"].items():
        mine = sizes[int(size)]
        for k, item in values["recall_at_k"].items():
            if k in mine["hit_at"] and abs(mine["hit_at"][k]["rate"] - round(item["estimate"], 4)) > 1e-4:
                problems.append(f"size {size} K={k}: {mine['hit_at'][k]['rate']} vs {item['estimate']}")
        if abs(mine["mrr_at_16"] - round(values["mrr_at_16"], 4)) > 1e-4:
            problems.append(f"size {size} MRR: {mine['mrr_at_16']} vs {values['mrr_at_16']}")
        if mine["out_of_scope_queries"] - mine["out_of_scope_with_candidates"] != values["negative_empty"]:
            problems.append(f"size {size} out-of-scope empty differs")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="append", required=True, help="label=directory")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result: dict = {"method": "re-scored from saved retrieval_raw.jsonl; no model call", "cuts": list(CUTS), "runs": {}}
    for item in args.run:
        label, directory = item.split("=", 1)
        run_dir = Path(directory)
        raw = run_dir / "retrieval_raw.jsonl"
        rows = [json.loads(line) for line in raw.read_text(encoding="utf-8").splitlines() if line.strip()]
        sizes = score(rows)
        result["runs"][label] = {
            "source": run_dir.name,
            "raw_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
            "consistency_with_original_summary": check_against_summary(run_dir, sizes) or "identical",
            "sizes": sizes,
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for label, run in result["runs"].items():
        print(label, run["consistency_with_original_summary"])
        for size, values in run["sizes"].items():
            hits = " ".join(f"@{k}={v['hits']}" for k, v in values["hit_at"].items())
            print(f"  n={size}: {hits} MRR={values['mrr_at_16']} OOS-with-candidates="
                  f"{values['out_of_scope_with_candidates']}/{values['out_of_scope_queries']} missed={values['missed_at_16']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
