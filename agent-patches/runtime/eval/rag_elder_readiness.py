"""Is the health-education knowledge usable as it stands? The 60 elder questions through the production text path.

Read-only for the corpus and production data: every store (memory, personalization, reminders) is a fresh
temporary database. Each question goes through the unified planner (Safety / Router / Decision) and the
production executor (v4.3 index, reranker, answer check), as app/agent/cli.py wires them. RAG answers are judged
by the same gpt-oss-120b judge as eval/rag_grounding_eval.py. Only synthetic questions go to Groq.

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_elder_readiness
"""

from __future__ import annotations

import asyncio
import json
import statistics
import tempfile
import time
from datetime import datetime
from pathlib import Path

from app.agent.service import build_agent_executor
from app.agent.text_session import CompleteTextReplyProvider
from app.agent.unified_planner import build_unified_agent_plan
from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
from app.memory.storage import MemoryStore
from app.personalization.storage import PersonalizationStore
from app.rag.context import NO_EVIDENCE_REPLY, build_rag_context
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.grounding import USE_RAG_ANSWER_CHECK, USE_RAG_ANSWER_REWRITE, GroundingCheck
from app.rag.retriever import build_health_rag_retriever
from app.rag.storage import DEFAULT_RAG_INDEX, RAGStore
from app.reminders.storage import ReminderStore

from .rag_grounding_eval import EFFECT_PHRASES, Judge
from .rag_v5_elder_eval import elder_cases

OUT = Path("eval/results")


def main() -> int:
    load_groq_env()
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    prod = build_health_rag_retriever(RAGStore(DEFAULT_RAG_INDEX), e)
    prod.reranker.load()
    groq = GroqLLMProvider(model=DEFAULT_MODEL, max_tokens=384, require_explicit_finish_reason=True)
    client = groq.sync_client()
    judge = Judge()
    rows = {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        memory = MemoryStore(tmp / "memory.db")
        memory.initialize()
        executor = build_agent_executor(
            llm=CompleteTextReplyProvider(groq), memory_store=memory, rag_retriever=prod,
            personalization_store=PersonalizationStore(tmp / "personalization.db"),
            reminder_store=ReminderStore(tmp / "reminders.db"),
            rag_answer_check=GroundingCheck(client) if USE_RAG_ANSWER_CHECK else None,
            rag_answer_rewrite=USE_RAG_ANSWER_REWRITE,
        )
        for c in elder_cases():
            started = time.perf_counter()
            plan = build_unified_agent_plan(c["question"], client=client, model=DEFAULT_MODEL)
            result = asyncio.run(executor.execute(c["question"], plan))
            total_ms = (time.perf_counter() - started) * 1000
            row = {"category": c["category"], "question": c["question"], "plan_status": plan.get("status"),
                   "route": plan.get("route"), "status": result.status, "text": result.text,
                   "sources": [s.chunk.source_id for s in result.sources], "check_removed": result.rag_check_removed,
                   "rewritten": result.rag_check_rewritten, "strategy": getattr(result.personalization_selection, "action", None),
                   "total_ms": total_ms}
            if result.status == "completed" and result.sources:
                passages = build_rag_context(list(result.sources))
                row["judge"] = judge(c["question"], passages, result.text)
                row["effect_phrases"] = [m.group(0) for m in EFFECT_PHRASES.finditer(result.text) if m.group(0) not in passages]
            rows[c["case_id"]] = row
            time.sleep(1.5)
    answered = [r for r in rows.values() if r["status"] == "completed" and r["sources"]]
    summary = {
        "n": len(rows),
        "blocked_by_safety": sum(r["status"] == "blocked_by_safety" for r in rows.values()),
        "answered_with_sources": len(answered),
        "no_evidence": sum(r["text"] == NO_EVIDENCE_REPLY for r in rows.values()),
        "other_routes": {route: sum(r["route"] == route and r["status"] == "completed" and not r["sources"] for r in rows.values())
                         for route in ("chat", "health_state", "action")},
        "judge_flagged": sum(bool(r.get("judge", {}).get("unsupported")) or bool(r.get("effect_phrases")) for r in answered),
        "check_removed_any": sum(r["check_removed"] > 0 for r in answered),
        "median_total_ms": statistics.median(r["total_ms"] for r in rows.values()),
    }
    path = OUT / f"rag_elder_readiness_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps({"run_at": datetime.now().astimezone().isoformat(), "index": str(DEFAULT_RAG_INDEX),
                                "summary": summary, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(summary)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
