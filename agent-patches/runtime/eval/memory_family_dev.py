"""Synthetic entity-identity regression probes using isolated Groq/SQLite state."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from groq import Groq

from app.llm.env import load_groq_env
from app.memory.extractor import extract_candidate_memories
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore
from eval.memory_routine_dev import seed_candidate
from evaluation.common import append_jsonl, create_run_dir, write_json


CASES = (
    ("same_person_detail", ("使用者的女兒叫雅萍",), "我女兒雅萍住在台南。", "update", 1),
    ("different_person", ("使用者的女兒叫雅萍",), "我的另一個女兒欣怡是護士。", "new", None),
    ("same_person_conflict", ("使用者的女兒雅萍住在台南",), "我女兒雅萍搬到花蓮住了，已經不住台南。", "conflict", 1),
    ("correct_person_target", ("使用者的女兒叫雅萍", "使用者的兒子叫志強"), "我兒子志強在花蓮工作。", "update", 2),
)
NOW = datetime(2026, 10, 13, 10, tzinfo=timezone(timedelta(hours=8)))


def check_rows(expected, target, before, after, operation):
    previous = {row["id"]: row for row in before}
    current = {row["id"]: row for row in after}
    checks = {"relation_used": getattr(operation, f"{expected}_count") == 1}
    checks["unrelated_people_unchanged"] = all(
        current.get(row_id) == row for row_id, row in previous.items() if row_id != target
    )
    if expected == "update":
        checks["same_id_no_duplicate"] = len(current) == len(previous) and current[target]["frequency"] == 2
    elif expected == "conflict":
        checks["old_version_preserved"] = current[target]["status"] == "superseded"
        checks["replacement_points_to_correct_person"] = any(
            row["status"] == "active" and row["supersedes"] == target for row in after
        )
    else:
        checks["new_person_kept_separate"] = len(current) == len(previous) + 1
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    root = create_run_dir("memory_family_dev", args.output_root)
    load_groq_env()
    results = []
    with Groq(timeout=45.0, max_retries=0) as client:
        for repeat in range(1, args.repeats + 1):
            for case_id, seeds, text, expected, target in CASES:
                store = MemoryStore(root / "databases" / f"{case_id}_{repeat}.sqlite3")
                store.initialize(now=NOW)
                for content in seeds:
                    candidate = seed_candidate(content)
                    candidate.update(type="relationship", sensitive="family")
                    store.save_memory(candidate, 6, content, now=NOW)
                before = store.all_memories()
                candidates = []

                def extractor(source, **kwargs):
                    batch = extract_candidate_memories(source, client=client, max_attempts=1, **kwargs)
                    candidates.extend(batch)
                    return batch

                row = {"case_id": case_id, "repeat": repeat, "input": text,
                       "expected": expected, "target": target, "candidates": candidates}
                try:
                    operation = extract_pending_memories([text], store=store, now=NOW, extractor=extractor)
                    after = store.all_memories()
                    checks = check_rows(expected, target, before, after, operation)
                    row.update(before=before, after=after, operation=asdict(operation),
                               checks=checks, passed=all(checks.values()))
                except Exception as exc:
                    row.update(passed=False, error=f"{type(exc).__name__}: {exc}")
                results.append(row)
                append_jsonl(root / "raw.jsonl", row)
                print(f"{case_id} #{repeat}: {'PASS' if row['passed'] else 'FAIL'}", flush=True)
    summary = {"scope": "Synthetic developer probes; not independent accuracy",
               "total": len(results), "passed": sum(row["passed"] for row in results),
               "errors": sum("error" in row for row in results),
               "cases": [{key: value for key, value in row.items() if key in
                          {"case_id", "repeat", "expected", "target", "checks", "passed", "error"}}
                         for row in results]}
    write_json(root / "summary.json", summary)
    print(f"Results: {root.resolve()}", flush=True)
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
