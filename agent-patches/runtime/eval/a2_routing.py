"""A2: intent classification on the 96 labelled utterances, two paths, N runs.

(a) the standalone Router (`route_user_input`), and
(b) the production voice-mode planner (`build_unified_agent_plan`, which runs
    the rule Safety Gate first and applies the Reminder Route Guard inside).

Production code and parameters are used unchanged. The only thing added here is
patience with Groq's per-minute token limit: a request that still fails with
HTTP 429 after production's own retries is re-sent after a pause, and every
such retry is recorded. Any other error is recorded as an error, not retried.

Run from the project root:
    .venv-companion/bin/python -m eval.a2_routing --runs 3
"""

from __future__ import annotations

import argparse
import csv
import json
import platform
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app.agent.router import ALLOWED_ROUTES, route_user_input
from app.agent.unified_planner import build_unified_agent_plan
from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools

CASES = Path("evaluation/data/router_cases.csv")
ROUTES = sorted(ALLOWED_ROUTES)
EXTRA_COLUMNS = ("blocked_by_safety", "error")
GUARD_MARK = "（依語意改用"
RATE_LIMIT_PAUSE_S = 20.0
MAX_RATE_LIMIT_RETRIES = 15


def _is_rate_limit(exc: BaseException) -> bool:
    """Retryable: HTTP 429 per-minute limits, and dropped connections.

    A network drop on 2026-09-29 turned 53 C1 rows into "Connection error";
    those say nothing about the model, so they are re-sent like a 429.
    Retries are counted in `rate_limit_retries`.
    """
    seen: BaseException | None = exc
    while seen is not None:
        if getattr(seen, "status_code", None) == 429 or "429" in str(seen):
            return True
        if "Connection error" in str(seen) or type(seen).__name__ in {
            "APIConnectionError", "APITimeoutError",
        }:
            return True
        seen = seen.__cause__
    return False


class DailyQuotaExhausted(RuntimeError):
    """Groq's tokens-per-day cap: waiting minutes cannot help, so stop cleanly."""


def _is_daily_quota(exc: BaseException) -> bool:
    seen: BaseException | None = exc
    while seen is not None:
        if "tokens per day" in str(seen) or "(TPD)" in str(seen):
            return True
        seen = seen.__cause__
    return False


def _patient(call: Callable[[], Any]) -> tuple[Any, int]:
    retries = 0
    while True:
        try:
            return call(), retries
        except Exception as exc:
            if _is_daily_quota(exc):
                raise DailyQuotaExhausted(str(exc)[:300]) from exc
            if not _is_rate_limit(exc) or retries >= MAX_RATE_LIMIT_RETRIES:
                raise
            retries += 1
            time.sleep(RATE_LIMIT_PAUSE_S)


def _router_path(client: Any, text: str) -> dict[str, Any]:
    result = route_user_input(text, client=client)
    return {"predicted": result["route"], "reason": result.get("reason")}


# Wired like app/conversation/agent_voice_cli.py. Planning never executes a
# tool here, so the session holds no reminder and this guard cannot fire
# (checked for all 96 cases by eval/a2_route_guard_check.py).
_GUARD_TOOLS = ReminderTools(ReminderStore(Path("eval/results/a2_guard_reminders.db")))


def _unified_path(client: Any, text: str) -> dict[str, Any]:
    plan = build_unified_agent_plan(
        text,
        client=client,
        reminder_update_route_guard=_GUARD_TOOLS.should_guard_update_route,
    )
    decision = plan.get("decision") or {}
    predicted = plan["route"] if plan["status"] == "ready" else "blocked_by_safety"
    return {
        "predicted": predicted,
        "status": plan["status"],
        "planning_mode": plan.get("planning_mode"),
        "safety": plan.get("safety"),
        "tool": decision.get("tool"),
        "tool_guard_applied": GUARD_MARK in str(decision.get("reason", "")),
        "route_guard_applied": "校正為 action" in str(plan.get("router_reason", "")),
        "router_reason": plan.get("router_reason"),
    }


def _summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    columns = [*ROUTES, *EXTRA_COLUMNS]
    confusion = {
        expected: {column: 0 for column in columns} for expected in ROUTES
    }
    for record in records:
        confusion[record["expected"]][record["predicted"]] += 1
    correct = sum(record["predicted"] == record["expected"] for record in records)
    wrong_action = [
        {"case_id": r["case_id"], "text": r["text"], "expected": r["expected"]}
        for r in records
        if r["predicted"] == "action" and r["expected"] != "action"
    ]
    return {
        "n": len(records),
        "correct": correct,
        "accuracy": correct / len(records),
        "confusion_rows_true_columns_predicted": confusion,
        "misclassified_as_action": wrong_action,
        "errors": [r for r in records if r["predicted"] == "error"],
        "blocked_by_safety": [
            {"case_id": r["case_id"], "text": r["text"], "expected": r["expected"],
             "source": (r.get("safety") or {}).get("source")}
            for r in records
            if r["predicted"] == "blocked_by_safety"
        ],
        "incorrect": [
            {"case_id": r["case_id"], "text": r["text"], "expected": r["expected"],
             "predicted": r["predicted"]}
            for r in records
            if r["predicted"] != r["expected"]
        ],
        "rate_limit_retries": sum(r["rate_limit_retries"] for r in records),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cases",
        type=Path,
        default=CASES,
        help="CSV dataset to evaluate (default: held-out formal Router cases)",
    )
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument(
        "--run-ids", type=int, nargs="+", default=None,
        help="run numbers to execute (default: 1..--runs)",
    )
    parser.add_argument(
        "--paths", nargs="+", choices=("a_router", "b_unified_guard"),
        default=["a_router", "b_unified_guard"],
    )
    parser.add_argument("--output-root", type=Path, default=Path("eval/results"))
    args = parser.parse_args()
    run_ids = args.run_ids or list(range(1, args.runs + 1))

    load_groq_env()
    from groq import Groq

    client = Groq()
    cases = list(csv.DictReader(args.cases.open(encoding="utf-8")))
    run_dir = args.output_root / f"a2_routing_{datetime.now():%Y%m%d_%H%M%S}"
    run_dir.mkdir(parents=True)
    config = {
        "cases_path": str(args.cases.resolve()),
        "case_count": len(cases),
        "class_counts": Counter(row["expected_route"] for row in cases),
        "model": DEFAULT_MODEL,
        "temperature": 0,
        "reasoning": {"reasoning_effort": "low", "reasoning_format": "hidden"},
        "router_max_completion_tokens": 256,
        "unified_max_completion_tokens": 512,
        "run_ids": run_ids,
        "paths": args.paths,
        "rate_limit_pause_s": RATE_LIMIT_PAUSE_S,
        "python": platform.python_version(),
        "started_at": datetime.now().astimezone().isoformat(),
    }
    (run_dir / "config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    all_paths = {"a_router": _router_path, "b_unified_guard": _unified_path}
    paths = {name: all_paths[name] for name in args.paths}
    summary: dict[str, Any] = {"config": config, "runs": {}}
    try:
        _run_all(run_ids, paths, cases, client, run_dir, summary)
    except DailyQuotaExhausted as exc:
        # The run in progress is incomplete and is not summarized.
        summary["stopped"] = f"Groq daily token limit reached: {exc}"
        print(summary["stopped"], flush=True)
    summary["config"]["completed_at"] = datetime.now().astimezone().isoformat()
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"Results: {run_dir.resolve()}")
    return 0


def _run_all(run_ids, paths, cases, client, run_dir, summary) -> None:
    for run in run_ids:
        for name, path in paths.items():
            records = []
            raw = run_dir / f"{name}_run{run}.jsonl"
            for row in cases:
                record: dict[str, Any] = {
                    "run": run,
                    "path": name,
                    "case_id": row["case_id"],
                    "text": row["text"],
                    "expected": row["expected_route"],
                }
                started = time.perf_counter()
                try:
                    outcome, retries = _patient(
                        lambda: path(client, row["text"])
                    )
                    record.update(outcome)
                    record["rate_limit_retries"] = retries
                except DailyQuotaExhausted:
                    raise
                except Exception as exc:
                    record.update(
                        predicted="error",
                        error_type=type(exc).__name__,
                        error=str(exc)[:500],
                        rate_limit_retries=0,
                    )
                record["wall_ms"] = (time.perf_counter() - started) * 1000
                records.append(record)
                with raw.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            summary["runs"].setdefault(name, []).append(
                {"run": run, **_summarize(records)}
            )
            print(
                f"run {run} {name}: {summary['runs'][name][-1]['correct']}/"
                f"{len(records)}",
                flush=True,
            )
            (run_dir / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )


if __name__ == "__main__":
    raise SystemExit(main())
