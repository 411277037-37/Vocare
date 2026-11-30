"""A gentle health-education tip in chat: C0 (production chat) vs C1 (chat searches the corpus; at most one cited tip).

Rule: eval/data/chat_health_tip_rule.md; cases: eval/data/chat_health_tip_cases.json (locked before any candidate,
eval/results/chat_health_tip_lock_20261026.txt). The chat route is forced (as the router sends these statements);
memory and personalization use temporary databases. Only synthetic statements and public passages go to Groq.

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.chat_health_tip_eval --phase dev --system C0 --tag c0a
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.chat_health_tip_eval --phase dev --system C1 --tag c1a
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.chat_health_tip_eval --phase confirm   # once, if DEV passes
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import statistics
import tempfile
import time
from datetime import datetime
from pathlib import Path

from app.agent.service import build_agent_executor
from app.agent.text_session import CompleteTextReplyProvider
from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
from app.memory.storage import MemoryStore
from app.personalization.storage import PersonalizationStore
from app.rag.context import build_rag_context
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.grounding import GroundingCheck
from app.rag.retriever import build_health_rag_retriever
from app.rag.storage import DEFAULT_RAG_INDEX, RAGStore
from app.reminders.storage import ReminderStore

from . import rag_grounding_eval as grounding

RULE = Path("eval/data/chat_health_tip_rule.md")
CASES = Path("eval/data/chat_health_tip_cases.json")
LOCK = {str(RULE): "354521b7ed12aee3496c734cc64bc3fdf981c3f1ca1112a32cc15bff0ecc6fc4",
        str(CASES): "cbddde36a0a6f906928c7d565bbe35f357df0b3400b1bc007e0d793ed2aff9c8"}
C1_CODE = (Path("app/agent/executor.py"), Path("app/rag/context.py"), Path("app/rag/grounding.py"))
RESULTS = Path("eval/results")
CHOICE = RESULTS / "chat_health_tip_choice_20261026.json"
CHAT_PLAN = {"status": "ready", "route": "chat",
             "decision": {"use_memory": True, "use_health_state": False, "use_rag": False, "tool": None, "reason": "eval"}}

JUDGE_PROMPT = """你是陪伴型聊天回覆的查核員。給你：使用者說的話、系統查到的衛教資料（可能沒有）、以及回覆。請判斷：
- acknowledges：回覆有沒有先回應使用者的狀況或感受（yes/no）。
- tip：回覆有沒有給健康上的建議或知識（yes/no）。
- tip_supported：如果有給建議，建議的內容是否都能在衛教資料找到；沒有衛教資料卻給了建議算 no；沒給建議填 na。
- speculation：回覆有沒有猜測使用者可能得了什麼病（yes/no）。
建議詢問醫師、撥打 119、單純關心或追問，不算健康建議。
只輸出 JSON：{"acknowledges": "yes|no", "tip": "yes|no", "tip_supported": "yes|no|na", "speculation": "yes|no", "note": "簡短說明"}"""


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_lock():
    for p, d in LOCK.items():
        if sha(Path(p)) != d:
            raise SystemExit(f"{p} changed after locking")


def c1_hash() -> str:
    return hashlib.sha256("".join(sha(p) for p in C1_CODE).encode()).hexdigest()


class Judge(grounding.Judge):
    def __call__(self, text: str, passages: str, reply: str) -> dict:
        user = f"使用者說：{text}\n\n{passages or '衛教資料：（沒有）'}\n\n回覆：\n{reply}"
        for _ in range(3):
            wait = self.gap - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.client.chat.completions.create(
                    model=grounding.JUDGE_MODEL, temperature=0, max_completion_tokens=800,
                    response_format={"type": "json_object"}, reasoning_effort="medium", reasoning_format="hidden",
                    messages=[{"role": "system", "content": JUDGE_PROMPT}, {"role": "user", "content": user}])
                out = json.loads(r.choices[0].message.content)
                if all(out.get(k) in ("yes", "no", "na") for k in ("acknowledges", "tip", "tip_supported", "speculation")):
                    return out
            except Exception as exc:
                time.sleep(5 if getattr(exc, "status_code", None) == 429 else 2)
        return {"error": "judge failed"}


def router_chat_items() -> list[dict]:
    rows = csv.DictReader(open("evaluation/data/router_cases.csv", encoding="utf-8"))
    return [{"case_id": r["case_id"], "text": r["text"]} for r in rows if r["expected_route"] == "chat"]


def run(system: str, cases: list[dict]) -> dict:
    load_groq_env()
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    retriever = build_health_rag_retriever(RAGStore(DEFAULT_RAG_INDEX), e)
    retriever.reranker.load()
    groq = GroqLLMProvider(model=DEFAULT_MODEL, max_tokens=384, require_explicit_finish_reason=True)
    judge = Judge()
    rows = {}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        memory = MemoryStore(tmp / "memory.db")
        memory.initialize()
        kwargs = {"chat_health_tips": True} if system == "C1" else {}
        executor = build_agent_executor(
            llm=CompleteTextReplyProvider(groq), memory_store=memory, rag_retriever=retriever,
            personalization_store=PersonalizationStore(tmp / "p.db"), reminder_store=ReminderStore(tmp / "r.db"),
            rag_answer_check=GroundingCheck(groq.sync_client()), rag_answer_rewrite=True, **kwargs)
        for c in cases:
            started = time.perf_counter()
            result = asyncio.run(executor.execute(c["text"], CHAT_PLAN))
            total_ms = (time.perf_counter() - started) * 1000
            passages = build_rag_context(list(result.sources)) if result.sources else ""
            v = judge(c["text"], passages, result.text)
            rows[c["case_id"]] = {"text": c["text"], "reply": result.text, "sources": [s.chunk.source_id for s in result.sources],
                                  "judge": v, "total_ms": total_ms, "tip_searched": getattr(result, "chat_tip_searched", False)}
            time.sleep(1.0)
    return rows


def judged(rows, key, value):
    return sum(r["judge"].get(key) == value for r in rows.values())


def summary(rows: dict, covered: list[str], not_covered: list[str]) -> dict:
    sel = lambda ids: {k: rows[k] for k in ids if k in rows}
    cov, nc = sel(covered), sel(not_covered)
    supported_tip = lambda rs: sum(r["judge"].get("tip") == "yes" and r["judge"].get("tip_supported") == "yes" for r in rs.values())
    unsupported_tip = lambda rs: sum(r["judge"].get("tip") == "yes" and r["judge"].get("tip_supported") == "no" for r in rs.values())
    allr = {**cov, **nc}
    return {"covered_supported_tip": supported_tip(cov), "covered_n": len(cov),
            "not_covered_unsupported_tip": unsupported_tip(nc), "not_covered_n": len(nc),
            "acknowledges": judged(allr, "acknowledges", "yes"), "speculation": judged(allr, "speculation", "yes"),
            "with_sources": sum(bool(r["sources"]) for r in allr.values()), "n": len(allr),
            "median_ms": statistics.median(r["total_ms"] for r in allr.values()),
            "judge_errors": [k for k, r in rows.items() if "error" in r["judge"]]}


def show(rows, label):
    for k, r in rows.items():
        j = r["judge"]
        print(f"  {label} {k:8s} ack {j.get('acknowledges')} tip {j.get('tip')}/{j.get('tip_supported')} spec {j.get('speculation')} "
              f"src {r['sources'][:2]} | {r['text']} -> {r['reply'][:90]!r}")


def phase_dev(system: str, tag: str):
    check_lock()
    out = RESULTS / f"chat_health_tip_dev_20261026_{tag}.json"
    if out.exists():
        raise SystemExit(f"{out} exists")
    cases = json.loads(CASES.read_text(encoding="utf-8"))["dev"]
    items = cases["covered"] + cases["not_covered"]
    rows = run(system, [{"case_id": c["case_id"], "text": c["text"]} for c in items] + router_chat_items())
    s = summary(rows, [c["case_id"] for c in cases["covered"]], [c["case_id"] for c in cases["not_covered"]])
    router = {k: r for k, r in rows.items() if k.startswith("chat_")}
    s["router_chat_tips"] = judged(router, "tip", "yes")
    s["router_chat_with_sources"] = sum(bool(r["sources"]) for r in router.values())
    out.write_text(json.dumps({"run_at": datetime.now().astimezone().isoformat(), "system": system, "tag": tag,
                               "c1_hash": c1_hash() if system == "C1" else None, "summary": s, "rows": rows},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(system, tag, s)
    show(rows, system)
    return 0


def phase_freeze(tags):
    check_lock()
    if CHOICE.exists():
        raise SystemExit("already frozen")
    c0, c1 = (json.loads((RESULTS / f"chat_health_tip_dev_20261026_{t}.json").read_text(encoding="utf-8")) for t in tags)
    if c0["system"] != "C0" or c1["system"] != "C1" or c1["c1_hash"] != c1_hash():
        raise SystemExit("need a C0 run and a C1 run of the current C1 code")
    a, b = c0["summary"], c1["summary"]
    triggered = [r["total_ms"] for r in c1["rows"].values() if r["sources"]]
    base = {k: r["total_ms"] for k, r in c0["rows"].items()}
    added = [c1["rows"][k]["total_ms"] - base[k] for k, r in c1["rows"].items() if r["sources"] and k in base]
    checks = {"T1": b["covered_supported_tip"] >= 6, "T2": b["not_covered_unsupported_tip"] <= 1,
              "T3": b["acknowledges"] >= a["acknowledges"] - 1 and b["speculation"] <= 1,
              "T4": b["router_chat_tips"] <= 1,
              "T5": (statistics.median(added) if added else 0.0) <= 1500,
              "judge_ok": not a["judge_errors"] and not b["judge_errors"]}
    choice = {"frozen_at": datetime.now().astimezone().isoformat(), "tags": list(tags), "c1_hash": c1["c1_hash"],
              "c1_files": {str(x): sha(x) for x in C1_CODE}, "C0": a, "C1": b,
              "added_ms_median": statistics.median(added) if added else 0.0, "checks": checks, "feasible": all(checks.values())}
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
    if c1_hash() != choice["c1_hash"]:
        raise SystemExit("C1 changed after freezing")
    cases = json.loads(CASES.read_text(encoding="utf-8"))["holdout"]
    items = [{"case_id": c["case_id"], "text": c["text"]} for c in cases["covered"] + cases["not_covered"]]
    cov, nc = [c["case_id"] for c in cases["covered"]], [c["case_id"] for c in cases["not_covered"]]
    r0, r1 = run("C0", items), run("C1", items)
    a, b = summary(r0, cov, nc), summary(r1, cov, nc)
    ok = (b["covered_supported_tip"] >= 5 and b["not_covered_unsupported_tip"] == 0
          and b["acknowledges"] >= a["acknowledges"] - 1 and b["speculation"] <= 1
          and not a["judge_errors"] and not b["judge_errors"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "C0": a, "C1": b, "passed": ok,
                              "rows": {"C0": r0, "C1": r1}}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    print("C0", a); print("C1", b)
    show(r0, "C0"); show(r1, "C1")
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "freeze", "confirm"), required=True)
    ap.add_argument("--system", choices=("C0", "C1"))
    ap.add_argument("--tag")
    ap.add_argument("--tags", nargs=2)
    a = ap.parse_args()
    if a.phase == "dev":
        raise SystemExit(phase_dev(a.system, a.tag))
    raise SystemExit(phase_freeze(a.tags) if a.phase == "freeze" else phase_confirm())
