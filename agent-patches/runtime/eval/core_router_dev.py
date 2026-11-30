"""Fresh DEVELOPMENT route-pair evaluation using the production planner/guard.

No tools are executed. The locked Fig. 5 evaluator and cases stay unchanged.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from app.agent.unified_planner import make_unified_agent_planner
from app.llm.env import load_groq_env
from app.llm.groq_provider import GroqLLMProvider
from app.reminders.parser import is_reminder_cancel_request
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools
from eval.a2_routing import DailyQuotaExhausted, _patient
from eval.fig5_request_routing import TRUE_ROUTES, _error_reason, _summarize, _tool_misfire
from eval.final_validation_common import provenance, sha256_file, write_json

DEFAULT_CASES = Path("eval/data/core_router_dev_20261003.json")
OUTPUT = Path("eval/results/core_revision_20261003/router_dev")


def load_cases(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("status") != "DEVELOPMENT_ONLY":
        raise ValueError("Only explicitly labelled development data is accepted")
    rows = []
    for pair_index, (pair, entries) in enumerate(payload["pairs"].items(), 1):
        routes = set(pair.split("/"))
        if not 10 <= len(entries) <= 20 or len(routes) != 2 or routes - set(TRUE_ROUTES):
            raise ValueError(f"Invalid route pair or case count: {pair}")
        if set(route for route, _ in entries) != routes:
            raise ValueError(f"Both directions must be represented: {pair}")
        rows.extend({"case_id": f"cr{pair_index:02d}_{i:02d}", "pair": pair,
                     "true_route": route, "text": text}
                    for i, (route, text) in enumerate(entries, 1))
    if len({r["text"] for r in rows}) != len(rows):
        raise ValueError("Duplicate development texts")
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--tag", required=True)
    args = parser.parse_args()
    rows = load_cases(args.cases)
    run_dir = OUTPUT / f"{datetime.now():%Y%m%d_%H%M%S}_{args.tag}"
    run_dir.mkdir(parents=True, exist_ok=False)
    config = {"status": "DEVELOPMENT_ONLY", "cases": str(args.cases),
              "cases_sha256": sha256_file(args.cases), "provenance": provenance(),
              "pair_counts": dict(Counter(row["pair"] for row in rows)),
              "tools_executed": False}
    write_json(run_dir / "config.json", config)
    load_groq_env()
    provider = GroqLLMProvider()
    tools = ReminderTools(ReminderStore(run_dir / "reminders.sqlite3"))
    planner = make_unified_agent_planner(client=provider.sync_client(),
                                        reminder_update_route_guard=tools.should_guard_update_route)
    records = []
    quota_error = None
    try:
        for index, row in enumerate(rows, 1):
            started = time.perf_counter()
            record = dict(row)
            try:
                plan, retries = _patient(lambda: planner(row["text"]))
                trace = plan.get("_decision_trace") or {}
                blocked = plan["status"] == "blocked_by_safety"
                decision = plan.get("decision") or {}
                tool = trace.get("final_tool") or decision.get("tool")
                route = None if blocked else plan.get("route")
                misfire, reason = _tool_misfire(true_route=row["true_route"],
                                              final_route=route, tool=tool, text=row["text"])
                record.update(system_outcome="safety blocked" if blocked else route,
                              final_route=route, router_prediction=trace.get("router_proposed_route"),
                              safety_blocked=blocked, safety=plan.get("safety"),
                              tool_name=tool, tool_called=tool is not None, tool_misfire=misfire,
                              tool_misfire_reason=reason, route_guard_applied=bool(trace.get("route_guard_applied")),
                              validation_passed=trace.get("validation_passed"), rate_limit_retries=retries,
                              decision=decision, decision_trace=trace)
            except DailyQuotaExhausted as exc:
                quota_error = str(exc)
                break
            except Exception as exc:
                record.update(system_outcome="error", final_route=None, router_prediction=None,
                              safety_blocked=False, safety=None, tool_name=None, tool_called=False,
                              tool_misfire=False, route_guard_applied=False, validation_passed=False,
                              rate_limit_retries=0, error_type=type(exc).__name__, error=str(exc)[:1000])
            record["cancel_request"] = is_reminder_cancel_request(row["text"])
            record["elapsed_ms"] = (time.perf_counter() - started) * 1000
            record["correct"] = record["system_outcome"] == row["true_route"]
            record["error_reason"] = _error_reason(record)
            records.append(record)
            with (run_dir / "raw.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            if index % 12 == 0:
                print(f"Completed {index}/{len(rows)}", flush=True)
    finally:
        asyncio.run(provider.close())
    summary = _summarize(records) if records else {"total": 0}
    summary.update(status="DEVELOPMENT_ONLY", quota_error=quota_error,
                   complete=len(records) == len(rows))
    write_json(run_dir / "summary.json", summary)
    print(json.dumps({"run_dir": str(run_dir), "correct": summary.get("correct"),
                      "total": len(records), "tool_misfire": summary.get("tool_misfire"),
                      "complete": summary["complete"]}, ensure_ascii=False), flush=True)
    return 0 if summary["complete"] and not summary.get("planner_errors") and not summary.get("tool_misfire") else 1


if __name__ == "__main__":
    raise SystemExit(main())
