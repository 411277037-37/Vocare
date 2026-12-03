"""Follow-up-only rewrite (W2) vs no rewrite (OFF) vs rewrite every no-evidence question (W-all), corpus v7.1.

Rule: eval/data/rag_rewrite_followup_rule.md (locked, eval/results/rag_rewrite_followup_lock_20261112.txt).

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_rewrite_followup_eval   # once
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime
from pathlib import Path

import app.agent.executor as executor_module
from app.agent.executor import AgentExecutor
from app.agent.unified_planner import _create_client
from app.llm.provider import ConversationHistory
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import build_health_rag_retriever
from app.rag.rewrite import DEFAULT_REWRITE_MODEL, HealthQueryRewriter, is_followup_question
from app.rag.storage import DEFAULT_RAG_INDEX, RAGStore

RULE = Path("eval/data/rag_rewrite_followup_rule.md")
HOLDOUT = Path("eval/data/rag_rewrite_holdout.json")
LOCK = {str(RULE): "0d691accdadbc56930546b23a50489dad7f72904383fbd186cf3e36559ea7703",
        str(HOLDOUT): "238e0e2964960a541b1cf3c17345396b5a122cdec629bb96695a8fd6f824c03a"}
AUDIT = Path("eval/results/rag_rewrite_audit_20261112")
CHOICE = Path("eval/results/rag_rewrite_followup_choice_20261112.json")
# Read after the lock, decided by keyword search of the pages added since v4 (see the result file).
RELABEL = {"o02": ["736"], "of01": ["767"]}
PRODUCTION_GATE = executor_module.should_rewrite
FOLLOWUP_GATE = lambda question, history: bool(history) and is_followup_question(question)  # W2


def dev_checks():
    """D1-D3 from the two audit runs on the same day (W-all = current.json, W2 = w2_dev.json)."""
    w_all, w2 = (json.loads((AUDIT / name).read_text(encoding="utf-8"))["rows"] for name in ("current.json", "w2_dev.json"))
    same_as_off = all(r["answered"] == r["raw_answered"] for g in ("dev_ood", "elder") for r in w2[g])
    gold = lambda rows: sum(r["gold_top3"] for r in rows)
    return {"D1": same_as_off,
            "D2": gold(w2["followup_answerable"]) >= gold(w_all["followup_answerable"]),
            "D3": sum(r["answered"] for r in w2["followup_unanswerable"]) <= sum(r["answered"] for r in w_all["followup_unanswerable"]),
            "followup_gold_top3": {"W-all": gold(w_all["followup_answerable"]), "W2": gold(w2["followup_answerable"])}}


def run(retriever, rewriter, cases, system):
    executor_module.should_rewrite = (lambda _t, _h: True) if system == "W-all" else FOLLOWUP_GATE
    rows = {}
    for case in cases:
        history = ConversationHistory(system_prompt="confirm")
        for user, assistant in case.get("history", []):
            history.add_user(user)
            history.add_assistant(assistant)
        executor = AgentExecutor(llm=None, rag_retriever=retriever, conversation_history=history,
                                 rag_query_rewriter=None if system == "OFF" else rewriter)
        results, _, rewrite = asyncio.run(executor._retrieve_rag(case["question"]))
        ids = [r.chunk.source_id for r in results][:3]
        rows[case["case_id"]] = {"answered": bool(results), "top3": ids, "query": rewrite.query if rewrite else None,
                                 "gold_top3": bool(set(ids) & set(case.get("gold_source_ids") or []))}
    executor_module.should_rewrite = PRODUCTION_GATE
    return rows


def main() -> int:
    for path, digest in LOCK.items():
        if hashlib.sha256(Path(path).read_bytes()).hexdigest() != digest:
            raise SystemExit(f"{path} changed after locking")
    if CHOICE.exists():
        raise SystemExit("confirmation already run")
    checks = dev_checks()
    if not all(checks[k] for k in ("D1", "D2", "D3")):
        raise SystemExit(f"DEV not feasible: {checks}")
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    relabelled = [{**c, "gold_source_ids": RELABEL[c["case_id"]]} for c in hold["unanswerable"] if c["case_id"] in RELABEL]
    groups = {"followup": hold["followup_answerable"], "colloquial": hold["colloquial_answerable"],
              "unanswerable": [c for c in hold["unanswerable"] if c["case_id"] not in RELABEL], "relabelled": relabelled}
    embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    embedder.load()
    retriever = build_health_rag_retriever(RAGStore(DEFAULT_RAG_INDEX), embedder)
    retriever.reranker.load()
    rewriter = HealthQueryRewriter(_create_client(), model=DEFAULT_REWRITE_MODEL)
    out = {}
    for system in ("OFF", "W-all", "W2"):
        rows = {name: run(retriever, rewriter, cases, system) for name, cases in groups.items()}
        out[system] = {"rows": rows,
                       "followup_gold_top3": sum(r["gold_top3"] for r in rows["followup"].values()),
                       "colloquial_gold_top3": sum(r["gold_top3"] for r in rows["colloquial"].values()),
                       "unanswerable_rejected": sum(not r["answered"] for r in rows["unanswerable"].values()),
                       "relabelled_gold_top3": sum(r["gold_top3"] for r in rows["relabelled"].values())}
    off, wall, w2 = out["OFF"], out["W-all"], out["W2"]
    confirm = {"C1": w2["followup_gold_top3"] >= off["followup_gold_top3"] + 2 and w2["followup_gold_top3"] >= wall["followup_gold_top3"] - 1,
               "C2": w2["unanswerable_rejected"] >= wall["unanswerable_rejected"] and w2["unanswerable_rejected"] >= off["unanswerable_rejected"] - 1}
    record = {"run_at": datetime.now().astimezone().isoformat(), "index": str(DEFAULT_RAG_INDEX), "dev": checks,
              "relabel": {"o02": "736 認識泌尿道感染 lists painful or burning urination and what to do",
                          "of01": "767 痛風 (after 高血壓 in the history)",
                          "kept_unanswerable": "o01 (919 names cataract only as a diabetes complication), o04 (742 is about "
                                               "bedridden joints), of03 (diarrhoea only as a side effect in 919/1229), of04 "
                                               "(767 says gout can spread to the wrist, not wrist pain in general); o03, o05, "
                                               "o06, of02 no page"},
               "systems": out, "confirmation": confirm, "passed": all(confirm.values())}
    CHOICE.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, m in out.items():
        print(f"{name:5s} follow-ups gold Top-3 {m['followup_gold_top3']}/6 | colloquial {m['colloquial_gold_top3']}/10 | "
              f"unanswerable rejected {m['unanswerable_rejected']}/8 | relabelled {m['relabelled_gold_top3']}/2")
        for group in ("followup", "unanswerable"):
            print("     ", group, {k: (v["top3"], v["query"]) for k, v in m["rows"][group].items() if v["answered"]})
    print("DEV:", checks, "| confirmation:", confirm, "PASSED:", record["passed"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
