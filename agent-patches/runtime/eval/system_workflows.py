"""Opt-in real planning/execution of reminder workflows in isolated SQLite.

No microphone, playback, OS notifications or production state. At most six
planner calls and one final-response call, with SDK retries disabled. Expected
tool failures are successful checks only if the database remained unchanged.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.agent.service import build_agent_executor
from app.agent.unified_planner import build_unified_agent_plan
from app.llm.env import load_groq_env
from app.llm.groq_provider import GroqLLMProvider
from app.memory.storage import MemoryStore
from app.personalization.storage import PersonalizationStore
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools
from eval.final_validation_common import provenance
from eval.runtime_groq_smoke import RecordedCompletions, SmokeAPIBudgetExhausted
from evaluation.common import append_jsonl, create_run_dir, write_json


CASES = (
    ("create", "明天晚上八點提醒我澆花。", "set_reminder", "completed"),
    ("update", "把澆花提醒改成明天09:00。", "update_reminder", "completed"),
    ("list", "查一下我設定的提醒。", "list_reminders", "completed"),
    # The cancel tool names the reminder and asks first: nothing changes in this turn.
    ("cancel", "取消明天的澆花提醒。", "cancel_reminder", "tool_failed"),
    ("cancel_task", "後天上午十點提醒我取消訂房。", "set_reminder", "completed"),
    ("invalid_time", "明天25:00提醒我整理桌面。", "set_reminder", "tool_failed"),
)


class ObservedResponseLLM(GroqLLMProvider):
    """Observe the real production final response without changing its prompt."""

    def __init__(self, *, output: Path, **kwargs):
        super().__init__(**kwargs)
        self.output = output
        self.calls = []

    async def generate(self, messages):
        if self.calls:
            raise SmokeAPIBudgetExhausted("Workflow final-response cap reached")
        row = {"stage": "final_response", "status": "started"}
        self.calls.append(row)
        try:
            result = await super().generate(messages)
            row.update(status="ok", prompt_tokens=result.prompt_tokens,
                       completion_tokens=result.completion_tokens)
            return result
        except Exception as exc:
            row.update(status="error", error_type=type(exc).__name__)
            raise
        finally:
            append_jsonl(self.output, row)


def workflow_checks(case_id, plan, result, before, after, now):
    _, _, tool, status = next(case for case in CASES if case[0] == case_id)
    checks = {
        "route": plan.get("route") == "action",
        "tool": (plan.get("decision") or {}).get("tool") == tool,
        "status": result.status == status,
    }
    if case_id == "create":
        checks["row"] = (len(after) == 1 and after[0].title == "澆花"
                         and datetime.fromisoformat(after[0].remind_at).date() == (now + timedelta(days=1)).date()
                         and datetime.fromisoformat(after[0].remind_at).hour == 20)
    elif case_id == "update":
        checks["same_id"] = len(before) == len(after) == 1 and before[0].id == after[0].id
        checks["exact_time"] = bool(after) and datetime.fromisoformat(after[0].remind_at).time().isoformat() == "09:00:00"
        checks["same_date"] = bool(before and after) and datetime.fromisoformat(before[0].remind_at).date() == datetime.fromisoformat(after[0].remind_at).date()
    elif case_id == "cancel_task":
        checks["new_task"] = len(after) == len(before) + 1 and any(item.title == "取消訂房" for item in after)
        checks["old_rows_unchanged"] = all(item in after for item in before)
    else:
        checks["unchanged"] = before == after
    if case_id == "list":
        checks["count"] = result.tool_result is not None and result.tool_result.data.get("count") == len(after)
    if case_id == "invalid_time":
        checks["error_code"] = result.tool_result is not None and result.tool_result.error == "invalid_datetime"
    return checks


async def run(client, llm, run_dir):
    now = datetime.now(ZoneInfo("Asia/Taipei"))
    recorder = RecordedCompletions(client, run_dir / "planner_api_calls.jsonl")
    proxy = SimpleNamespace(chat=SimpleNamespace(completions=recorder))
    reminders = ReminderStore(run_dir / "reminders.sqlite3")
    tools = ReminderTools(reminders, now_provider=lambda: now)
    memory = MemoryStore(run_dir / "memories.sqlite3")
    executor = build_agent_executor(
        llm=llm, memory_store=memory, reminder_tools=tools,
        personalization_store=PersonalizationStore(run_dir / "personalization.sqlite3"),
    )
    before_provenance = provenance()
    write_json(run_dir / "config.json", {
        "scope": "developer integration; actual isolated reminder mutations; no audio or OS notifications",
        "now": now.isoformat(), "cases": CASES, "max_planner_calls": len(CASES),
        "max_final_response_calls": 1, "sdk_retries": 0,
        "provenance": before_provenance,
    })
    rows = []
    for case_id, text, _, _ in CASES:
        before = reminders.list()
        row = {"case_id": case_id, "text": text, "before": [asdict(item) for item in before]}
        try:
            plan = await asyncio.to_thread(
                build_unified_agent_plan, text, client=proxy, max_attempts=1,
                reminder_update_route_guard=tools.should_guard_update_route,
            )
            result = await executor.execute(text, plan)
            after = reminders.list()
            checks = workflow_checks(case_id, plan, result, before, after, now)
            row.update(plan=plan, result={"status": result.status, "text": result.text,
                       "tool_result": result.tool_result.to_dict() if result.tool_result else None},
                       after=[asdict(item) for item in after], checks=checks,
                       passed=all(checks.values()), status="ok")
        except Exception as exc:
            row.update(status="error", passed=False, error_type=type(exc).__name__)
        rows.append(row)
        append_jsonl(run_dir / "raw.jsonl", row)
        print(f"{case_id}: {'PASS' if row['passed'] else 'FAIL'}", flush=True)
        if row["status"] == "error":
            break
    after_provenance = provenance()
    summary = {
        "attempted_cases": len(rows), "passed_cases": sum(row["passed"] for row in rows),
        "complete": len(rows) == len(CASES), "failures": [row["case_id"] for row in rows if not row["passed"]],
        "planner_api_calls": len(recorder.calls), "final_response_calls": len(llm.calls),
        "reported_planner_tokens": sum((row.get("usage") or {}).get("total_tokens") or 0 for row in recorder.calls),
        "app_sha256_before": before_provenance["app_tree_sha256"],
        "app_sha256_after": after_provenance["app_tree_sha256"],
        "actual_tool_execution": True, "production_state_used": False,
        "uses_audio": False, "uses_os_notifications": False,
    }
    write_json(run_dir / "summary.json", summary)
    print(f"Results: {run_dir}", flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-groq", action="store_true")
    parser.add_argument("--output-root", type=Path, default=Path("eval/results"))
    args = parser.parse_args()
    if not args.run_groq:
        parser.error("Real API calls require --run-groq")
    if not load_groq_env():
        parser.error("GROQ_API_KEY is not configured")
    from groq import AsyncGroq, Groq

    run_dir = create_run_dir("system_workflows", args.output_root)

    async def execute():
        with Groq(timeout=30.0, max_retries=0) as client:
            async with AsyncGroq(timeout=30.0, max_retries=0) as async_client:
                llm = ObservedResponseLLM(output=run_dir / "final_api_calls.jsonl",
                                          client=client, async_client=async_client)
                return await run(client, llm, run_dir)

    summary = asyncio.run(execute())
    return 0 if summary["complete"] and not summary["failures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
