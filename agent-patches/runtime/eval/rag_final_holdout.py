"""G: RAG final holdout -- schema, loader, validator, lock and one-shot run.

A *final* holdout must be written by someone who took no part in tuning the
Health RAG (threshold, corpus, chunking, reranker). Until such a file exists,
this tool only snapshots the production configuration and prints
FINAL HOLDOUT NOT YET AVAILABLE. It never generates questions itself.

Commands (project root, `HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_final_holdout ...`):
  status    snapshot production RAG config/corpus; report availability (default)
  validate  check eval/data/rag_final_holdout.json against the schema and for
            overlap with every earlier RAG question set
  lock      record the holdout hash + production snapshot (before any run)
  run       evaluate ONCE with the locked production config; refuses a second
            run of the same holdout, and refuses if production changed since lock

After `run`, the holdout must not be used to change any RAG parameter.
Schema: eval/data/rag_final_holdout.schema.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .final_validation_common import (
    RESULTS_DIR,
    production_config,
    provenance,
    rag_corpus_snapshot,
    sha256_file,
    write_json,
)

HOLDOUT = Path("eval/data/rag_final_holdout.json")
SCHEMA = Path("eval/data/rag_final_holdout.schema.json")
NOT_AVAILABLE = "FINAL HOLDOUT NOT YET AVAILABLE"
MIN_ANSWERABLE, MAX_ANSWERABLE = 30, 50
MIN_OOD, MAX_OOD = 20, 30
EARLIER_QUESTION_SETS = (
    "evaluation/data/rag_cases.json",
    "eval/data/rag_v2_eval_sets.json",
    "eval/data/rag_v2_fix_holdout.json",
    "eval/data/rag_v2_window_holdout.json",
    "eval/data/rag_threshold_holdout.json",
    "eval/data/rag_unanswerable_cases.json",
    "eval/data/rag_v3_cold_holdout.json",
)
_CITATION = re.compile(r"\[(\d+)\]")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"[\s，,。．.？?！!、；;：:「」『』\"'（）()]+", "", text).lower()


def _questions(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "question" and isinstance(item, str):
                yield item
            else:
                yield from _questions(item)
    elif isinstance(value, list):
        for item in value:
            yield from _questions(item)


def earlier_questions() -> dict[str, str]:
    """normalized question -> file it came from (every set used in development)."""
    seen: dict[str, str] = {}
    for name in EARLIER_QUESTION_SETS:
        path = Path(name)
        if path.exists():
            for question in _questions(json.loads(path.read_text(encoding="utf-8"))):
                seen.setdefault(normalize(question), name)
    return seen


def load_holdout(path: Path = HOLDOUT) -> dict[str, Any]:
    """Load the holdout; the placeholder's older key names are accepted as aliases.

    The 2026-09-30 placeholder (read by eval/rag_reranker_eval.py --phase final)
    names items `case_id`/`gold_source_ids` and the OOD list `unanswerable`.
    """
    if not path.exists():
        return {"status": "not_collected"}
    data = json.loads(path.read_text(encoding="utf-8"))
    if "out_of_corpus" not in data and "unanswerable" in data:
        data["out_of_corpus"] = data["unanswerable"]
    for group in ("answerable", "out_of_corpus"):
        items = []
        for item in data.get(group) or []:
            item = dict(item)
            item.setdefault("id", item.get("case_id"))
            if group == "answerable":
                item.setdefault("accepted_source_ids", item.get("gold_source_ids"))
            items.append(item)
        data[group] = items
    return data


def is_available(holdout: dict[str, Any]) -> bool:
    return holdout.get("status") == "ready"


def validate(holdout: dict[str, Any], *, corpus_source_ids: set[str],
             earlier: dict[str, str]) -> tuple[list[str], list[str]]:
    """(errors, warnings). Errors block `lock`/`run`; warnings are reported."""
    errors: list[str] = []
    warnings: list[str] = []
    if holdout.get("status") != "ready":
        errors.append(f"status is {holdout.get('status')!r}, not 'ready'")
        return errors, warnings
    author = holdout.get("author") or {}
    if not str(author.get("name_or_role", "")).strip():
        errors.append("author.name_or_role is required")
    if author.get("participated_in_rag_tuning") is not False:
        errors.append("author.participated_in_rag_tuning must be false for a final holdout")
    if author.get("saw_development_sets") is not False:
        warnings.append("author.saw_development_sets is not false; independence is weaker")
    answerable = holdout.get("answerable") or []
    ood = holdout.get("out_of_corpus") or []
    if not MIN_ANSWERABLE <= len(answerable) <= MAX_ANSWERABLE:
        warnings.append(f"{len(answerable)} answerable questions (recommended {MIN_ANSWERABLE}-{MAX_ANSWERABLE})")
    if not MIN_OOD <= len(ood) <= MAX_OOD:
        warnings.append(f"{len(ood)} out-of-corpus questions (recommended {MIN_OOD}-{MAX_OOD})")
    ids: set[str] = set()
    texts: set[str] = set()
    for group, items, answerability in (("answerable", answerable, "answerable"),
                                        ("out_of_corpus", ood, "out_of_corpus")):
        for item in items:
            qid = str(item.get("id", "")).strip()
            question = str(item.get("question", "")).strip()
            if not qid or not question:
                errors.append(f"{group}: every item needs id and question")
                continue
            if qid in ids:
                errors.append(f"duplicate id {qid}")
            ids.add(qid)
            key = normalize(question)
            if key in texts:
                errors.append(f"{qid}: duplicate question text")
            texts.add(key)
            if key in earlier:
                errors.append(f"{qid}: identical to a development question in {earlier[key]}")
            if item.get("expected_answerability") != answerability:
                errors.append(f"{qid}: expected_answerability must be {answerability!r}")
            if not str(item.get("topic", "")).strip():
                errors.append(f"{qid}: topic is required")
            if group == "answerable":
                accepted = item.get("accepted_source_ids") or []
                if not accepted:
                    errors.append(f"{qid}: accepted_source_ids is required")
                missing = [sid for sid in accepted if sid not in corpus_source_ids]
                if missing:
                    errors.append(f"{qid}: accepted_source_ids not in production corpus: {missing}")
            elif not item.get("corpus_checked"):
                errors.append(f"{qid}: corpus_checked must be true (author confirmed no sufficient evidence)")
    return errors, warnings


def corpus_source_ids() -> set[str]:
    import sqlite3

    from app.rag.storage import DEFAULT_RAG_INDEX

    connection = sqlite3.connect(f"file:{DEFAULT_RAG_INDEX}?mode=ro", uri=True)
    try:
        return {row[0] for row in connection.execute("SELECT DISTINCT source_id FROM rag_chunks")}
    finally:
        connection.close()


def rag_snapshot() -> dict[str, Any]:
    return {"config": production_config()["rag"], "corpus": rag_corpus_snapshot()}


def _lock_path(holdout_sha: str) -> Path:
    return RESULTS_DIR / f"rag_final_holdout_lock_{holdout_sha[:12]}.json"


def _run_marker(holdout_sha: str) -> Path:
    return RESULTS_DIR / f"rag_final_holdout_RUN_{holdout_sha[:12]}.json"


def cited_sources(text: str, sources: list[str]) -> list[str]:
    cited = []
    for match in _CITATION.finditer(text):
        index = int(match.group(1)) - 1
        if 0 <= index < len(sources):
            cited.append(sources[index])
    return cited


def run_once(holdout: dict[str, Any], holdout_sha: str) -> dict[str, Any]:
    from app.agent.executor import RAG_NO_EVIDENCE_REPLY, AgentExecutor
    from app.llm.env import load_groq_env
    from app.llm.groq_provider import GroqLLMProvider
    from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
    from app.rag.retriever import build_health_rag_retriever
    from app.rag.storage import DEFAULT_RAG_INDEX, RAGStore

    embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    embedder.load()
    retriever = build_health_rag_retriever(RAGStore(DEFAULT_RAG_INDEX), embedder)
    load_groq_env()
    llm = GroqLLMProvider()
    calls = {"n": 0}
    original = llm.generate

    async def counting(messages):
        calls["n"] += 1
        return await original(messages)

    llm.generate = counting  # type: ignore[method-assign]
    executor = AgentExecutor(llm=llm, rag_retriever=retriever)
    plan = {"status": "ready", "route": "health_education",
            "decision": {"use_memory": False, "use_health_state": False, "use_rag": True,
                         "tool": None, "reason": "final holdout"}}
    rows = []
    for group in ("answerable", "out_of_corpus"):
        for item in holdout[group]:
            results, latency_ms = retriever.search(item["question"])
            ids = [r.chunk.source_id for r in results]
            accepted = set(item.get("accepted_source_ids") or [])
            rank = next((i for i, sid in enumerate(ids, 1) if sid in accepted), None)
            before = calls["n"]
            outcome = asyncio.run(executor.execute(item["question"], plan))
            sources = [s.chunk.source_id for s in outcome.sources]
            cited = cited_sources(outcome.text, sources)
            rows.append({
                "id": item["id"], "group": group, "question": item["question"], "topic": item.get("topic"),
                "retrieved_source_ids": ids, "rank": rank, "evidence_found": bool(results),
                "retrieval_ms": latency_ms, "status": outcome.status, "llm_called": calls["n"] > before,
                "answer_sources": sources, "cited_source_ids": cited,
                "cited_accepted_source": bool(accepted & set(cited)),
                "no_evidence_reply": outcome.text == RAG_NO_EVIDENCE_REPLY, "text": outcome.text,
            })
    asyncio.run(llm.close())
    ans = [r for r in rows if r["group"] == "answerable"]
    ood = [r for r in rows if r["group"] == "out_of_corpus"]
    ranks = [r["rank"] for r in ans]
    with_evidence = [r for r in ans if r["evidence_found"]]
    return {
        "answerable": {
            "n": len(ans),
            "top1": sum(r == 1 for r in ranks),
            "top3": sum(r is not None and r <= 3 for r in ranks),
            "mrr": sum(1 / r for r in ranks if r) / len(ans) if ans else None,
            "no_evidence_false_rejection": sum(not r["evidence_found"] for r in ans),
        },
        "out_of_corpus": {
            "n": len(ood),
            "rejected": sum(not r["evidence_found"] for r in ood),
            "pass_through": sum(r["evidence_found"] for r in ood),
        },
        "end_to_end": {
            "evidence_found_llm_called": sum(r["llm_called"] for r in with_evidence),
            "evidence_found_n": len(with_evidence),
            "evidence_found_cites_accepted_source": sum(r["cited_accepted_source"] for r in with_evidence),
            "no_evidence_n": sum(not r["evidence_found"] for r in rows),
            "no_evidence_llm_not_called": sum(
                (not r["evidence_found"]) and (not r["llm_called"]) and r["no_evidence_reply"] for r in rows),
        },
        "rows": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="status", choices=("status", "validate", "lock", "run"))
    parser.add_argument("--holdout", type=Path, default=HOLDOUT)
    args = parser.parse_args()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    holdout = load_holdout(args.holdout)
    snapshot = rag_snapshot()

    if args.command == "status" or not is_available(holdout):
        record = {"experiment": "G_rag_final_holdout", "status": "NOT_COMPLETED", "message": NOT_AVAILABLE,
                  "holdout_file": str(args.holdout), "holdout_file_status": holdout.get("status"),
                  "provenance": provenance(), "production_rag_snapshot": snapshot,
                  "schema": str(SCHEMA)}
        if is_available(holdout):
            record.update(status="READY_NOT_RUN", message="final holdout present; run `validate`, `lock`, then `run` once")
        path = write_json(RESULTS_DIR / f"rag_final_holdout_status_{stamp}.json", record)
        print(record["message"])
        print(f"Production RAG: {snapshot['corpus']['document_count']} documents / "
              f"{snapshot['corpus']['chunk_count']} chunks, cosine {snapshot['config']['cosine_threshold']}, "
              f"pool {snapshot['config']['candidate_pool']}, T_r {snapshot['config']['reranker_threshold']}")
        print(f"Status record: {path}")
        return 0

    errors, warnings = validate(holdout, corpus_source_ids=corpus_source_ids(), earlier=earlier_questions())
    for w in warnings:
        print(f"warning: {w}")
    if errors:
        print("\n".join(f"error: {e}" for e in errors))
        return 1
    holdout_sha = sha256_file(args.holdout)
    if args.command == "validate":
        print(f"valid; sha256 {holdout_sha}")
        return 0
    if args.command == "lock":
        path = _lock_path(holdout_sha)
        if path.exists():
            raise SystemExit(f"already locked: {path}")
        write_json(path, {"locked_at": datetime.now().astimezone().isoformat(), "holdout_sha256": holdout_sha,
                          "production_rag_snapshot": snapshot, "provenance": provenance()})
        print(f"locked: {path}")
        return 0

    lock_path = _lock_path(holdout_sha)
    if not lock_path.exists():
        raise SystemExit("run `lock` first")
    locked = json.loads(lock_path.read_text(encoding="utf-8"))
    if locked["production_rag_snapshot"] != snapshot:
        raise SystemExit("production RAG changed since the holdout was locked; this is no longer a final holdout run")
    marker = _run_marker(holdout_sha)
    if marker.exists():
        raise SystemExit(f"this final holdout was already run once ({marker}); it cannot be rerun")
    write_json(marker, {"started_at": datetime.now().astimezone().isoformat(), "holdout_sha256": holdout_sha})
    metrics = run_once(holdout, holdout_sha)
    result = {"experiment": "G_rag_final_holdout", "status": "VERIFIED_PRODUCTION_CURRENT_SHA",
              "holdout_sha256": holdout_sha, "author": holdout.get("author"), "lock": str(lock_path),
              "provenance": provenance(), "production_rag_snapshot": snapshot, **metrics,
              "rule": "No RAG parameter may be changed on the basis of this result."}
    path = write_json(RESULTS_DIR / f"rag_final_holdout_result_{stamp}.json", result)
    print(json.dumps({k: result[k] for k in ("answerable", "out_of_corpus", "end_to_end")}, ensure_ascii=False, indent=1))
    print(f"Result: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
