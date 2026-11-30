"""Validate Memory expiration policy without extraction or should-store."""

from __future__ import annotations

import argparse
import copy
import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from app.memory.storage import MemoryStore

from .common import (
    append_jsonl,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)


# v2: layered lifetimes (2026-11-30). memory_expiration_cases.json (v1) is the 2026-09-22 policy behind the formal
# result memory_expiration_20260922_213624_640077 and passes only on code from before that change.
DEFAULT_CASES = Path("evaluation/data/memory_expiration_cases_v2.json")


def _load(path: Path) -> tuple[datetime, str, list[dict[str, Any]]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    base_now = datetime.fromisoformat(payload["base_now"].replace("Z", "+00:00"))
    if base_now.tzinfo is None or base_now.utcoffset() is None:
        raise ValueError("base_now must include a timezone")
    cases = payload.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("expiration cases must be a non-empty list")
    return base_now, str(payload.get("construction", "")), cases


def _snapshot(store: MemoryStore) -> dict[str, Any]:
    rows = store.all_memories()
    return {
        "rows": rows,
        "status_counts": dict(Counter(row["status"] for row in rows)),
    }


def _checks(expected: dict[str, Any], snapshot: dict[str, Any], operation: dict[str, Any]):
    rows = snapshot["rows"]
    active_or_latest = rows[-1] if rows else {}
    values = {
        "status": active_or_latest.get("status"),
        "expires_at": active_or_latest.get("expires_at"),
        "frequency": active_or_latest.get("frequency"),
        "expired_count": operation.get("expired_count"),
    }
    return [
        {
            "name": name,
            "expected": wanted,
            "actual": values.get(name),
            "passed": values.get(name) == wanted,
        }
        for name, wanted in expected.items()
    ]


def evaluate_memory_expiration(
    *,
    cases_path: Path = DEFAULT_CASES,
    output_root: Path = Path("evaluation/results"),
) -> tuple[Path, dict[str, Any]]:
    base_now, construction, cases = _load(cases_path)
    run_dir = create_run_dir("memory_expiration", output_root)
    raw_path = run_dir / "raw.jsonl"
    databases = run_dir / "databases"
    databases.mkdir()
    write_run_metadata(
        run_dir,
        metric="memory_expiration_mechanism_validation",
        configuration={
            "cases_path": str(cases_path.resolve()),
            "case_count": len(cases),
            "construction": construction,
            "should_store_excluded": True,
            "llm_extraction_excluded": True,
        },
    )

    durations: list[float] = []
    case_results: list[dict[str, Any]] = []
    for case in cases:
        store = MemoryStore(databases / f"{case['case_id']}.sqlite3")
        store.initialize(now=base_now)
        current_now = base_now
        target_row_id: int | None = None
        case_passed = True
        for step_index, step in enumerate(case["steps"], start=1):
            if "at" in step:
                current_now = datetime.fromisoformat(step["at"].replace("Z", "+00:00"))
            started = time.perf_counter()
            operation: dict[str, Any] = {}
            try:
                if step["action"] in {"seed", "update"}:
                    candidate = copy.deepcopy(step["candidate"])
                    if step["action"] == "update":
                        if target_row_id is None:
                            raise ValueError("update requires an earlier seed")
                        candidate["target_memory_id"] = target_row_id
                    row_id = store.save_memory(
                        candidate,
                        int(step["total_score"]),
                        step["source_text"],
                        now=current_now,
                    )
                    if target_row_id is None:
                        target_row_id = row_id
                    operation = {"row_id": row_id, "accepted_fixture": True}
                elif step["action"] == "expire":
                    operation = {"expired_count": store.expire_active(now=current_now)}
                else:
                    raise ValueError(f"Unknown action {step['action']!r}")
                snapshot = _snapshot(store)
                checks = _checks(step.get("expected", {}), snapshot, operation)
                passed = all(check["passed"] for check in checks)
                case_passed = case_passed and passed
                status = "ok"
                error = None
            except Exception as exc:
                snapshot = _snapshot(store)
                checks = []
                passed = False
                case_passed = False
                status = "error"
                error = f"{type(exc).__name__}: {exc}"
            completed = time.perf_counter()
            duration_ms = (completed - started) * 1000
            durations.append(duration_ms)
            append_jsonl(
                raw_path,
                {
                    "case_id": case["case_id"],
                    "step": step_index,
                    "action": step["action"],
                    "evaluation_now": current_now.isoformat(),
                    "recorded_at": iso_now(),
                    "started_at_perf_counter": started,
                    "completed_at_perf_counter": completed,
                    "duration_ms": duration_ms,
                    "status": status,
                    "error": error,
                    "operation": operation,
                    "snapshot": snapshot,
                    "checks": checks,
                    "passed": passed,
                },
            )
        case_results.append({"case_id": case["case_id"], "passed": case_passed})

    passed = sum(case["passed"] for case in case_results)
    summary = {
        "metric": "memory_expiration_mechanism_validation",
        "completed_at": iso_now(),
        "interpretation": (
            "Storage/policy case validation only. Candidates are preaccepted; "
            "LLM extraction and should-store are deliberately excluded."
        ),
        "case_count": len(case_results),
        "passed_case_count": passed,
        "failed_case_count": len(case_results) - passed,
        "step_duration_ms": latency_statistics(durations),
        "cases": case_results,
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    run_dir, summary = evaluate_memory_expiration(
        cases_path=args.cases,
        output_root=args.output_root,
    )
    print(f"Results: {run_dir.resolve()}")
    print(
        f"Expiration cases: {summary['passed_case_count']}/"
        f"{summary['case_count']} passed (not an accuracy claim)"
    )
    return 0 if summary["failed_case_count"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
