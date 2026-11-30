"""Context-boundary confirmation, with the exact pre-change functions restored for OFF.

Use --cases <path> --tag <name> [--without-round7] [--web]. Detection repeats default to 2;
web repeats default to 3. The OFF snapshot is retained in outputs/reply_round7_20261114/before.
Every run verifies its hashes and records production provenance. No server is started.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import sys
from pathlib import Path

from app.agent import executor, loneliness
from app.llm.env import load_groq_env
from app.llm.groq_provider import GroqLLMProvider
from app.personalization.context import mentions_loneliness
from app.rag import grounding

from .final_validation_common import provenance, sha256_file, write_json
from .reply_quality_run import run, summarize, summarize_round3, summarize_round4, summarize_round6

OUTPUT = Path("eval/results/reply_quality_20261113")
SNAPSHOT = Path("outputs/reply_round7_20261114")


def old_module(relative: str):
    path = Path(relative)
    name = ".".join((*path.parent.parts, "_round7_before_" + path.stem))
    spec = importlib.util.spec_from_file_location(name, SNAPSHOT / "before" / relative)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def without_round7() -> None:
    manifest = json.loads((SNAPSHOT / "before_hashes.json").read_text())
    for relative, digest in manifest.items():
        if sha256_file(SNAPSHOT / "before" / relative) != digest:
            raise RuntimeError(f"Baseline snapshot changed: {relative}")
    old_grounding = old_module("app/rag/grounding.py")
    old_executor = old_module("app/agent/executor.py")
    old_loneliness = old_module("app/agent/loneliness.py")
    for name in ("photo_memory_questions", "memory_test_questions", "lonely_fix_suggestions"):
        setattr(grounding, name, getattr(old_grounding, name))
    executor.tidy_chat_questions = old_grounding.tidy_chat_questions
    grounding.tidy_chat_questions = old_grounding.tidy_chat_questions
    loneliness.USE_CONTEXTUAL_LONELINESS = False
    loneliness.LONELINESS_PROMPT = old_loneliness.LONELINESS_PROMPT
    for name in ("begin_turn", "_is_lonely", "execute"):
        setattr(executor.AgentExecutor, name, getattr(old_executor.AgentExecutor, name))
    executor.AgentExecutor._build_messages = staticmethod(old_executor.AgentExecutor._build_messages)


def questions(payload: dict) -> list[dict]:
    rows = []
    for case in payload.get("question_cases", ()):
        actual = grounding.tidy_chat_questions(case["input"])
        expected = case.get("expected", case["input"] if case.get("unchanged") else None)
        ok = actual == expected if expected is not None else case["must_not_contain"] not in actual
        rows.append({**case, "actual": actual, "pass": ok})
    return rows


def detection(payload: dict, repeats: int, off: bool) -> tuple[list[dict], dict]:
    load_groq_env()
    provider = GroqLLMProvider()
    judge = loneliness.LonelinessJudge(provider.sync_client())
    rows = []
    try:
        for repeat in range(1, repeats + 1):
            for label in ("lonely", "not_lonely"):
                for text in payload[label]:
                    words = mentions_loneliness(text)
                    answer = judge(text) if loneliness.worth_judging(text) and not (off and words) else None
                    accepted = bool(words or answer) if off else answer if isinstance(answer, bool) else words
                    row = {"repeat": repeat, "label": label, "text": text, "word_list": words,
                           "judge": answer, "accepted": accepted}
                    rows.append(row)
                    print(json.dumps(row, ensure_ascii=False), flush=True)
    finally:
        provider.sync_client().close()
    counts = {label: {"n": sum(r["label"] == label for r in rows),
                      "accepted": sum(r["label"] == label and r["accepted"] for r in rows)}
              for label in ("lonely", "not_lonely")}
    counts["judge_no_answer"] = sum(r["judge"] is None and not (off and r["word_list"]) for r in rows)
    return rows, counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", required=True, type=Path)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--without-round7", action="store_true")
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--repeats", type=int)
    args = parser.parse_args()
    if args.without_round7:
        without_round7()
    else:
        loneliness.USE_CONTEXTUAL_LONELINESS = True
    payload = json.loads(args.cases.read_text())
    before = provenance()
    question_rows = questions(payload)
    if args.web:
        rows = asyncio.run(run(args.cases, args.repeats or 3))
        summary = {**summarize(rows), "round3": summarize_round3(rows),
                   "round4": summarize_round4(rows), "round6": summarize_round6(rows)}
    else:
        rows, summary = detection(payload, args.repeats or 2, args.without_round7)
    after = provenance()
    result = {"cases": str(args.cases), "cases_sha256": sha256_file(args.cases),
              "off": args.without_round7, "web": args.web, "questions": question_rows,
              "summary": summary, "rows": rows, "before": before, "after": after,
              "source_unchanged_during_run": before["source_tree_sha256"] == after["source_tree_sha256"]}
    result["status"] = "INCOMPLETE_JUDGE" if summary.get("judge_no_answer") else "COMPLETED"
    if summary.get("errors"):
        result["status"] = "INCOMPLETE_WEB_RUN"
    if not result["source_unchanged_during_run"]:
        result["status"] = "SOURCE_CHANGED_DURING_RUN"
    path = OUTPUT / f"round7_{args.tag}.json"
    write_json(path, result)
    print(json.dumps({"path": str(path), "summary": summary,
                      "questions_passed": sum(r["pass"] for r in question_rows),
                      "questions_total": len(question_rows)}, ensure_ascii=False), flush=True)
    return 0 if result["status"] == "COMPLETED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
