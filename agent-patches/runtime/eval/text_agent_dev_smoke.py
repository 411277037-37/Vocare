"""Fresh synthetic full text-Agent smoke; never uses voice/user databases.

This diagnostic invokes real Groq models and cached local retrieval models.
It is not a locked evaluation or a measure of semantic/clinical accuracy.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from app.agent.cli import build_parser, build_text_stack
from app.reminders.storage import ReminderStore
from eval.final_validation_common import provenance, write_json


class RecordingLLM:
    def __init__(self, provider):
        self.provider = provider
        self.calls = []

    async def generate(self, messages):
        record = {"messages": messages}
        self.calls.append(record)
        try:
            reply = await self.provider.generate(messages)
            record["reply"] = asdict(reply)
            return reply
        except Exception as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            raise


async def run(root: Path) -> dict:
    before = provenance()
    args = build_parser().parse_args(["--data-dir", str(root / "isolated_data"), "--memory-idle-seconds", "600"])
    write_json(root / "config.json", {
        "kind": "development_only", "before": before,
        "model": args.model, "max_tokens": args.max_tokens, "rag_index": str(args.rag_index),
        "rag_device": args.rag_device, "rag_reranker": args.rag_reranker,
        "data_dir": str(args.data_dir), "microphone": False,
        "os_notifications": False, "locked_cases_used": False,
    })
    stack = None
    results = []
    extraction_records = []
    final_calls = []
    cleanup_errors = []
    started = time.perf_counter()
    try:
        stack = await build_text_stack(args)
        session = stack.session
        recorded_llm = RecordingLLM(session.executor.llm)
        session.executor.llm = recorded_llm
        final_calls = recorded_llm.calls
        extractor = session.memory.extractor

        def record_extraction(*args, **kwargs):
            record = {"input": args[0] if args else kwargs.get("text"), "candidates": []}
            extraction_records.append(record)
            try:
                record["candidates"] = extractor(*args, **kwargs)
                return record["candidates"]
            except Exception as exc:
                record["error"] = f"{type(exc).__name__}: {exc}"
                raise

        session.memory.extractor = record_extraction
        cases = (
            ("rule_safety", "我現在胸痛", "blocked_by_safety", None),
            ("tell_story", "我二十歲那年在屏東學木工，第一次做出一張小凳子，師傅說做得很穩，我一直記得那天。", "completed", "chat"),
            ("recall_after_extraction", "還記得我以前在屏東學木工、做小凳子的那段回憶嗎？", "completed", "chat"),
            ("create_reminder", "明天下午三點提醒我整理工具箱", "completed", "action"),
            ("update_reminder", "等等，改成下午四點", "completed", "action"),
            ("list_reminders", "查一下目前有哪些提醒", "completed", "action"),
            ("health_state", "幫我整理最近的睡眠紀錄", "completed", "health_state"),
            ("health_education", "一般失眠衛教有哪些改善睡眠的習慣？", "completed", "health_education"),
        )
        for case_id, text, expected_status, expected_route in cases:
            record = {"case_id": case_id, "input": text, "expected_status": expected_status, "expected_route": expected_route}
            start = time.perf_counter()
            call_count = len(final_calls)
            try:
                delivered = []
                result = await session.respond(text, deliver=lambda value: delivered.append(value.text))
                record.update({"result": asdict(result), "displayed": delivered})
                passed = result.status == expected_status and result.route == expected_route
                if case_id == "tell_story":
                    summary = await session.memory.extract_now()
                    rows = session.memory.store.all_memories()
                    record.update({"extraction_summary": asdict(summary) if summary else None, "rows": rows})
                    passed = passed and any(row["type"] == "life_story" and "屏東" in row["content"] and "木工" in row["content"] for row in rows)
                    # Remove conversational history so this really tests long-term
                    # retrieval, not just the preceding chat messages.
                    session.history.turns.clear()
                elif case_id == "recall_after_extraction":
                    new_calls = final_calls[call_count:]
                    passed = passed and bool(new_calls) and "師傅" in new_calls[-1]["messages"][0]["content"]
                elif case_id in {"create_reminder", "update_reminder", "list_reminders"}:
                    expected_tool = {"create_reminder": "set_reminder", "update_reminder": "update_reminder", "list_reminders": "list_reminders"}[case_id]
                    passed = passed and result.tool_result is not None and result.tool_result.success and result.tool_result.tool == expected_tool
                    reminders = ReminderStore(stack.reminder_db).list()
                    record["reminders"] = [asdict(item) for item in reminders]
                    if case_id == "update_reminder":
                        passed = passed and len(reminders) == 1 and datetime.fromisoformat(reminders[0].remind_at).astimezone().hour == 16
                elif case_id == "health_state":
                    passed = passed and bool(result.health_state_context)
                elif case_id == "health_education":
                    passed = passed and bool(result.sources)
                record["passed"] = bool(passed)
            except Exception as exc:
                record.update({"passed": False, "error": f"{type(exc).__name__}: {exc}"})
            record["elapsed_ms"] = (time.perf_counter() - start) * 1000
            results.append(record)
            write_json(root / "raw.json", {"cases": results, "final_llm_calls": final_calls, "extractions": extraction_records})
            print(f"{case_id}: {'PASS' if record['passed'] else 'FAIL'}", flush=True)
    except Exception as exc:
        results.append({"case_id": "startup", "passed": False, "error": f"{type(exc).__name__}: {exc}"})
    finally:
        if stack:
            try:
                await stack.session.memory.shutdown()
                if stack.session.memory.pending_count:
                    cleanup_errors.append(f"{stack.session.memory.pending_count} unsaved turn(s)")
            except Exception as exc:
                cleanup_errors.append(f"memory shutdown: {type(exc).__name__}: {exc}")
            try:
                await stack.groq.close()
            except Exception as exc:
                cleanup_errors.append(f"client cleanup: {type(exc).__name__}: {exc}")
    after = provenance()
    unchanged = all(before[key] == after[key] for key in ("app_tree_sha256", "source_tree_sha256"))
    write_json(root / "raw.json", {"cases": results, "final_llm_calls": final_calls, "extractions": extraction_records, "cleanup_errors": cleanup_errors})
    summary = {
        "kind": "development_only", "total": len(results), "passed": sum(record["passed"] for record in results),
        "errors": sum("error" in record for record in results), "cleanup_errors": cleanup_errors,
        "source_unchanged": unchanged, "before": before, "after": after,
        "elapsed_s": time.perf_counter() - started, "results_dir": str(root),
        "limits": "Single synthetic development run, not semantic accuracy, live audio, or locked evaluation. SDK retry responses are not captured.",
    }
    write_json(root / "summary.json", summary)
    return summary


def main() -> int:
    root = Path("eval/results/text_agent_wiring_20261004") / f"cloud_{datetime.now():%Y%m%d_%H%M%S_%f}"
    summary = asyncio.run(run(root))
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["passed"] == 8 and not summary["errors"] and not summary["cleanup_errors"] and summary["source_unchanged"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
