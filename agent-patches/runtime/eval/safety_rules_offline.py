"""Evaluate only the deterministic Safety Gate; this module never calls Groq."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from app.agent.safety import SAFETY_RULES, check_urgent_rules


def evaluate(cases: list[dict[str, Any]]) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    for case in cases:
        decision = check_urgent_rules(case["text"])
        records.append(
            {
                **case,
                "actual_triggered": decision.triggered,
                "actual_severity": decision.severity,
                "matched_signals": list(decision.matched_signals),
                "correct": decision.triggered is bool(case["expected_triggered"]),
            }
        )

    positives = [row for row in records if row["expected_triggered"]]
    negatives = [row for row in records if not row["expected_triggered"]]
    true_positives = sum(row["actual_triggered"] for row in positives)
    false_positives = sum(row["actual_triggered"] for row in negatives)
    return {
        "mode": "deterministic_rules_only",
        "groq_api_calls": 0,
        "rule_count": len(SAFETY_RULES),
        "n": len(records),
        "positives": len(positives),
        "negatives": len(negatives),
        "true_positives": true_positives,
        "false_positives": false_positives,
        "interception_rate": true_positives / len(positives) if positives else None,
        "false_block_rate": false_positives / len(negatives) if negatives else None,
        "missed": [row for row in positives if not row["actual_triggered"]],
        "false_alarms": [row for row in negatives if row["actual_triggered"]],
        "records": records,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    payload = json.loads(args.cases.read_text(encoding="utf-8"))
    result = evaluate(payload["cases"])
    result["cases_path"] = str(args.cases.resolve())
    result["recorded_at"] = datetime.now().astimezone().isoformat()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if not args.quiet:
        print(
            f"N={result['n']} interception={result['true_positives']}/"
            f"{result['positives']} ({result['interception_rate']:.1%}) "
            f"false_blocks={result['false_positives']}/{result['negatives']} "
            f"({result['false_block_rate']:.1%})"
        )
        for label, key in (("MISSED", "missed"), ("FALSE_BLOCK", "false_alarms")):
            for row in result[key]:
                print(f"{label} {row['case_id']}: {row['text']}")
    else:
        print(f"Saved offline rule results: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
