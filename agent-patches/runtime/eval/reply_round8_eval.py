"""Round-8 live probes and fresh-store web conversations; snapshots reproduce OFF.

--probes checks seeded replies with the existing live checker, independently of draft quality.
Without it, the web production path generates and checks every reply. All data are synthetic.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import sys
import time
from pathlib import Path

from app.agent import executor
from app.agent.loneliness import LonelinessJudge
from app.llm.env import load_groq_env
from app.llm.groq_provider import GroqLLMProvider
from app.rag import grounding

from .final_validation_common import provenance, sha256_file, write_json
from .reply_quality_run import _Store, run, summarize, summarize_round6

OUTPUT = Path("outputs/reply_round8_20261115")


def old_module(relative: str):
    path = Path(relative)
    name = ".".join((*path.parent.parts, "_round8_before_" + path.stem))
    spec = importlib.util.spec_from_file_location(name, OUTPUT / "before" / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def without_round8() -> None:
    manifest = json.loads((OUTPUT / "before_hashes.json").read_text())
    for name, digest in manifest.items():
        if sha256_file(OUTPUT / "before" / name) != digest:
            raise RuntimeError(f"Changed baseline: {name}")
    old_grounding = old_module("app/rag/grounding.py")
    old_executor = old_module("app/agent/executor.py")
    grounding.CHAT_ADVICE_CHECK_PROMPT = old_grounding.CHAT_ADVICE_CHECK_PROMPT
    grounding.ChatAdviceCheck.__call__ = old_grounding.ChatAdviceCheck.__call__
    grounding.ChatAdviceCheck.messages = staticmethod(old_grounding.chat_check_messages)
    grounding.ChatAdviceCheck.rewrite = None
    executor.AgentExecutor._build_messages = staticmethod(old_executor.AgentExecutor._build_messages)
    executor.CHAT_ADVICE_REWRITE_INSTRUCTION = old_executor.CHAT_ADVICE_REWRITE_INSTRUCTION
    # Since 2026-11-15 the round-7 flow is kept in the executor itself (rewrite by the Final LLM, then deletion);
    # it uses none of the round-8 repairs or the wording edit.
    executor.USE_CHAT_REPAIR_V2 = False
    grounding.USE_CHOICE_TAIL_TRIM = False


def probes(payload: dict, repeats: int) -> tuple[list[dict], dict]:
    load_groq_env()
    provider = GroqLLMProvider()
    judge = LonelinessJudge(provider.sync_client())
    check = grounding.ChatAdviceCheck(provider.sync_client())
    contexts: dict[str, tuple[str, bool | None]] = {}
    rows = []
    try:
        for repeat in range(1, repeats + 1):
            for case in payload["probes"]:
                text = case["input"]
                if text not in contexts:
                    lonely = judge(text)
                    note = grounding.LONELY_TURN_NOTE if lonely else grounding.NOT_LONELY_TURN_NOTE
                    contexts[text] = (note, lonely)
                background, lonely = contexts[text]
                start = time.perf_counter()
                row = {**case, "repeat": repeat, "lonely": lonely}
                try:
                    row["fragments"] = check(text, background, case["draft"])
                except Exception as exc:
                    row["error"] = type(exc).__name__
                row["ms"] = round((time.perf_counter() - start) * 1000)
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
    finally:
        asyncio.run(provider.close())
    summary = {
        "bad": sum(r["bad"] for r in rows),
        "bad_flagged": sum(r["bad"] and bool(r.get("fragments")) for r in rows),
        "clean": sum(not r["bad"] for r in rows),
        "clean_flagged": sum(not r["bad"] and bool(r.get("fragments")) for r in rows),
        "errors": sum("error" in r for r in rows),
        "loneliness_no_answer": sum(r["lonely"] is None for r in rows),
    }
    return rows, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--off", action="store_true")
    parser.add_argument("--probes", action="store_true")
    parser.add_argument("--repeats", type=int)
    args = parser.parse_args()
    target = OUTPUT / f"{args.tag}.json"
    if target.exists():
        raise RuntimeError(f"Refusing to overwrite: {target}")
    if args.off:
        without_round8()
    before = provenance()
    payload = json.loads(args.cases.read_text())
    if args.probes:
        rows, summary = probes(payload, args.repeats or 2)
    else:
        diagnostics = []
        original_record = _Store.record
        def capture(store, photo_id, text, request_id, result, **kwargs):
            row = original_record(store, photo_id, text, request_id, result, **kwargs)
            diagnostics.append({"input": text, "generation_ms": getattr(result, "generation_ms", None),
                                "chat_check_ms": getattr(result, "chat_check_ms", None),
                                "retrieval_ms": getattr(result, "retrieval_ms", None)})
            return row
        _Store.record = capture
        try:
            rows = asyncio.run(run(args.cases, args.repeats or 3))
        finally:
            _Store.record = original_record
        if len(rows) == len(diagnostics) and all(r.get("input") == d["input"] for r, d in zip(rows, diagnostics)):
            for row, diagnostic in zip(rows, diagnostics):
                row.update(diagnostic)
        summary = {**summarize(rows), "quality": summarize_round6(rows)}
    after = provenance()
    status = "INCOMPLETE" if summary.get("errors") or summary.get("loneliness_no_answer") else "COMPLETED"
    same = before["source_tree_sha256"] == after["source_tree_sha256"]
    if not same:
        status = "SOURCE_CHANGED_DURING_RUN"
    write_json(target, {"cases": str(args.cases), "cases_sha256": sha256_file(args.cases),
                        "off": args.off, "probes": args.probes, "status": status,
                        "summary": summary, "rows": rows, "before": before, "after": after,
                        "source_unchanged_during_run": same})
    print(json.dumps({"target": str(target), "status": status, "summary": summary}, ensure_ascii=False), flush=True)
    return 0 if status == "COMPLETED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
