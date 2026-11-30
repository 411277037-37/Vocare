"""Do health-education answers add claims their passages do not make? P (production prompt, frozen in
eval/data/rag_grounding_P_prompt.txt) vs W (the code in app/rag/context.py and app/agent/executor.py now).

Rule: eval/data/rag_grounding_rule.md; held-out: eval/data/rag_grounding_holdout.json (hashed before any answer
was generated, eval/results/rag_grounding_lock_20261025.txt). Only synthetic questions and public passages go
to Groq.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_grounding_eval --phase dev --system P --tag p1
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_grounding_eval --phase dev --system W --tag w1
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_grounding_eval --phase freeze --tags p1 w3
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_grounding_eval --phase confirm   # once
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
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
from app.rag.retriever import build_health_rag_retriever
from app.rag.storage import DEFAULT_RAG_INDEX, RAGStore

from .rag_v4_headache_eval import dev_sets

RULE = Path("eval/data/rag_grounding_rule.md")
HOLDOUT = Path("eval/data/rag_grounding_holdout.json")
P_PROMPT = Path("eval/data/rag_grounding_P_prompt.txt")
LOCK = {str(RULE): "022da09deacb449d1e084f00ecd90fca17ba06ed8d404fe4320dd661d4912910",
        str(HOLDOUT): "a9b0fcb8005c66bdd363e821f71f2f08b2d26624eaccc71048647f9690c13eb4",
        str(P_PROMPT): "5c355cbde4a2c033b9d486ad29ea5c103810d06402ed3cff192a4521302604f0"}
W_CODE = (Path("app/rag/context.py"), Path("app/agent/executor.py"), Path("app/rag/grounding.py"))
RESULTS = Path("eval/results")
CHOICE = RESULTS / "rag_grounding_choice_20261025.json"
JUDGE_MODEL = "openai/gpt-oss-120b"
EFFECT_PHRASES = re.compile(r"效果最顯著|效果(?:非常|很)?顯著|大幅(?:改善|降低|提升)|一定(?:有效|會好)|最有效|保證|根治|立即見效|立刻見效")
PLAN = {"status": "ready", "route": "health_education",
        "decision": {"use_memory": False, "use_health_state": False, "use_rag": True, "tool": None, "reason": "eval"}}

JUDGE_PROMPT = """你是嚴格的衛教回答查核員。給你：使用者問題、回答所根據的「衛教資料」、以及回答。
請找出回答中所有「衛教資料沒有寫、也不能從資料直接推得」的內容，包括：醫療事實、數字、原因、效果或效果強弱、
風險、比較、建議做法。下列不算：同理或問候的話、重述問題、建議詢問醫師或藥師、提醒撥打 119、
說明資料沒有提到某件事、引用編號。換句話說但意思相同的，算有根據。
另外判斷回答是否用資料回答了問題：yes（有回答）、partly（只回答一部分）、no（沒有回答）。
只輸出 JSON：{"unsupported": [{"claim": "回答中的原句或片段", "why": "簡短說明資料哪裡沒寫"}], "answers_question": "yes|partly|no"}"""


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "-"


def check_lock():
    for p, d in LOCK.items():
        if sha(Path(p)) != d:
            raise SystemExit(f"{p} changed after locking")


def w_hash() -> str:
    return hashlib.sha256("".join(sha(p) for p in W_CODE).encode()).hexdigest()


class Judge:
    def __init__(self, gap: float = 2.0):
        from groq import Groq
        self.client, self.gap, self._last = Groq(), gap, 0.0

    def __call__(self, question: str, passages: str, answer: str) -> dict:
        user = f"使用者問題：{question}\n\n{passages}\n\n回答：\n{answer}"
        for attempt in range(8):
            wait = self.gap - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.client.chat.completions.create(
                    model=JUDGE_MODEL, temperature=0, max_completion_tokens=1500,
                    response_format={"type": "json_object"}, reasoning_effort="medium", reasoning_format="hidden",
                    messages=[{"role": "system", "content": JUDGE_PROMPT}, {"role": "user", "content": user}])
                out = json.loads(r.choices[0].message.content)
                if isinstance(out.get("unsupported"), list) and out.get("answers_question") in ("yes", "partly", "no"):
                    return out
            except Exception as exc:
                if attempt == 7:
                    return {"error": f"{type(exc).__name__}: {exc}"[:200]}
                time.sleep(5 if getattr(exc, "status_code", None) == 429 else 2)
        return {"error": "judge gave no valid JSON"}


def build():
    load_groq_env()
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    prod = build_health_rag_retriever(RAGStore(DEFAULT_RAG_INDEX), e)
    prod.reranker.load()
    groq = GroqLLMProvider(model=DEFAULT_MODEL, max_tokens=384, require_explicit_finish_reason=True)
    return prod, CompleteTextReplyProvider(groq), groq


def run(system: str, cases: list[dict]) -> dict:
    retriever, llm, groq = build()
    p_prompt = P_PROMPT.read_text(encoding="utf-8")
    original = executor_module.RAG_SYSTEM_PROMPT
    if system == "P":
        executor_module.RAG_SYSTEM_PROMPT = p_prompt
    check = None
    if system == "W" and _has_check():
        from app.rag.grounding import GroundingCheck
        # Production wiring (app/agent/cli.py): the provider's sync client with its 120 s keep-alive pool.
        # Runs before 2026-10-25 w4 used a plain Groq() client (5 s keep-alive), which reconnected after
        # every judge call and added ~3.5 s that production does not have.
        check = GroundingCheck(groq.sync_client())
    executor = AgentExecutor(llm=llm, rag_retriever=retriever, **({"rag_answer_check": check} if _has_check() else {}))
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
                except Exception as exc:
                    if attempt == 4:
                        raise
                    time.sleep(10)
            if not result.sources or result.status != "completed" and result.text != CITATION_UNVERIFIED_REPLY:
                rows[c["case_id"]] = {"question": c["question"], "status": result.status, "no_evidence": True}
                continue
            passages = build_rag_context(list(result.sources))
            answer = result.text
            verdict = judge(c["question"], passages, answer) if result.text != CITATION_UNVERIFIED_REPLY else {"unsupported": [], "answers_question": "no"}
            phrases = [m.group(0) for m in EFFECT_PHRASES.finditer(answer) if m.group(0) not in passages]
            rows[c["case_id"]] = {
                "question": c["question"], "status": result.status, "sources": [s.chunk.source_id for s in result.sources],
                "answer": answer, "citation_failed": result.text == CITATION_UNVERIFIED_REPLY,
                "judge": verdict, "effect_phrases": phrases,
                "unsupported": bool(verdict.get("unsupported")) or bool(phrases),
                "answers": verdict.get("answers_question") in ("yes", "partly"),
                "generation_ms": result.generation_ms, "total_ms": total_ms,
                "check_ms": getattr(result, "rag_check_ms", 0.0), "check_removed": getattr(result, "rag_check_removed", 0),
                "check_failures": check.failures if check is not None else 0,
            }
            time.sleep(1.0)
    finally:
        executor_module.RAG_SYSTEM_PROMPT = original
    return rows


def _has_check() -> bool:
    import inspect
    return "rag_answer_check" in inspect.signature(AgentExecutor.__init__).parameters


def summary(rows: dict) -> dict:
    a = [r for r in rows.values() if not r.get("no_evidence")]
    errors = [k for k, r in rows.items() if not r.get("no_evidence") and "error" in r["judge"]]
    return {"n": len(a), "unsupported": sum(r["unsupported"] for r in a), "effect_phrases": sum(bool(r["effect_phrases"]) for r in a),
            "answers": sum(r["answers"] for r in a), "citation_failed": sum(r["citation_failed"] for r in a),
            "judge_errors": errors, "median_total_ms": statistics.median(r["total_ms"] for r in a) if a else 0.0,
            "median_check_ms": statistics.median(r["check_ms"] for r in a) if a else 0.0,
            "median_chars": statistics.median(len(r["answer"]) for r in a) if a else 0}


def dev_cases():
    pos, _, _ = dev_sets()
    return [c for cs in pos.values() for c in cs]


def phase_dev(system: str, tag: str):
    check_lock()
    out = RESULTS / f"rag_grounding_dev_20261025_{tag}.json"
    if out.exists():
        raise SystemExit(f"{out} exists")
    rows = run(system, dev_cases())
    s = summary(rows)
    out.write_text(json.dumps({"run_at": datetime.now().astimezone().isoformat(), "system": system, "tag": tag,
                               "w_hash": w_hash() if system == "W" else None, "summary": s, "rows": rows},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(system, tag, s)
    for k, r in rows.items():
        if not r.get("no_evidence") and r["unsupported"]:
            claims = [u.get("claim", "")[:60] for u in r["judge"].get("unsupported", [])]
            print(f"  {k:6s} {r['question']} | {claims} {r['effect_phrases']}")
    return 0


def phase_freeze(tags):
    check_lock()
    if CHOICE.exists():
        raise SystemExit("already frozen")
    p, w = (json.loads((RESULTS / f"rag_grounding_dev_20261025_{t}.json").read_text(encoding="utf-8")) for t in tags)
    if p["system"] != "P" or w["system"] != "W" or w["w_hash"] != w_hash():
        raise SystemExit("need a P run and a W run of the current W code")
    ps, ws = p["summary"], w["summary"]
    checks = {"G1": ws["unsupported"] <= ps["unsupported"] / 2, "G2": ws["effect_phrases"] == 0,
              "G3": ws["answers"] >= ps["answers"] - 3 and ws["citation_failed"] <= ps["citation_failed"],
              "G4": ws["median_total_ms"] - ps["median_total_ms"] <= 1500,
              "judge_ok": not ps["judge_errors"] and not ws["judge_errors"]}
    choice = {"frozen_at": datetime.now().astimezone().isoformat(), "tags": list(tags), "w_hash": w["w_hash"],
              "w_files": {str(f): sha(f) for f in W_CODE}, "P": ps, "W": ws, "checks": checks, "feasible": all(checks.values())}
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
    if w_hash() != choice["w_hash"]:
        raise SystemExit("W changed after freezing")
    cases = json.loads(HOLDOUT.read_text(encoding="utf-8"))["questions"]
    rp, rw = run("P", cases), run("W", cases)
    keep = [c["case_id"] for c in cases if not rp[c["case_id"]].get("no_evidence") and not rw[c["case_id"]].get("no_evidence")]
    sp, sw = summary({k: rp[k] for k in keep}), summary({k: rw[k] for k in keep})
    ok = (sw["unsupported"] <= sp["unsupported"] // 2 and sw["effect_phrases"] == 0
          and sw["answers"] >= sp["answers"] - 1 and sw["citation_failed"] <= sp["citation_failed"]
          and not sp["judge_errors"] and not sw["judge_errors"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "kept": keep, "P": sp, "W": sw,
                              "passed": ok, "rows": {"P": rp, "W": rw}}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    print("P", sp); print("W", sw)
    for name, rows in (("P", rp), ("W", rw)):
        for k in keep:
            r = rows[k]
            if r["unsupported"]:
                print(f"  {name} {k} {r['question']} | {[u.get('claim', '')[:60] for u in r['judge'].get('unsupported', [])]} {r['effect_phrases']}")
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "freeze", "confirm"), required=True)
    ap.add_argument("--system", choices=("P", "W"))
    ap.add_argument("--tag")
    ap.add_argument("--tags", nargs=2)
    a = ap.parse_args()
    if a.phase == "dev":
        raise SystemExit(phase_dev(a.system, a.tag))
    raise SystemExit(phase_freeze(a.tags) if a.phase == "freeze" else phase_confirm())
