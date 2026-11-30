"""Health-question rewriting (fallback after no evidence) vs production v4 without it.

Rule: eval/data/rag_rewrite_rule.md; DEV data: eval/data/rag_rewrite_dev.json; held-out:
eval/data/rag_rewrite_holdout.json (all hashed before any rewrite prompt or code existed,
eval/results/rag_rewrite_lock_20261024.txt).

P is the production retriever on the raw question. W is the same retriever reached through
AgentExecutor._retrieve_rag with the rewriter, i.e. the production code path. Only synthetic
questions are sent to Groq.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_rewrite_eval --phase dev --tag r1
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_rewrite_eval --phase freeze --tags r5 r6
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_rewrite_eval --phase confirm   # only after user approval
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import time
from datetime import datetime
from pathlib import Path

from app.agent.executor import AgentExecutor
from app.llm.env import load_groq_env
from app.llm.provider import ConversationHistory, LLMReply
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.reranker import CrossEncoderReranker
from app.rag.retriever import (
    PRODUCTION_RERANKER_DTYPE, PRODUCTION_RERANKER_MAX_LENGTH, build_health_rag_retriever,
)
from app.rag.rewrite import DEFAULT_REWRITE_MODEL, HealthQueryRewriter
from app.rag.storage import RAGStore

from .rag_v2_fix_eval import median, p95
from .rag_v4_headache_eval import dev_sets
from .rag_v5_elder_eval import elder_cases

RULE = Path("eval/data/rag_rewrite_rule.md")
DEV = Path("eval/data/rag_rewrite_dev.json")
HOLDOUT = Path("eval/data/rag_rewrite_holdout.json")
INDEX = Path("data/rag/index/health_education_v4_c220.sqlite3")
LOCK = {str(RULE): "8540aa6f0f544568869e574ca5b86400e3dd5d406a8aecd8296cd02ad1edd72d",
        str(HOLDOUT): "238e0e2964960a541b1cf3c17345396b5a122cdec629bb96695a8fd6f824c03a",
        str(DEV): "6e497d9f25d4028efdcb5a6b381bdb5df4e400447a539326f20b267c3a2ed03d",
        str(INDEX): "5d980663d13e89417e2c6b2d7d0390bd93c3b7088bd62e48c074e5043850ffd3"}
REWRITER_CODE = Path("app/rag/rewrite.py")
RESULTS = Path("eval/results")
CHOICE = RESULTS / "rag_rewrite_choice_20261024.json"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_lock():
    for p, d in LOCK.items():
        if sha(Path(p)) != d:
            raise SystemExit(f"{p} changed after locking")


class PacedClient:
    """Groq client that waits out 429s and records any other failure, so a failed call
    is never silently counted as a rejection."""

    def __init__(self, client, gap: float = 2.2):
        self.client, self.gap, self.errors, self._last = client, gap, [], 0.0
        self.slept = 0.0  # pacing and 429 waits, kept out of the latency numbers
        self.chat = self
        self.completions = self

    def create(self, **kwargs):
        for attempt in range(8):
            wait = self.gap - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
                self.slept += wait
            self._last = time.monotonic()
            try:
                return self.client.chat.completions.create(**kwargs)
            except Exception as exc:
                if getattr(exc, "status_code", None) == 429 and attempt < 7:
                    retry = getattr(getattr(exc, "response", None), "headers", {}).get("retry-after")
                    pause = min(float(retry or 5), 60)
                    time.sleep(pause)
                    self.slept += pause
                    continue
                self.errors.append(f"{type(exc).__name__}: {exc}"[:200])
                raise


class NoLLM:
    async def generate(self, messages):
        raise AssertionError("the final LLM is not part of this evaluation")


def build():
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    rr = CrossEncoderReranker(device="mps", dtype=PRODUCTION_RERANKER_DTYPE, max_length=PRODUCTION_RERANKER_MAX_LENGTH)
    rr.load()
    retriever = build_health_rag_retriever(RAGStore(INDEX), e, use_reranker=True, reranker=rr)
    load_groq_env()
    from groq import Groq
    client = PacedClient(Groq())
    return retriever, client


def history_of(case) -> list[dict[str, str]]:
    turns = []
    for user, assistant in case.get("history", []):
        turns += [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]
    return turns


def key(results):
    return [(r.chunk.chunk_id, round(r.score, 6)) for r in results]


def run_cases(retriever, client, cases):
    """P and W for every case; W goes through the production executor path."""
    rewriter = HealthQueryRewriter(client, model=DEFAULT_REWRITE_MODEL)
    for c in cases[:3]:
        retriever.search(c["question"])
    out = {}
    for c in cases:
        started = time.perf_counter()
        p_results, _ = retriever.search(c["question"])
        p_ms = (time.perf_counter() - started) * 1000
        history = ConversationHistory(system_prompt="eval", turns=history_of(c))
        executor = AgentExecutor(llm=NoLLM(), rag_retriever=retriever, conversation_history=history,
                                 rag_query_rewriter=rewriter)
        errors_before, slept_before = len(client.errors), client.slept
        started = time.perf_counter()
        w_results, _, rewrite = asyncio.run(executor._retrieve_rag(c["question"]))
        # Added time = rewrite call + second search: the whole W path minus the raw search
        # (timed separately just above) and minus this script's own pacing waits.
        added_ms = (time.perf_counter() - started) * 1000 - p_ms - (client.slept - slept_before) * 1000
        out[c["case_id"]] = {
            "question": c["question"], "history": c.get("history", []),
            "p": [r.chunk.source_id for r in p_results], "w": [r.chunk.source_id for r in w_results],
            "p_key": key(p_results), "w_key": key(w_results),
            "rewrite_ran": rewrite is not None, "query": rewrite.query if rewrite else None,
            "rewrite_ms": rewrite.ms - (client.slept - slept_before) * 1000 if rewrite else 0.0,
            "added_ms": added_ms if rewrite else 0.0,
            "error": client.errors[errors_before:] or None,
        }
    return out


def top3(rows, gold):
    return {"p": sum(any(s in gold[k] for s in rows[k]["p"][:3]) for k in gold),
            "w": sum(any(s in gold[k] for s in rows[k]["w"][:3]) for k in gold), "n": len(gold)}


def phase_dev(tag: str):
    check_lock()
    out_path = RESULTS / f"rag_rewrite_dev_20261024_{tag}.json"
    if out_path.exists():
        raise SystemExit(f"{out_path} exists")
    pos, ood, gold = dev_sets()
    dev = json.loads(DEV.read_text(encoding="utf-8"))
    elder = elder_cases()
    eg = {k: v for k, v in dev["elder_gold"].items() if k.startswith("e")}
    no_content = dev["elder_gold"]["no_content"]
    fa, fu = dev["followup_answerable"], dev["followup_unanswerable"]
    cases = ([c for cs in pos.values() for c in cs] + [c for cs in ood.values() for c in cs]
             + [{**c, "case_id": c["case_id"]} for c in elder] + fa + fu)
    retriever, client = build()
    rows = run_cases(retriever, client, cases)
    ood_ids = [c["case_id"] for cs in ood.values() for c in cs] + [c["case_id"] for c in fu]
    unchanged = [k for k, r in rows.items() if r["p"] and r["w_key"] != r["p_key"]]
    elder_top3 = top3(rows, eg)
    fa_top3 = top3(rows, {c["case_id"]: c["gold_source_ids"] for c in fa})
    nc_answered = [k for k in no_content if rows[k]["w"]]
    added = [r["added_ms"] for r in rows.values() if r["rewrite_ran"]]
    ood_rej = {"p": sum(not rows[k]["p"] for k in ood_ids), "w": sum(not rows[k]["w"] for k in ood_ids), "n": len(ood_ids)}
    pos_ids = [c["case_id"] for cs in pos.values() for c in cs]
    pos_top3 = {"p": sum(any(s in gold[k] for s in rows[k]["p"][:3]) for k in pos_ids),
                "w": sum(any(s in gold[k] for s in rows[k]["w"][:3]) for k in pos_ids), "n": len(pos_ids)}
    lat = {"median_ms": median(added) if added else 0.0, "p95_ms": p95(added) if added else 0.0, "n": len(added)}
    errors = [k for k, r in rows.items() if r["error"]]
    checks = {"D1": not unchanged, "D2": ood_rej["w"] >= ood_rej["p"],
              "D3": elder_top3["w"] >= 11 and fa_top3["w"] >= 8 and fa_top3["w"] > fa_top3["p"],
              "D4": len(nc_answered) <= 3,
              "D5": lat["median_ms"] <= 1200 and lat["p95_ms"] <= 2500,
              "no_call_errors": not errors}
    report = {"run_at": datetime.now().astimezone().isoformat(), "tag": tag, "rewriter_sha256": sha(REWRITER_CODE),
              "checks": checks, "passed": all(checks.values()), "dev_answerable_top3": pos_top3,
              "ood_rejected": ood_rej, "ood_answered_by_w": [k for k in ood_ids if rows[k]["w"]],
              "elder_content_top3": elder_top3, "followup_top3": fa_top3, "no_content_answered": nc_answered,
              "latency_added": lat, "unchanged_violations": unchanged, "call_errors": errors, "rows": rows}
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"rewriter {report['rewriter_sha256'][:12]} | rewrite ran on {lat['n']} questions | call errors {errors}")
    print(f"DEV answerable Top-3 P {pos_top3['p']} W {pos_top3['w']} /{pos_top3['n']}")
    print(f"OOD rejected P {ood_rej['p']} W {ood_rej['w']} /{ood_rej['n']}; W answered: {report['ood_answered_by_w']}")
    print(f"elder content misses Top-3 W {elder_top3['w']}/22 | follow-ups Top-3 P {fa_top3['p']} W {fa_top3['w']}/12")
    print(f"no-content elder answered by W: {nc_answered}")
    print(f"added latency median {lat['median_ms']:.0f} ms P95 {lat['p95_ms']:.0f} ms")
    for k, r in rows.items():
        if r["rewrite_ran"]:
            g = (eg.get(k) or next((c["gold_source_ids"] for c in fa if c["case_id"] == k), None)
                 or gold.get(k))
            mark = "OOD" if k in ood_ids or k in no_content else ("HIT" if g and any(s in g for s in r["w"][:3]) else "miss")
            if r["w"] or mark != "OOD":
                print(f"  {k:6s} {mark:4s} {r['question']} -> {r['query']} -> {r['w'][:3]} gold {g}")
    print("checks:", checks, "PASSED:", report["passed"])
    return 0


def phase_freeze(tags):
    """Feasible only when the last two DEV runs used the same rewriter and both passed."""
    check_lock()
    if CHOICE.exists():
        raise SystemExit("already frozen")
    runs = [json.loads((RESULTS / f"rag_rewrite_dev_20261024_{t}.json").read_text(encoding="utf-8")) for t in tags]
    if len(runs) != 2 or len({r["rewriter_sha256"] for r in runs}) != 1:
        raise SystemExit("need two DEV runs of the same rewriter")
    if runs[0]["rewriter_sha256"] != sha(REWRITER_CODE):
        raise SystemExit("rewriter changed after those runs")
    choice = {"frozen_at": datetime.now().astimezone().isoformat(), "rewriter_sha256": runs[0]["rewriter_sha256"],
              "runs": list(tags), "checks": [r["checks"] for r in runs], "feasible": all(r["passed"] for r in runs)}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    print("FEASIBLE:", choice["feasible"], choice["checks"])
    return 0


def phase_confirm():
    check_lock()
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if not choice.get("feasible"):
        raise SystemExit("DEV not feasible: the held-out set must stay unused")
    if choice.get("confirmation"):
        raise SystemExit("confirmation already run")
    if sha(REWRITER_CODE) != choice["rewriter_sha256"]:
        raise SystemExit("rewriter changed after freezing")
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    ca, fa, un = hold["colloquial_answerable"], hold["followup_answerable"], hold["unanswerable"]
    retriever, client = build()
    rows = run_cases(retriever, client, ca + fa + un)
    c3 = top3(rows, {c["case_id"]: c["gold_source_ids"] for c in ca})
    f3 = top3(rows, {c["case_id"]: c["gold_source_ids"] for c in fa})
    rej = {"p": sum(not rows[c["case_id"]]["p"] for c in un), "w": sum(not rows[c["case_id"]]["w"] for c in un), "n": len(un)}
    unchanged = [k for k, r in rows.items() if r["p"] and r["w_key"] != r["p_key"]]
    errors = [k for k, r in rows.items() if r["error"]]
    ok = (c3["w"] >= 6 and c3["w"] > c3["p"] and f3["w"] >= 4 and f3["w"] > f3["p"]
          and rej["w"] >= rej["p"] and not unchanged)
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "colloquial_top3": c3,
                              "followup_top3": f3, "unanswerable_rejected": rej, "unchanged_violations": unchanged,
                              "call_errors": errors, "passed": ok, "rows": rows}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"colloquial Top-3 P {c3['p']} W {c3['w']}/10 | follow-ups Top-3 P {f3['p']} W {f3['w']}/6 | "
          f"unanswerable rejected P {rej['p']} W {rej['w']}/10 | unchanged violations {unchanged} | call errors {errors}")
    for k, r in rows.items():
        print(f"  {k:5s} {r['question']} -> {r['query']} -> P {r['p'][:3]} W {r['w'][:3]}")
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "freeze", "confirm"), required=True)
    ap.add_argument("--tag")
    ap.add_argument("--tags", nargs=2)
    a = ap.parse_args()
    if a.phase == "dev":
        if not a.tag:
            raise SystemExit("--tag is required for dev")
        raise SystemExit(phase_dev(a.tag))
    raise SystemExit(phase_freeze(a.tags) if a.phase == "freeze" else phase_confirm())
