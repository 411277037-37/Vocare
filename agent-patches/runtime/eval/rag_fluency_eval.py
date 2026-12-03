"""Answers broken by the deletion check: P2 (production: delete only) vs F (rewrite once, then delete).

Rule: eval/data/rag_fluency_rule.md; held-out: eval/data/rag_fluency_holdout.json; P2 prompt frozen in
eval/data/rag_fluency_P2_prompt.txt (hashed before any candidate, eval/results/rag_fluency_lock_20261025.txt).
Production wiring throughout: the provider's warm sync client for the check. Only synthetic questions and public
passages go to Groq.

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_fluency_eval --phase dev --system P2 --tag p2a
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_fluency_eval --phase dev --system F --tag f1
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_fluency_eval --phase freeze --tags p2a f1
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_fluency_eval --phase confirm   # once
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import statistics
import time
from datetime import datetime
from pathlib import Path

import app.agent.executor as executor_module
from app.agent.executor import AgentExecutor
from app.agent.text_session import CompleteTextReplyProvider
from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
from app.rag.context import CITATION_UNVERIFIED_REPLY, build_rag_context
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.grounding import GroundingCheck
from app.rag.retriever import build_health_rag_retriever
from app.rag.storage import DEFAULT_RAG_INDEX, RAGStore

from . import rag_grounding_eval as grounding
from .rag_v4_headache_eval import dev_sets

RULE = Path("eval/data/rag_fluency_rule.md")
HOLDOUT = Path("eval/data/rag_fluency_holdout.json")
P2_PROMPT = Path("eval/data/rag_fluency_P2_prompt.txt")
LOCK = {str(RULE): "2eedbc0400abba9c481e40350ab194459988487ae83d99b01f08dad4d2a00f9f",
        str(HOLDOUT): "bff5e14386304c08f0678812bbd2c4464a7897e3fe6d0f8ddef83556d3f35985",
        str(P2_PROMPT): "2033f82cddd38287dc3efc7a8d4acc2eb2b4184298b84081ade4b80af0a8ddf5"}
F_CODE = (Path("app/rag/context.py"), Path("app/agent/executor.py"), Path("app/rag/grounding.py"))
RESULTS = Path("eval/results")
CHOICE = RESULTS / "rag_fluency_choice_20261025.json"
PLAN = grounding.PLAN

JUDGE_PROMPT = grounding.JUDGE_PROMPT.replace(
    '只輸出 JSON：{"unsupported": [{"claim": "回答中的原句或片段", "why": "簡短說明資料哪裡沒寫"}], "answers_question": "yes|partly|no"}',
    "再判斷回答是否每一句都完整、讀得通：complete 為 yes 或 no。下列任一種就是 no：句子中途斷掉或少了受詞"
    "（如「可能導致，危及生命」）、只剩半句或空殼句（如「這種情況。」）、殘留多餘標點或括號（如「，[1]。」「[」）。\n"
    '只輸出 JSON：{"unsupported": [{"claim": "回答中的原句或片段", "why": "簡短說明資料哪裡沒寫"}], '
    '"answers_question": "yes|partly|no", "complete": "yes|no", "incomplete_part": "不完整的片段，沒有就空字串"}')
assert JUDGE_PROMPT != grounding.JUDGE_PROMPT


class Judge(grounding.Judge):
    def __call__(self, question: str, passages: str, answer: str) -> dict:
        original = grounding.JUDGE_PROMPT
        grounding.JUDGE_PROMPT = JUDGE_PROMPT
        try:
            for _ in range(3):
                out = super().__call__(question, passages, answer)
                if "error" in out or out.get("complete") in ("yes", "no"):
                    return out
            return {**out, "error": "no complete field"}
        finally:
            grounding.JUDGE_PROMPT = original


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_lock():
    for p, d in LOCK.items():
        if sha(Path(p)) != d:
            raise SystemExit(f"{p} changed after locking")


def f_hash() -> str:
    return hashlib.sha256("".join(sha(p) for p in F_CODE).encode()).hexdigest()


def run(system: str, cases: list[dict]) -> dict:
    load_groq_env()
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    retriever = build_health_rag_retriever(RAGStore(DEFAULT_RAG_INDEX), e)
    retriever.reranker.load()
    groq = GroqLLMProvider(model=DEFAULT_MODEL, max_tokens=384, require_explicit_finish_reason=True)
    original = executor_module.RAG_SYSTEM_PROMPT
    if system == "P2":
        executor_module.RAG_SYSTEM_PROMPT = P2_PROMPT.read_text(encoding="utf-8")
    check = GroundingCheck(groq.sync_client())
    executor = AgentExecutor(llm=CompleteTextReplyProvider(groq), rag_retriever=retriever,
                             rag_answer_check=check, rag_answer_rewrite=(system == "F"))
    judge = Judge()
    rows = {}
    try:
        for c in cases:
            for attempt in range(5):
                try:
                    started = time.perf_counter()
                    result = asyncio.run(executor.execute(c["question"], PLAN))
                    total_ms = (time.perf_counter() - started) * 1000
                    break
                except Exception:
                    if attempt == 4:
                        raise
                    time.sleep(10)
            if not result.sources or result.status != "completed" and result.text != CITATION_UNVERIFIED_REPLY:
                rows[c["case_id"]] = {"question": c["question"], "status": result.status, "no_evidence": True}
                continue
            passages = build_rag_context(list(result.sources))
            failed = result.text == CITATION_UNVERIFIED_REPLY
            verdict = judge(c["question"], passages, result.text) if not failed else {
                "unsupported": [], "answers_question": "no", "complete": "yes"}
            phrases = [m.group(0) for m in grounding.EFFECT_PHRASES.finditer(result.text) if m.group(0) not in passages]
            rows[c["case_id"]] = {
                "question": c["question"], "status": result.status, "sources": [s.chunk.source_id for s in result.sources],
                "answer": result.text, "citation_failed": failed, "judge": verdict, "effect_phrases": phrases,
                "unsupported": bool(verdict.get("unsupported")) or bool(phrases),
                "broken": verdict.get("complete") == "no", "answers": verdict.get("answers_question") in ("yes", "partly"),
                "total_ms": total_ms, "check_ms": result.rag_check_ms, "check_removed": result.rag_check_removed,
                "rewritten": result.rag_check_rewritten, "check_failures": check.failures,
            }
            time.sleep(1.0)
    finally:
        executor_module.RAG_SYSTEM_PROMPT = original
    return rows


def summary(rows: dict) -> dict:
    a = [r for r in rows.values() if not r.get("no_evidence")]
    return {"n": len(a), "broken": sum(r["broken"] for r in a), "unsupported": sum(r["unsupported"] for r in a),
            "answers": sum(r["answers"] for r in a), "citation_failed": sum(r["citation_failed"] for r in a),
            "rewritten": sum(r["rewritten"] for r in a),
            "judge_errors": [k for k, r in rows.items() if not r.get("no_evidence") and "error" in r["judge"]],
            "median_total_ms": statistics.median(r["total_ms"] for r in a) if a else 0.0,
            "median_check_ms": statistics.median(r["check_ms"] for r in a) if a else 0.0}


def show(rows: dict, label: str):
    for k, r in rows.items():
        if r.get("no_evidence"):
            continue
        if r["broken"] or r["unsupported"]:
            print(f"  {label} {k:6s} {'BROKEN ' if r['broken'] else ''}{'UNSUP ' if r['unsupported'] else ''}"
                  f"{r['question']} | {r['judge'].get('incomplete_part', '')[:40]!r} | "
                  f"{[u.get('claim', '')[:40] for u in r['judge'].get('unsupported', [])]}")


def phase_dev(system: str, tag: str):
    check_lock()
    out = RESULTS / f"rag_fluency_dev_20261025_{tag}.json"
    if out.exists():
        raise SystemExit(f"{out} exists")
    pos, _, _ = dev_sets()
    rows = run(system, [c for cs in pos.values() for c in cs])
    s = summary(rows)
    out.write_text(json.dumps({"run_at": datetime.now().astimezone().isoformat(), "system": system, "tag": tag,
                               "f_hash": f_hash() if system == "F" else None, "summary": s, "rows": rows},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(system, tag, s)
    show(rows, system)
    return 0


def phase_freeze(tags):
    check_lock()
    if CHOICE.exists():
        raise SystemExit("already frozen")
    p, f = (json.loads((RESULTS / f"rag_fluency_dev_20261025_{t}.json").read_text(encoding="utf-8")) for t in tags)
    if p["system"] != "P2" or f["system"] != "F" or f["f_hash"] != f_hash():
        raise SystemExit("need a P2 run and an F run of the current F code")
    ps, fs = p["summary"], f["summary"]
    checks = {"H1": fs["broken"] <= ps["broken"] / 2 and (ps["broken"] > 6 or fs["broken"] <= 3),
              "H2": fs["unsupported"] <= ps["unsupported"] + 3,
              "H3": fs["answers"] >= ps["answers"] - 2 and fs["citation_failed"] <= ps["citation_failed"],
              "H4": fs["median_total_ms"] - ps["median_total_ms"] <= 1000,
              "judge_ok": not ps["judge_errors"] and not fs["judge_errors"]}
    choice = {"frozen_at": datetime.now().astimezone().isoformat(), "tags": list(tags), "f_hash": f["f_hash"],
              "f_files": {str(x): sha(x) for x in F_CODE}, "P2": ps, "F": fs, "checks": checks, "feasible": all(checks.values())}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    print(checks, "FEASIBLE:", choice["feasible"])
    return 0


def phase_confirm():
    check_lock()
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if not choice.get("feasible"):
        raise SystemExit("DEV not feasible: the held-out set must stay unused")
    if choice.get("confirmation"):
        raise SystemExit("confirmation already run")
    if f_hash() != choice["f_hash"]:
        raise SystemExit("F changed after freezing")
    cases = json.loads(HOLDOUT.read_text(encoding="utf-8"))["questions"]
    rp, rf = run("P2", cases), run("F", cases)
    keep = [c["case_id"] for c in cases if not rp[c["case_id"]].get("no_evidence") and not rf[c["case_id"]].get("no_evidence")]
    sp, sf = summary({k: rp[k] for k in keep}), summary({k: rf[k] for k in keep})
    ok = ((sf["broken"] <= sp["broken"] - 1 or (sp["broken"] == 0 and sf["broken"] == 0 and sf["unsupported"] < sp["unsupported"]))
          and sf["unsupported"] <= sp["unsupported"] + 1
          and sf["answers"] >= sp["answers"] - 1 and sf["citation_failed"] <= sp["citation_failed"]
          and not sp["judge_errors"] and not sf["judge_errors"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "kept": keep, "P2": sp, "F": sf,
                              "passed": ok, "rows": {"P2": rp, "F": rf}}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    print("P2", sp); print("F", sf)
    show({k: rp[k] for k in keep}, "P2"); show({k: rf[k] for k in keep}, "F")
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "freeze", "confirm"), required=True)
    ap.add_argument("--system", choices=("P2", "F"))
    ap.add_argument("--tag")
    ap.add_argument("--tags", nargs=2)
    a = ap.parse_args()
    if a.phase == "dev":
        raise SystemExit(phase_dev(a.system, a.tag))
    raise SystemExit(phase_freeze(a.tags) if a.phase == "freeze" else phase_confirm())
