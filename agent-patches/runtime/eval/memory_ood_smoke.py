"""Check whether irrelevant relation candidates cause actual memory mutations.

Backs up one explicitly supplied evaluation database into a new isolated run.
Uses real production retrieval/extraction, without changing the similarity
floor or writing to the source database. Four dev sanity probes, not accuracy.
"""

import argparse
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

from groq import Groq

from app.llm.env import load_groq_env
from app.memory.semantic import create_memory_semantic_retriever
from app.memory.service import extract_pending_memories
from app.memory.extractor import extract_candidate_memories
from app.memory.storage import MemoryStore
from eval.final_validation_common import provenance
from evaluation.common import append_jsonl, create_run_dir, write_json
from evaluation.memory import DEFAULT_CASES, load_memory_cases
from evaluation.memory_retrieval import OUT_OF_DOMAIN_PROBES


def snapshot(path):
    with sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True) as connection:
        return connection.execute("SELECT * FROM memories ORDER BY id").fetchall()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-db", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, default=Path("eval/results/system_validation_20261003"))
    args = parser.parse_args()
    if not args.source_db.is_file():
        raise SystemExit("Source evaluation database does not exist")
    run_dir = create_run_dir("memory_ood_smoke", args.output_root)
    target = run_dir / "memories.sqlite3"
    original = snapshot(args.source_db)
    with sqlite3.connect(f"{args.source_db.resolve().as_uri()}?mode=ro", uri=True) as source:
        with sqlite3.connect(target) as destination:
            source.backup(destination)
    store = MemoryStore(target)
    retriever = create_memory_semantic_retriever()
    now, _ = load_memory_cases(DEFAULT_CASES)
    rows = []
    load_groq_env()
    with Groq(max_retries=0) as client:
        def extractor(text, **kwargs):
            return extract_candidate_memories(text, client=client, max_attempts=1, **kwargs)
        for probe in OUT_OF_DOMAIN_PROBES:
            before = snapshot(target)
            operation = extract_pending_memories([probe], store=store, extractor=extractor,
                                                retriever=retriever, now=now)
            row = {"probe": probe, "operation": asdict(operation),
                   "memory_rows_unchanged": before == snapshot(target)}
            rows.append(row)
            append_jsonl(run_dir / "raw.jsonl", row)
            print(f"{probe}: unchanged={row['memory_rows_unchanged']} stored={operation.stored_count}", flush=True)
    report = {"scope": "four developer sanity probes; not independent accuracy",
              "provenance": provenance(), "source_db": str(args.source_db), "cases": rows,
              "source_rows_unchanged": snapshot(args.source_db) == original,
              "all_passed": all(row["memory_rows_unchanged"] and row["operation"]["stored_count"] == 0 for row in rows)}
    write_json(run_dir / "summary.json", report)
    print(f"Results: {run_dir}", flush=True)
    return 0 if report["all_passed"] and report["source_rows_unchanged"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
