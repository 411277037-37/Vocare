"""Two answer rules (no content for another situation, no guessed diagnosis): P3 (production prompt, frozen in
eval/data/rag_relevance_P3_prompt.txt) vs R (the prompt in app/rag/context.py now).

Rule: eval/data/rag_relevance_rule.md; held-out: eval/data/rag_relevance_holdout.json (hashed before any candidate,
eval/results/rag_relevance_lock_20261026.txt). Production wiring (v6.1 index, check + one rewrite, warm client).

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_relevance_eval --phase dev --system P3 --tag p3a
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_relevance_eval --phase dev --system R --tag r1
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_relevance_eval --phase freeze --tags p3a r1
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_relevance_eval --phase confirm   # once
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

from . import rag_fluency_eval as fluency
from . import rag_grounding_eval as grounding
from .rag_v5_elder_eval import elder_cases
from .rag_v6_1_eval import dev_sets as v61_dev_sets

RULE = Path("eval/data/rag_relevance_rule.md")
HOLDOUT = Path("eval/data/rag_relevance_holdout.json")
P3_PROMPT = Path("eval/data/rag_relevance_P3_prompt.txt")
LOCK = {str(RULE): "43ede3b05104f494f1b0122388e79748c6e0d06b17cd98624f1e6397e7b5d891",
        str(HOLDOUT): "de0e732ac3623eadfc22404ae32ae6ccc0cda167657c3b4f36a884298e9ccf49",
        str(P3_PROMPT): "2033f82cddd38287dc3efc7a8d4acc2eb2b4184298b84081ade4b80af0a8ddf5"}
R_CODE = (Path("app/rag/context.py"), Path("app/agent/executor.py"), Path("app/rag/grounding.py"))
RESULTS = Path("eval/results")
CHOICE = RESULTS / "rag_relevance_choice_20261026.json"
PLAN = grounding.PLAN

JUDGE_PROMPT = fluency.JUDGE_PROMPT.replace(
    '只輸出 JSON：{"unsupported"',
    "另外判斷兩件事：off_scope 為 yes 表示回答用了寫給問題沒提到的對象或情境的內容（例如問在家，卻講住院病人、"
    "鼻胃管、輪椅或某種手術後的照顧）；speculation 為 yes 表示回答猜測使用者可能得了什麼病或狀況"
    "（例如「可能是濕疹」「可能是貧血」）。\n"
    '只輸出 JSON：{"unsupported"').replace(
    '"complete": "yes|no", "incomplete_part": "不完整的片段，沒有就空字串"}',
    '"complete": "yes|no", "incomplete_part": "不完整的片段，沒有就空字串", '
    '"off_scope": "yes|no", "speculation": "yes|no", "scope_part": "相關片段，沒有就空字串"}')
assert JUDGE_PROMPT.count("off_scope") == 2


class Judge(grounding.Judge):
    def __call__(self, question: str, passages: str, answer: str) -> dict:
        original = grounding.JUDGE_PROMPT
        grounding.JUDGE_PROMPT = JUDGE_PROMPT
        try:
            for _ in range(3):
                out = super().__call__(question, passages, answer)
                if "error" in out or all(out.get(f) in ("yes", "no") for f in ("complete", "off_scope", "speculation")):
                    return out
            return {**out, "error": "missing fields"}
        finally:
            grounding.JUDGE_PROMPT = original


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_lock():
    for p, d in LOCK.items():
        if sha(Path(p)) != d:
            raise SystemExit(f"{p} changed after locking")


def r_hash() -> str:
    return hashlib.sha256("".join(sha(p) for p in R_CODE).encode()).hexdigest()


def run(system: str, cases: list[dict]) -> dict:
    load_groq_env()
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    retriever = build_health_rag_retriever(RAGStore(DEFAULT_RAG_INDEX), e)
    retriever.reranker.load()
    groq = GroqLLMProvider(model=DEFAULT_MODEL, max_tokens=384, require_explicit_finish_reason=True)
    original = executor_module.RAG_SYSTEM_PROMPT
    if system == "P3":
        executor_module.RAG_SYSTEM_PROMPT = P3_PROMPT.read_text(encoding="utf-8")
    executor = AgentExecutor(llm=CompleteTextReplyProvider(groq), rag_retriever=retriever,
                             rag_answer_check=GroundingCheck(groq.sync_client()), rag_answer_rewrite=True)
    judge = Judge()
    rows = {}
    try:
        for c in cases:
            for attempt in range(5):
                try:
                    result = asyncio.run(executor.execute(c["question"], PLAN))
                    break
                except Exception:
                    if attempt == 4:
                        raise
                    time.sleep(10)
            if not result.sources or result.status != "completed" and result.text != CITATION_UNVERIFIED_REPLY:
                rows[c["case_id"]] = {"question": c["question"], "no_evidence": True}
                continue
            passages = build_rag_context(list(result.sources))
            failed = result.text == CITATION_UNVERIFIED_REPLY
            v = judge(c["question"], passages, result.text) if not failed else {
                "unsupported": [], "answers_question": "no", "complete": "yes", "off_scope": "no", "speculation": "no"}
            phrases = [m.group(0) for m in grounding.EFFECT_PHRASES.finditer(result.text) if m.group(0) not in passages]
            rows[c["case_id"]] = {
                "question": c["question"], "sources": [s.chunk.source_id for s in result.sources], "answer": result.text,
                "citation_failed": failed, "judge": v, "unsupported": bool(v.get("unsupported")) or bool(phrases),
                "broken": v.get("complete") == "no", "answers": v.get("answers_question") in ("yes", "partly"),
                "scope": v.get("off_scope") == "yes" or v.get("speculation") == "yes",
                "rewritten": result.rag_check_rewritten}
            time.sleep(1.0)
    finally:
        executor_module.RAG_SYSTEM_PROMPT = original
    return rows


def summary(rows: dict) -> dict:
    a = [r for r in rows.values() if not r.get("no_evidence")]
    return {"n": len(a), "scope": sum(r["scope"] for r in a), "unsupported": sum(r["unsupported"] for r in a),
            "broken": sum(r["broken"] for r in a), "answers": sum(r["answers"] for r in a),
            "citation_failed": sum(r["citation_failed"] for r in a), "rewritten": sum(r["rewritten"] for r in a),
            "judge_errors": [k for k, r in rows.items() if not r.get("no_evidence") and "error" in r["judge"]]}


def show(rows, label):
    for k, r in rows.items():
        if not r.get("no_evidence") and (r["scope"] or r["broken"] or r["unsupported"]):
            j = r["judge"]
            print(f"  {label} {k:6s} {'SCOPE ' if r['scope'] else ''}{'BROKEN ' if r['broken'] else ''}{'UNSUP ' if r['unsupported'] else ''}"
                  f"{r['question']} | {j.get('scope_part', '')[:40]!r} | {[u.get('claim', '')[:30] for u in j.get('unsupported', [])]}")


def dev_cases():
    pos, _, _ = v61_dev_sets()
    return [c for cs in pos.values() for c in cs] + elder_cases()


def phase_dev(system, tag):
    check_lock()
    out = RESULTS / f"rag_relevance_dev_20261026_{tag}.json"
    if out.exists():
        raise SystemExit(f"{out} exists")
    rows = run(system, dev_cases())
    s = summary(rows)
    out.write_text(json.dumps({"run_at": datetime.now().astimezone().isoformat(), "system": system, "tag": tag,
                               "r_hash": r_hash() if system == "R" else None, "summary": s, "rows": rows},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(system, tag, s)
    show(rows, system)
    return 0


def phase_freeze(tags):
    check_lock()
    if CHOICE.exists():
        raise SystemExit("already frozen")
    p, r = (json.loads((RESULTS / f"rag_relevance_dev_20261026_{t}.json").read_text(encoding="utf-8")) for t in tags)
    if p["system"] != "P3" or r["system"] != "R" or r["r_hash"] != r_hash():
        raise SystemExit("need a P3 run and an R run of the current R code")
    ps, rs = p["summary"], r["summary"]
    checks = {"K1": rs["scope"] <= ps["scope"] / 2 or (ps["scope"] <= 4 and rs["scope"] <= 2),
              "K2": rs["unsupported"] <= ps["unsupported"] + 3 and rs["broken"] <= ps["broken"] + 1,
              "K3": rs["answers"] >= ps["answers"] - 3 and rs["citation_failed"] <= ps["citation_failed"],
              "judge_ok": not ps["judge_errors"] and not rs["judge_errors"]}
    choice = {"frozen_at": datetime.now().astimezone().isoformat(), "tags": list(tags), "r_hash": r["r_hash"],
              "r_files": {str(x): sha(x) for x in R_CODE}, "P3": ps, "R": rs, "checks": checks, "feasible": all(checks.values())}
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
    if r_hash() != choice["r_hash"]:
        raise SystemExit("R changed after freezing")
    cases = json.loads(HOLDOUT.read_text(encoding="utf-8"))["questions"]
    rp, rr = run("P3", cases), run("R", cases)
    keep = [c["case_id"] for c in cases if not rp[c["case_id"]].get("no_evidence") and not rr[c["case_id"]].get("no_evidence")]
    sp, sr = summary({k: rp[k] for k in keep}), summary({k: rr[k] for k in keep})
    ok = ((sr["scope"] < sp["scope"] or (sp["scope"] == 0 and sr["scope"] == 0 and sr["unsupported"] <= sp["unsupported"]))
          and sr["unsupported"] <= sp["unsupported"] + 1 and sr["broken"] <= sp["broken"]
          and sr["answers"] >= sp["answers"] - 1 and not sp["judge_errors"] and not sr["judge_errors"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "kept": keep, "P3": sp, "R": sr,
                              "passed": ok, "rows": {"P3": rp, "R": rr}}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    print("P3", sp); print("R", sr)
    show({k: rp[k] for k in keep}, "P3"); show({k: rr[k] for k in keep}, "R")
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "freeze", "confirm"), required=True)
    ap.add_argument("--system", choices=("P3", "R"))
    ap.add_argument("--tag")
    ap.add_argument("--tags", nargs=2)
    a = ap.parse_args()
    if a.phase == "dev":
        raise SystemExit(phase_dev(a.system, a.tag))
    raise SystemExit(phase_freeze(a.tags) if a.phase == "freeze" else phase_confirm())
