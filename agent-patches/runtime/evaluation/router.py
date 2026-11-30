"""Measure four-way Agent Router accuracy from a separate CSV dataset."""

from __future__ import annotations

import argparse
import csv
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from app.agent.router import ALLOWED_ROUTES, DEFAULT_ROUTER_MODEL, route_user_input

from .common import (
    append_jsonl,
    create_run_dir,
    iso_now,
    latency_statistics,
    wilson_interval,
    write_json,
    write_run_metadata,
)


DEFAULT_CASES = Path("evaluation/data/router_cases.csv")


def load_router_cases(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    required = {"case_id", "text", "expected_route"}
    if not rows or not required.issubset(rows[0]):
        raise ValueError(f"Router CSV must contain {sorted(required)}")
    for row in rows:
        if row["expected_route"] not in ALLOWED_ROUTES:
            raise ValueError(
                f"{row['case_id']} has invalid expected route {row['expected_route']!r}"
            )
    return rows


def evaluate_router(
    *,
    cases_path: Path = DEFAULT_CASES,
    output_root: Path = Path("evaluation/results"),
    model: str = DEFAULT_ROUTER_MODEL,
    router: Callable[[str], dict[str, str]] | None = None,
) -> tuple[Path, dict[str, Any]]:
    cases = load_router_cases(cases_path)
    run_dir = create_run_dir("router", output_root)
    raw_path = run_dir / "raw.jsonl"
    write_run_metadata(
        run_dir,
        metric="router_accuracy",
        configuration={
            "cases_path": str(cases_path.resolve()),
            "case_count": len(cases),
            "model": model,
            "labels": sorted(ALLOWED_ROUTES),
            "dataset_construction": (
                f"{len(cases)} manually labeled utterances across four intent "
                "classes, including intentionally ambiguous boundary cases."
            ),
        },
    )
    route = router or (lambda text: route_user_input(text, model=model))
    correct = 0
    latencies: list[float] = []
    predictions: Counter[tuple[str, str]] = Counter()
    failures = 0
    for row in cases:
        started = time.perf_counter()
        record: dict[str, Any] = {
            "case_id": row["case_id"],
            "text": row["text"],
            "expected_route": row["expected_route"],
            "recorded_at": iso_now(),
            "status": "ok",
            "started_at_perf_counter": started,
        }
        try:
            result = route(row["text"])
            completed = time.perf_counter()
            latency_ms = (completed - started) * 1000
            predicted = result["route"]
            is_correct = predicted == row["expected_route"]
            record.update(
                {
                    "completed_at_perf_counter": completed,
                    "latency_ms": latency_ms,
                    "predicted_route": predicted,
                    "reason": result.get("reason", ""),
                    "correct": is_correct,
                }
            )
            latencies.append(latency_ms)
            predictions[(row["expected_route"], predicted)] += 1
            correct += int(is_correct)
        except Exception as exc:
            failures += 1
            completed = time.perf_counter()
            record.update(
                {
                    "status": "error",
                    "completed_at_perf_counter": completed,
                    "latency_ms": (completed - started) * 1000,
                    "correct": False,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
            )
        append_jsonl(raw_path, record)

    confusion = {
        expected: {
            predicted: predictions[(expected, predicted)]
            for predicted in sorted(ALLOWED_ROUTES)
        }
        for expected in sorted(ALLOWED_ROUTES)
    }
    summary = {
        "metric": "router_accuracy",
        "completed_at": iso_now(),
        "n": len(cases),
        "correct": correct,
        "incorrect": len(cases) - correct,
        "errors": failures,
        "accuracy": correct / len(cases),
        "accuracy_ci95": wilson_interval(correct, len(cases)),
        "latency_ms": latency_statistics(latencies),
        "confusion_matrix": confusion,
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--model", default=DEFAULT_ROUTER_MODEL)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    run_dir, summary = evaluate_router(
        cases_path=args.cases,
        output_root=args.output_root,
        model=args.model,
    )
    print(f"Results: {run_dir.resolve()}")
    print(f"Router accuracy: {summary['correct']}/{summary['n']} = {summary['accuracy']:.4f}")
    return 0 if summary["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
