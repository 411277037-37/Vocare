"""Corpus v4.3 (v4.2 + 1687, 1648, mohw-19209; 702 deletions) vs production v4.2 (P).

Rule: eval/data/rag_v4_3_fix_rule.md; held-out: eval/data/rag_v4_3_holdout.json (both hashed before the
documents were added, eval/results/rag_v4_3_lock_20261025.txt).

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v4_3_fix_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v4_3_fix_eval --phase confirm   # once, only if DEV passed
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.reranker import CrossEncoderReranker
from app.rag.retriever import (
    PRODUCTION_RERANKER_DTYPE, PRODUCTION_RERANKER_MAX_LENGTH, RAGRetriever, build_health_rag_retriever,
)
from app.rag.storage import RAGStore

from .rag_v2_fix_eval import V2, median, p95
from .rag_v2_rerank_eval import rejected, score_pos
from .rag_v3_cold_eval import run
from .rag_v4_headache_eval import dev_sets as v4_dev_sets, summarize

RULE = Path("eval/data/rag_v4_3_fix_rule.md")
HOLDOUT = Path("eval/data/rag_v4_3_holdout.json")
P_INDEX = Path("data/rag/index/health_education_v4_2_c220.sqlite3")
V43_INDEX = Path("data/rag/index/health_education_v4_3_c220.sqlite3")
LOCK = {str(RULE): "a86efaa6692efc1b928b5140d9e9fa952849b1c0c6e738f66a2cd62a98fdebab",
        str(HOLDOUT): "886a529e756126694ddb80afbc6cf27f6ee7d9ba9c5b6085599cd9ab54d9a40d",
        str(P_INDEX): "f8d51c33adba0ca95de12d8a8f68e8f7622cf844be64e8a1f2802b7d79e70142"}
CHOICE = Path("eval/results/rag_v4_3_fix_choice_20261025.json")
# Fixed in the rule by document content (no retrieval was run).
GOLD_EXPANSION = {"v14": ["1648"], "h15": ["1648"], "rag_18": ["1687"]}
DECLARED_TO_CHANGE = {"h02"}  # asked for 702's deleted salt amount


def check_lock():
    for p, d in LOCK.items():
        if hashlib.sha256(Path(p).read_bytes()).hexdigest() != d:
            raise SystemExit(f"{p} changed after locking")


def build():
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    rr = CrossEncoderReranker(device="mps", dtype=PRODUCTION_RERANKER_DTYPE, max_length=PRODUCTION_RERANKER_MAX_LENGTH)
    rr.load()
    mk = lambda index: build_health_rag_retriever(RAGStore(index), e, use_reranker=True, reranker=rr)
    return {"A": RAGRetriever(RAGStore(V2), e), "P": mk(P_INDEX), "V43": mk(V43_INDEX)}


def dev_sets():
    pos, ood, gold = v4_dev_sets()
    for k, extra in GOLD_EXPANSION.items():
        gold[k] = gold[k] + extra
    return pos, ood, gold


def totals_without(summary, pos, gold, drop):
    ranks = {k: r for s in pos for k, r in summary[s]["ranks"].items() if k not in drop}
    return {"top1": sum(r == 1 for r in ranks.values()), "top3": sum(r is not None and r <= 3 for r in ranks.values()),
            "n": len(ranks)}


def phase_dev():
    check_lock()
    if CHOICE.exists():
        raise SystemExit("DEV result already recorded")
    pos, ood, gold = dev_sets()
    cases = [c for cs in pos.values() for c in cs] + [c for cs in ood.values() for c in cs]
    rets = build()
    res, times = {}, {}
    for name, ret in rets.items():
        res[name], times[name] = run(ret, cases)
    lat = {k: {"median_ms": median(v), "p95_ms": p95(v)} for k, v in times.items()}
    P, V = summarize(res["P"], pos, ood, gold), summarize(res["V43"], pos, ood, gold)
    pt, vt = totals_without(P, pos, gold, DECLARED_TO_CHANGE), totals_without(V, pos, gold, DECLARED_TO_CHANGE)
    no_res = lambda r: sum(not r[c["case_id"]] for cs in pos.values() for c in cs if c["case_id"] not in DECLARED_TO_CHANGE)
    checks = {"D1": vt["top1"] >= pt["top1"] and vt["top3"] >= pt["top3"] and no_res(res["V43"]) <= no_res(res["P"]),
              "D2": V["ood_rejected_total"] >= P["ood_rejected_total"],
              "D3": lat["V43"]["median_ms"] - lat["A"]["median_ms"] <= 150 and lat["V43"]["p95_ms"] <= 300}
    changes = {k: (P[s]["ranks"][k], V[s]["ranks"][k]) for s in pos for k in P[s]["ranks"] if P[s]["ranks"][k] != V[s]["ranks"][k]}
    ood_ids = [c["case_id"] for cs in ood.values() for c in cs]
    out = {"locked_at": datetime.now().astimezone().isoformat(), "checks": checks, "feasible": all(checks.values()),
           "latency": lat, "P": P, "V43": V, "totals_without_declared": {"P": pt, "V43": vt},
           "rank_changes": changes, "declared": {k: changes.get(k) for k in DECLARED_TO_CHANGE},
           "ood_passing": {"P": [k for k in ood_ids if res["P"][k]], "V43": [k for k in ood_ids if res["V43"][k]]},
           "new_doc_top1": sorted(k for k in res["V43"] if res["V43"][k] and res["V43"][k][0].chunk.source_id in {"1687", "1648", "mohw-19209"})}
    CHOICE.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, m in (("P (v4.2)", P), ("V43", V)):
        t = m["answerable_total"]
        print(f"{name:9s} Top-1 {t['top1']} Top-3 {t['top3']} MRR {t['mrr']:.4f} no-result {t['no_result']} | OOD rejected {m['ood_rejected_total']}/79")
    print("without declared:", out["totals_without_declared"])
    for k, v in lat.items():
        print(f"latency {k}: median {v['median_ms']:.1f} P95 {v['p95_ms']:.1f}")
    print("rank changes P -> V43:", changes)
    print("OOD passing:", out["ood_passing"])
    print("queries with a new document at top-1:", out["new_doc_top1"])
    print("checks:", checks, "FEASIBLE:", out["feasible"])
    return 0


def phase_confirm():
    check_lock()
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if not choice.get("feasible"):
        raise SystemExit("DEV not feasible: the held-out set must stay unused")
    if choice.get("confirmation"):
        raise SystemExit("confirmation already run")
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    new, reg, ood = hold["new_answerable"], hold["regression_answerable"], hold["unanswerable"]
    rets = build()
    out = {}
    for name in ("P", "V43"):
        res, _ = run(rets[name], new + reg + ood)
        out[name] = {"new": score_pos(res, new), "regression": score_pos(res, reg), "ood_rejected": rejected(res, ood),
                     "ood_passing": [c["case_id"] for c in ood if res[c["case_id"]]],
                     "top_sources": {c["case_id"]: [r.chunk.source_id for r in res[c["case_id"]]][:3] for c in new + reg + ood}}
    P, V = out["P"], out["V43"]
    ok = (V["new"]["top3"] >= 6 and V["new"]["top3"] > P["new"]["top3"]
          and V["regression"]["top3"] >= P["regression"]["top3"] and V["regression"]["no_result"] <= P["regression"]["no_result"]
          and V["ood_rejected"] >= P["ood_rejected"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), **out, "passed": ok}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in out.items():
        print(f"{name}: new Top-1 {d['new']['top1']}/8 Top-3 {d['new']['top3']}/8 no-result {d['new']['no_result']} | "
              f"regression Top-1 {d['regression']['top1']}/6 Top-3 {d['regression']['top3']}/6 no-result {d['regression']['no_result']} | "
              f"OOD rejected {d['ood_rejected']}/10 passing {d['ood_passing']}")
        print("   ", d["top_sources"])
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
