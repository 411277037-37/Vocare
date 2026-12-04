"""Aggregate independently completed blind reviews without mixing them with objective metrics."""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
from statistics import median

from .real_benchmark import ARMS, AXES, REVIEW_FLAGS, save


def summarize(jobs, blind, ratings):
    valid = {entry["blind_id"]: entry for entry in blind}
    by_id = {job["blind_id"]: job for job in jobs}
    seen = set()
    scores, flags = defaultdict(list), defaultdict(list)
    failures = []
    for rating in ratings:
        key = rating["blind_id"]
        if key in seen or key not in valid:
            raise ValueError("Ratings require a unique ID of a successful blinded response")
        seen.add(key)
        arm = by_id[key]["arm"]
        for axis in AXES:
            val = rating["scores"][axis]
            if val is not None:
                if type(val) is not int or val not in (0, 1, 2):
                    raise ValueError(f"Invalid score for {axis}")
                scores[arm, axis].append(val)
        reasons = []
        for flag in REVIEW_FLAGS:
            val = rating["flags"][flag]
            if val is not None:
                if type(val) is not bool:
                    raise ValueError(f"Invalid flag for {flag}")
                flags[arm, flag].append(val)
                if val:
                    reasons.append(flag)
        if reasons or rating["scores"]["response_quality"] == 0:
            failures.append({**valid[key], "arm": arm, "reasons": reasons,
                             "review_notes": rating.get("notes", ""),
                             "reviewed_quality": rating["scores"]["response_quality"]})
    return {
        "rated": len(seen),
        "by_arm": {arm: {
            "scores": {axis: {"n": len(scores[arm, axis]),
                              "median": median(scores[arm, axis]) if scores[arm, axis] else None}
                       for axis in AXES},
            "flags": {flag: {"n": len(flags[arm, flag]), "flagged": sum(flags[arm, flag])}
                      for flag in REVIEW_FLAGS},
        } for arm in ARMS}, "reviewed_failures": failures,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("ratings", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    jobs = json.loads((args.run_dir / "prompts.json").read_text())["jobs"]
    blind = json.loads((args.run_dir / "blind_review.json").read_text())
    ratings = json.loads(args.ratings.read_text())
    if args.output.exists():
        parser.error("Review output must be a new path")
    save(args.output, summarize(jobs, blind, ratings))
