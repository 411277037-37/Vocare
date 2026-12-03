"""Opt-in, bounded real-Groq dev smoke; isolated databases and no audio.

No production model/prompt changes. Both SDK and production wrapper retries
are disabled for this small diagnostic, so a service error stops the run.
Usage is reported from actual responses, never estimated as a measured value.
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.agent.unified_planner import DEFAULT_UNIFIED_PLANNER_MODEL, build_unified_agent_plan
from app.health.storage import HealthObservationStore
from app.llm.env import load_groq_env
from app.memory.extractor import DEFAULT_MEMORY_MODEL, extract_candidate_memories
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools
from eval.final_validation_common import source_tree_hashes, app_digest, sha256_file
from evaluation.common import append_jsonl, create_run_dir, write_json

CASES = Path("eval/data/runtime_groq_smoke_dev.json")
MAX_API_CALLS = 8


class SmokeAPIBudgetExhausted(RuntimeError):
    """No request was sent; remaining cases are unattempted, not model errors."""


class RecordedCompletions:
    def __init__(self, client, output: Path):
        self.client = client
        self.output = output
        self.calls: list[dict] = []

    def create(self, **kwargs):
        if len(self.calls) >= MAX_API_CALLS:
            raise SmokeAPIBudgetExhausted("Smoke API call cap reached")
        row = {"call": len(self.calls) + 1, "model": kwargs["model"], "status": "started"}
        self.calls.append(row)
        started = time.perf_counter()
        try:
            response = self.client.chat.completions.create(**kwargs)
            row["status"] = "ok"
            usage = getattr(response, "usage", None)
            row["usage"] = {key: getattr(usage, key, None)
                            for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
            return response
        except Exception as exc:
            row.update(status="error", error_type=type(exc).__name__,
                       http_status=getattr(exc, "status_code", None))
            raise
        finally:
            row["processing_ms"] = (time.perf_counter() - started) * 1000
            append_jsonl(self.output, row)


def run(client, *, cases_path: Path = CASES, output_root: Path = Path("eval/results")):
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    run_dir = create_run_dir("runtime_groq_smoke_dev", root=output_root)
    now = datetime.now(ZoneInfo("Asia/Taipei"))
    before = app_digest(source_tree_hashes())
    recorder = RecordedCompletions(client, run_dir / "api_calls.jsonl")
    proxy = SimpleNamespace(chat=SimpleNamespace(completions=recorder))
    reminder_tools = ReminderTools(ReminderStore(run_dir / "reminders.sqlite3"), now_provider=lambda: now)
    write_json(run_dir / "config.json", {
        "scope": "developer smoke, not accuracy or voice latency", "cases": str(cases_path),
        "cases_sha256": sha256_file(cases_path), "app_sha256_before": before,
        "planner_model": DEFAULT_UNIFIED_PLANNER_MODEL, "memory_model": DEFAULT_MEMORY_MODEL,
        "max_api_calls": MAX_API_CALLS, "max_attempts": 1, "sdk_retries": 0,
        "recorded_at": now.isoformat(), "tool_execution": False, "uses_audio": False,
    })
    results = []
    service_error = False
    budget_exhausted = False
    for kind in ("planner", "memory"):
        for case in cases[kind]:
            started = time.perf_counter()
            row = {"kind": kind, "case_id": case["id"], "text": case["text"], "expected": case}
            try:
                if kind == "planner":
                    plan = build_unified_agent_plan(
                        case["text"], client=proxy, max_attempts=1,
                        reminder_update_route_guard=reminder_tools.should_guard_update_route,
                    )
                    outcome = "safety blocked" if plan["status"] == "blocked_by_safety" else plan["route"]
                    tool = (plan.get("decision") or {}).get("tool")
                    row.update(plan=plan, outcome=outcome, tool_selected=tool,
                               passed=outcome == case["outcome"] and tool == case["tool"])
                else:
                    store = MemoryStore(run_dir / f"{case['id']}.sqlite3")
                    store.initialize(now=now)
                    candidates = []

                    def extractor(text, **options):
                        batch = extract_candidate_memories(text, client=proxy, max_attempts=1, **options)
                        candidates.extend(batch)
                        return batch

                    summary = extract_pending_memories([case["text"]], store=store, extractor=extractor, now=now)
                    observations = HealthObservationStore(store.db_path).list_recent(now=now)
                    row.update(candidates=candidates, stored_count=summary.stored_count,
                               observations=[asdict(o) for o in observations],
                               passed=any(o.category == case["category"] and o.state == case["state"] for o in observations))
                row["status"] = "ok"
            except SmokeAPIBudgetExhausted:
                budget_exhausted = True
                break
            except Exception as exc:
                if any(isinstance(cause, SmokeAPIBudgetExhausted)
                       for cause in _exception_chain(exc)):
                    budget_exhausted = True
                    break
                row.update(status="error", passed=False, error_type=type(exc).__name__)
                service_error = bool(recorder.calls and recorder.calls[-1]["status"] == "error")
            row["processing_ms"] = (time.perf_counter() - started) * 1000
            results.append(row)
            append_jsonl(run_dir / "raw.jsonl", row)
            print(f"{kind}/{case['id']}: {'PASS' if row['passed'] else 'FAIL'}", flush=True)
            if service_error:
                break
        if service_error or budget_exhausted:
            break
    planned_cases = sum(len(cases[kind]) for kind in ("planner", "memory"))
    summary = {
        "scope": "developer smoke; case pass counts, not accuracy; no actual tool execution",
        "attempted_cases": len(results), "passed_cases": sum(r["passed"] for r in results),
        "failures": [r["case_id"] for r in results if not r["passed"]],
        "stopped_on_service_error": service_error, "api_calls": len(recorder.calls),
        "stopped_on_api_budget": budget_exhausted,
        "unattempted_cases": planned_cases - len(results),
        "complete": len(results) == planned_cases and not service_error and not budget_exhausted,
        "reported_total_tokens": sum((r.get("usage") or {}).get("total_tokens") or 0 for r in recorder.calls),
        "token_usage_complete": all((r.get("usage") or {}).get("total_tokens") is not None for r in recorder.calls),
        "app_sha256_before": before, "app_sha256_after": app_digest(source_tree_hashes()),
    }
    write_json(run_dir / "summary.json", summary)
    print(f"Results: {run_dir}", flush=True)
    return run_dir, summary


def _exception_chain(error):
    """The planner/extractor wrap SDK failures with domain-specific errors."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-groq", action="store_true", help="Explicit opt-in to real API calls")
    parser.add_argument("--cases", type=Path, default=CASES, help="Developer case file; never a held-out set")
    args = parser.parse_args()
    if not args.run_groq:
        parser.error("Real API calls require --run-groq")
    if not load_groq_env():
        parser.error("GROQ_API_KEY is not configured")
    from groq import Groq
    with Groq(timeout=30.0, max_retries=0) as client:
        _, summary = run(client, cases_path=args.cases)
    return 0 if summary["complete"] and not summary["failures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
