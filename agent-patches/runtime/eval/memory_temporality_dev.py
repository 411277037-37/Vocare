"""Development probes for temporary routine consequences and stable contrasts.

Uses only synthetic utterances with Groq and newly created isolated databases.
These hand-written probes are regression evidence, not an accuracy benchmark.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from groq import Groq

from app.llm.env import load_groq_env
from app.memory.extractor import extract_candidate_memories
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore
from eval.memory_routine_dev import seed_candidate
from evaluation.common import append_jsonl, create_run_dir, write_json


CASES = (
    ("temporary_cause", "我最近膝蓋不舒服，所以晚上比較少出去走。", None),
    ("temporary_daily", "我這陣子腳踝扭傷，暫時每天在家做伸展，不出門散步。", None),
    ("permanent_routine", "我已經十年每天晚飯後散步半小時，這是固定的長期習慣。", None),
    ("independent_preference", "我最近膝蓋不舒服，所以晚上比較少出去走，但我一直都喜歡聽鄧麗君。", None),
    ("temporary_conflict", "我最近膝蓋不舒服，所以晚上比較少出去走。", "使用者每天晚上外出走路"),
    ("code_background", "我以前是程式設計師，一直習慣使用駝峰命名。", None),
)
NOW = datetime(2026, 10, 13, 10, tzinfo=timezone(timedelta(hours=8)))


def check_rows(case_id, active, after_expiry, original):
    routines = [row for row in active if row["type"] == "routine"]
    if case_id.startswith("temporary") or case_id == "independent_preference":
        temporary = [row for row in active if row["type"] != "preference"]
        checks = {
            "routine_extracted": bool(routines),
            "temporary_scope_preserved": bool(temporary) and all(
                row["persistence"] == 1 and row["expires_at"] is not None for row in temporary
            ),
            "temporary_routines_expired": not any(row["type"] == "routine" for row in after_expiry),
        }
        if case_id == "independent_preference":
            checks["independent_preference_remains_permanent"] = any(
                row["type"] == "preference" and row["persistence"] == 2
                and row["expires_at"] is None for row in after_expiry
            )
        else:
            checks["no_temporary_memory_left_active"] = not after_expiry
        if original is not None:
            checks["old_routine_superseded_not_revived"] = original["status"] == "superseded"
        return checks
    if case_id == "permanent_routine":
        return {"stable_routine_remains_permanent": any(
            row["type"] == "routine" and row["persistence"] == 2 and row["expires_at"] is None
            for row in after_expiry
        )}
    return {"programming_background_not_discarded": any(
        row["type"] == "fact" and "程式" in row["content"] and row["persistence"] == 2
        for row in after_expiry
    )}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("repeats must be positive")
    root = create_run_dir("memory_temporality_dev", args.output_root)
    load_groq_env()
    results = []
    with Groq(timeout=45.0, max_retries=0) as client:
        for repeat in range(1, args.repeats + 1):
            for case_id, text, previous in CASES:
                store = MemoryStore(root / "databases" / f"{case_id}_{repeat}.sqlite3")
                store.initialize(now=NOW)
                original_id = store.save_memory(seed_candidate(previous), 6, previous, now=NOW) if previous else None
                candidates = []

                def extractor(source, **kwargs):
                    batch = extract_candidate_memories(source, client=client, max_attempts=1, **kwargs)
                    candidates.extend(batch)
                    return batch

                row = {"case_id": case_id, "repeat": repeat, "input": text, "candidates": candidates}
                try:
                    operation = extract_pending_memories([text], store=store, now=NOW, extractor=extractor)
                    # Read at the probe's own clock: with the wall clock, the 30-day temporary memories stored
                    # at NOW (2026-10-13) already looked expired from 2026-11-12 on, and the probe fell to 4/12.
                    active = store.retrieve_active(excluded_sensitive=(), now=NOW)
                    expired = store.expire_active(now=NOW + timedelta(days=31))
                    after = store.retrieve_active(excluded_sensitive=(), now=NOW + timedelta(days=31))
                    all_rows = store.all_memories()
                    original = next((r for r in all_rows if r["id"] == original_id), None)
                    checks = check_rows(case_id, active, after, original)
                    row.update(operation=asdict(operation), before_expiry=active,
                               expired_count=expired, after_expiry=after, rows=all_rows,
                               checks=checks, passed=all(checks.values()))
                except Exception as exc:
                    row.update(passed=False, error=f"{type(exc).__name__}: {exc}")
                results.append(row)
                append_jsonl(root / "raw.jsonl", row)
                print(f"{case_id} #{repeat}: {'PASS' if row['passed'] else 'FAIL'}", flush=True)
    summary = {"scope": "Synthetic developer probes, not independent accuracy",
               "total": len(results), "passed": sum(r["passed"] for r in results),
               "errors": sum("error" in r for r in results),
               "cases": [{k: v for k, v in r.items() if k in {"case_id", "repeat", "checks", "passed", "error"}} for r in results]}
    write_json(root / "summary.json", summary)
    print(f"Results: {root.resolve()}", flush=True)
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
