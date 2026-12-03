"""Audit of the production follow-up rewrite (on since 2026-11-09) on corpus v7.1: what does it add, and where.

Measurement only; nothing is selected here. Rewrite runs only after the raw question found no evidence, so every
question answered without it keeps the same evidence. Live Groq (gpt-oss-20b), production retriever.

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_rewrite_audit --tag <name>
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from app.agent.executor import AgentExecutor
from app.agent.unified_planner import _create_client
from app.llm.provider import ConversationHistory
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import build_health_rag_retriever
from app.rag.rewrite import DEFAULT_REWRITE_MODEL, HealthQueryRewriter
from app.rag.storage import DEFAULT_RAG_INDEX, RAGStore

from .final_validation_common import write_json
from .rag_v5_elder_eval import elder_cases
from .rag_v7_eval import dev_sets, elder_gold

OUTPUT = Path("eval/results/rag_rewrite_audit_20261112")
FOLLOWUPS = Path("eval/data/rag_rewrite_dev.json")


def groups():
    pos, ood, gold = dev_sets()
    elder, egold = elder_cases(), elder_gold()
    follow = json.loads(FOLLOWUPS.read_text(encoding="utf-8"))
    return {
        "dev_ood": [{**c, "history": [], "gold": []} for cs in ood.values() for c in cs],
        "dev_answerable": [{**c, "history": [], "gold": gold[c["case_id"]]} for cs in pos.values() for c in cs],
        "elder": [{**c, "history": [], "gold": egold[c["case_id"]]} for c in elder],
        "followup_answerable": [{**c, "gold": c["gold_source_ids"]} for c in follow["followup_answerable"]],
        "followup_unanswerable": [{**c, "gold": []} for c in follow["followup_unanswerable"]],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--system", choices=("production", "followup-only"), default="production",
                        help="followup-only: the W2 gate of eval/data/rag_rewrite_followup_rule.md (not adopted)")
    args = parser.parse_args()
    if args.system == "followup-only":
        import app.agent.executor as executor_module
        from app.rag.rewrite import is_followup_question
        executor_module.should_rewrite = lambda text, history: bool(history) and is_followup_question(text)
    embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    embedder.load()
    retriever = build_health_rag_retriever(RAGStore(DEFAULT_RAG_INDEX), embedder)
    retriever.reranker.load()
    rewriter = HealthQueryRewriter(_create_client(), model=DEFAULT_REWRITE_MODEL)
    out, summary = {}, {}
    for name, cases in groups().items():
        rows = []
        for case in cases:
            history = ConversationHistory(system_prompt="audit")
            for user, assistant in case["history"]:
                history.add_user(user)
                history.add_assistant(assistant)
            executor = AgentExecutor(llm=None, rag_retriever=retriever, conversation_history=history,
                                     rag_query_rewriter=rewriter)
            raw, _ = retriever.search(case["question"])
            results, _, rewrite = asyncio.run(executor._retrieve_rag(case["question"]))
            ids = [r.chunk.source_id for r in results][:3]
            rows.append({"case_id": case["case_id"], "question": case["question"], "history": bool(case["history"]),
                         "raw_answered": bool(raw), "answered": bool(results),
                         "query": rewrite.query if rewrite else None, "declined": bool(rewrite and rewrite.declined),
                         "top3": ids, "gold": case["gold"], "gold_top3": bool(set(ids) & set(case["gold"]))})
        added = [r for r in rows if r["answered"] and not r["raw_answered"]]
        summary[name] = {"n": len(rows), "raw_answered": sum(r["raw_answered"] for r in rows),
                         "answered": sum(r["answered"] for r in rows), "added_by_rewrite": len(added),
                         "added_with_gold_top3": sum(r["gold_top3"] for r in added),
                         "added_without_gold": [f"{r['case_id']} {r['question']} → {r['query']} → {r['top3']}"
                                                for r in added if not r["gold_top3"]]}
        out[name] = rows
        print(name, json.dumps({k: v for k, v in summary[name].items() if k != "added_without_gold"}, ensure_ascii=False), flush=True)
        for line in summary[name]["added_without_gold"]:
            print("   答了但不是標準來源／本該拒答:", line, flush=True)
    write_json(OUTPUT / f"{args.tag}.json", {"index": str(DEFAULT_RAG_INDEX), "summary": summary, "rows": out})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
