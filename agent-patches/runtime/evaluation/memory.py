"""Case-based Memory lifecycle validation (not an accuracy benchmark)."""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from app.memory.extractor import extract_candidate_memories
from app.memory.scorer import MEMORY_THRESHOLD, calculate_memory_score
from app.memory.semantic import (
    DEFAULT_MEMORY_RELATION_MIN_SCORE,
    DEFAULT_MEMORY_RELATION_TOP_K,
    MemorySemanticRetriever,
    create_memory_semantic_retriever,
)
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore

from .common import (
    append_jsonl,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)


DEFAULT_CASES = Path("evaluation/data/memory_cases.json")


def load_memory_cases(path: Path) -> tuple[datetime, list[dict[str, Any]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    try:
        base_now = datetime.fromisoformat(payload["base_now"].replace("Z", "+00:00"))
        cases = payload["cases"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Invalid memory case file") from exc
    if base_now.tzinfo is None or base_now.utcoffset() is None:
        raise ValueError("base_now must include a timezone")
    if not isinstance(cases, list) or not cases:
        raise ValueError("memory cases must be a non-empty array")
    return base_now, cases


def _candidate_evidence(candidate: dict[str, Any]) -> dict[str, Any]:
    """Scores and the resulting decision for one extracted candidate."""
    evidence: dict[str, Any] = {
        "type": candidate.get("type"),
        "content": candidate.get("content"),
        "confidence": candidate.get("confidence"),
        "sensitive": candidate.get("sensitive"),
        "relation": candidate.get("relation"),
    }
    for dimension in ("personalization", "future_relevance", "persistence"):
        value = candidate.get(dimension) or {}
        evidence[dimension] = value.get("score")
        evidence[f"{dimension}_reason"] = value.get("reason")
    try:
        decision = calculate_memory_score(candidate)
    except ValueError as exc:
        evidence["score_error"] = str(exc)
    else:
        evidence["total_score"] = decision.total_score
        evidence["threshold"] = MEMORY_THRESHOLD
        evidence["should_store"] = decision.should_store
    return evidence


def _snapshot(store: MemoryStore) -> dict[str, Any]:
    rows = store.all_memories()
    statuses = Counter(row["status"] for row in rows)
    return {
        "rows": rows,
        "total_rows": len(rows),
        "status_counts": dict(statuses),
        "max_frequency": max((int(row["frequency"]) for row in rows), default=0),
        "confidences": sorted({str(row["confidence"]) for row in rows}),
    }


def _validate_expectation(
    expected: dict[str, Any],
    snapshot: dict[str, Any],
    operation: dict[str, Any],
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []

    def add(name: str, actual: Any, wanted: Any, passed: bool) -> None:
        checks.append(
            {"name": name, "expected": wanted, "actual": actual, "passed": passed}
        )

    for field in ("total_rows", "max_frequency"):
        if field in expected:
            add(field, snapshot[field], expected[field], snapshot[field] == expected[field])
    for status, wanted in expected.get("status_counts", {}).items():
        actual = snapshot["status_counts"].get(status, 0)
        add(f"status.{status}", actual, wanted, actual == wanted)
    for status, wanted in expected.get("status_counts_at_least", {}).items():
        actual = snapshot["status_counts"].get(status, 0)
        add(
            f"status.{status}_at_least",
            actual,
            wanted,
            actual >= wanted,
        )
    for field in ("new_count", "update_count", "conflict_count", "expired_count"):
        minimum_key = f"{field}_at_least"
        if minimum_key in expected:
            actual = int(operation.get(field, 0))
            wanted = int(expected[minimum_key])
            add(minimum_key, actual, wanted, actual >= wanted)
        elif field in expected:
            actual = int(operation.get(field, 0))
            wanted = int(expected[field])
            add(field, actual, wanted, actual == wanted)
    if "confidence_contains" in expected:
        wanted = expected["confidence_contains"]
        add(
            "confidence_contains",
            snapshot["confidences"],
            wanted,
            wanted in snapshot["confidences"],
        )
    if expected.get("all_active_have_expiry"):
        active = [row for row in snapshot["rows"] if row["status"] == "active"]
        passed = bool(active) and all(row["expires_at"] for row in active)
        add("all_active_have_expiry", passed, True, passed)
    return checks


def evaluate_memory_cases(
    *,
    cases_path: Path = DEFAULT_CASES,
    output_root: Path = Path("evaluation/results"),
    extractor: Callable[..., list[dict[str, Any]]] = extract_candidate_memories,
    retriever: MemorySemanticRetriever | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Execute independent scenarios and report pass/fail evidence, not accuracy.

    ``retriever=None`` compares against the bounded recency window; pass the
    production retriever to exercise the Top-K semantic path the app uses.
    """
    base_now, cases = load_memory_cases(cases_path)
    run_dir = create_run_dir("memory", output_root)
    raw_path = run_dir / "raw.jsonl"
    state_dir = run_dir / "databases"
    state_dir.mkdir()
    write_run_metadata(
        run_dir,
        metric="memory_case_validation",
        configuration={
            "cases_path": str(cases_path.resolve()),
            "case_count": len(cases),
            "base_now": base_now.isoformat(),
            "claim": "case-based validation only; no accuracy is computed",
            "relation_retrieval": (
                {
                    "mode": "semantic",
                    "embedding_model": retriever.embedding_model,
                    "top_k": retriever.top_k,
                    "min_score": retriever.min_score,
                }
                if retriever is not None
                else {"mode": "window"}
            ),
        },
    )

    passed_cases = 0
    failed_cases = 0
    error_cases = 0
    durations: list[float] = []
    case_results: list[dict[str, Any]] = []
    retrieval_totals: Counter[str] = Counter()
    for case in cases:
        store = MemoryStore(state_dir / f"{case['case_id']}.sqlite3")
        store.initialize(now=base_now)
        current_now = base_now
        case_passed = True
        case_error: str | None = None
        step_records: list[dict[str, Any]] = []
        for step_index, step in enumerate(case["steps"], start=1):
            started = time.perf_counter()
            operation: dict[str, Any] = {}
            record: dict[str, Any] = {
                "case_id": case["case_id"],
                "case_kind": case["kind"],
                "step": step_index,
                "action": step["action"],
                "recorded_at": iso_now(),
                "started_at_perf_counter": started,
                "status": "ok",
            }
            try:
                current_now += timedelta(days=float(step.get("advance_days", 0)))
                if step["action"] == "extract":
                    seen_candidates: list[dict[str, Any]] = []

                    def recording_extractor(*args: Any, **kwargs: Any):
                        candidates = extractor(*args, **kwargs)
                        seen_candidates.extend(candidates)
                        return candidates

                    summary = extract_pending_memories(
                        [step["text"]],
                        store=store,
                        extractor=recording_extractor,
                        now=current_now,
                        retriever=retriever,
                    )
                    # A rejected candidate never reaches the database, so without
                    # this the evidence for *why* it was rejected is lost.
                    record["candidates"] = [
                        _candidate_evidence(candidate)
                        for candidate in seen_candidates
                    ]
                    operation = {
                        "source_count": summary.source_count,
                        "candidate_count": summary.candidate_count,
                        "stored_count": summary.stored_count,
                        "rejected_count": summary.rejected_count,
                        "new_count": summary.new_count,
                        "update_count": summary.update_count,
                        "conflict_count": summary.conflict_count,
                        "expired_count": summary.expired_count,
                        "stored_row_ids": list(summary.stored_row_ids),
                        "relation_candidate_count": summary.relation_candidate_count,
                        "semantic_retrieval_count": summary.semantic_retrieval_count,
                        "semantic_fallback_count": summary.semantic_fallback_count,
                    }
                    retrieval_totals.update(
                        {
                            key: operation[key]
                            for key in (
                                "semantic_retrieval_count",
                                "semantic_fallback_count",
                                "relation_candidate_count",
                            )
                        }
                    )
                    record["text"] = step["text"]
                elif step["action"] == "expire":
                    operation = {"expired_count": store.expire_active(now=current_now)}
                else:
                    raise ValueError(f"Unknown memory evaluation action {step['action']!r}")
                completed = time.perf_counter()
                duration_ms = (completed - started) * 1000
                durations.append(duration_ms)
                snapshot = _snapshot(store)
                checks = _validate_expectation(
                    step.get("expected", {}), snapshot, operation
                )
                step_passed = all(check["passed"] for check in checks)
                case_passed = case_passed and step_passed
                record.update(
                    {
                        "completed_at_perf_counter": completed,
                        "duration_ms": duration_ms,
                        "evaluation_now": current_now.isoformat(),
                        "operation": operation,
                        "snapshot": snapshot,
                        "checks": checks,
                        "passed": step_passed,
                    }
                )
            except Exception as exc:
                completed = time.perf_counter()
                case_passed = False
                case_error = f"{type(exc).__name__}: {exc}"
                record.update(
                    {
                        "status": "error",
                        "completed_at_perf_counter": completed,
                        "duration_ms": (completed - started) * 1000,
                        "evaluation_now": current_now.isoformat(),
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                        "passed": False,
                    }
                )
            append_jsonl(raw_path, record)
            step_records.append(record)
            if record["status"] == "error":
                break
        if case_passed:
            passed_cases += 1
        else:
            failed_cases += 1
        if case_error is not None:
            error_cases += 1
        case_results.append(
            {
                "case_id": case["case_id"],
                "kind": case["kind"],
                "passed": case_passed,
                "error": case_error,
                "steps_completed": len(step_records),
            }
        )

    summary = {
        "metric": "memory_case_validation",
        "completed_at": iso_now(),
        "interpretation": (
            "These are named lifecycle cases. passed/failed counts are not a Memory accuracy estimate."
        ),
        "case_count": len(cases),
        "passed_case_count": passed_cases,
        "failed_case_count": failed_cases,
        "error_case_count": error_cases,
        "step_duration_ms": latency_statistics(durations),
        "relation_retrieval": {
            "mode": "semantic" if retriever is not None else "window",
            "top_k": retriever.top_k if retriever is not None else None,
            "min_score": retriever.min_score if retriever is not None else None,
            "semantic_retrievals": retrieval_totals["semantic_retrieval_count"],
            "fallbacks": retrieval_totals["semantic_fallback_count"],
            "relation_candidates_sent": retrieval_totals["relation_candidate_count"],
        },
        "cases": case_results,
        "by_kind": {
            kind: {
                "case_count": sum(item["kind"] == kind for item in case_results),
                "passed": sum(
                    item["kind"] == kind and item["passed"] for item in case_results
                ),
                "failed": sum(
                    item["kind"] == kind and not item["passed"]
                    for item in case_results
                ),
                "errors": sum(
                    item["kind"] == kind and item["error"] is not None
                    for item in case_results
                ),
            }
            for kind in sorted({item["kind"] for item in case_results})
        },
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    parser.add_argument(
        "--retrieval",
        choices=("semantic", "window"),
        default="semantic",
        help="semantic = production Top-K path (default); window = legacy recency window",
    )
    parser.add_argument("--top-k", type=int, default=DEFAULT_MEMORY_RELATION_TOP_K)
    parser.add_argument(
        "--min-score", type=float, default=DEFAULT_MEMORY_RELATION_MIN_SCORE
    )
    args = parser.parse_args()
    retriever = (
        create_memory_semantic_retriever(top_k=args.top_k, min_score=args.min_score)
        if args.retrieval == "semantic"
        else None
    )
    run_dir, summary = evaluate_memory_cases(
        cases_path=args.cases, output_root=args.output_root, retriever=retriever
    )
    print(f"Results: {run_dir.resolve()}")
    print(
        "Memory cases: "
        f"{summary['passed_case_count']} passed, "
        f"{summary['failed_case_count']} failed (not an accuracy claim)"
    )
    return 0 if summary["failed_case_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
