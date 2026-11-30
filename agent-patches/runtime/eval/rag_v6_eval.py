"""Corpus v6 (v4.3 + 14 pages for the elder-question gaps) vs production v4.3 (P).

Rule: eval/data/rag_v6_rule.md; elder gold: eval/data/rag_v6_elder_gold.json; held-out:
eval/data/rag_v6_holdout.json (all hashed before any v6 document existed, eval/results/rag_v6_lock_20261025.txt).

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v6_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v6_eval --phase confirm   # once, only if DEV passed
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
from .rag_v5_elder_eval import elder_cases

RULE = Path("eval/data/rag_v6_rule.md")
ELDER_GOLD = Path("eval/data/rag_v6_elder_gold.json")
HOLDOUT = Path("eval/data/rag_v6_holdout.json")
P_INDEX = Path("data/rag/index/health_education_v4_3_c220.sqlite3")
V6_INDEX = Path("data/rag/index/health_education_v6_c220.sqlite3")
LOCK = {str(RULE): "a30315abf5832c04687fb36d2486fa2c50dceb1cedcd0b561de5d3b1d8051468",
        str(ELDER_GOLD): "c7aea9e084c5ba3ab1d72dd7bcc870221cc0223a029985dccb3411a130ac4650",
        str(HOLDOUT): "197346c8bf4b3ab2c8e059b5fc074966d1a4b5dc766a26ff9538283b94f9af3d",
        str(P_INDEX): "5600c30d5ef43e7c1c38d63fbaa65f2f5e94ebc367b1a6d597739d55de52af41"}
CHOICE = Path("eval/results/rag_v6_choice_20261025.json")
# Fixed in the rule by document content.
RELABEL_TO_ANSWERABLE = {"no15": ["428"]}
GOLD_EXPANSION = {"w09": ["740", "1162"], "rag_01": ["740", "mohw-73952", "1162"], "nv16": ["740", "mohw-73952", "1162"],
                  "h06": ["693", "1162", "1038"], "nv07": ["693", "1162", "1038", "3411"], "h07": ["693"],
                  "rag_17": ["590"], "h19": ["590"], "nv04": ["919"], "w18": ["919"], "nv03": ["919"], "v12": ["590"]}


def check_lock():
    for p, d in LOCK.items():
        if hashlib.sha256(Path(p).read_bytes()).hexdigest() != d:
            raise SystemExit(f"{p} changed after locking")


def dev_sets():
    pos, ood, gold = v4_dev_sets()
    moved = []
    for name in ood:
        keep = []
        for c in ood[name]:
            if c["case_id"] in RELABEL_TO_ANSWERABLE:
                moved.append({**c, "gold_source_ids": RELABEL_TO_ANSWERABLE[c["case_id"]]})
            else:
                keep.append(c)
        ood[name] = keep
    pos["relabeled"] = moved
    for c in moved:
        gold[c["case_id"]] = c["gold_source_ids"]
    for k, extra in GOLD_EXPANSION.items():
        gold[k] = gold[k] + extra
    return pos, ood, gold


def build():
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    rr = CrossEncoderReranker(device="mps", dtype=PRODUCTION_RERANKER_DTYPE, max_length=PRODUCTION_RERANKER_MAX_LENGTH)
    rr.load()
    mk = lambda index: build_health_rag_retriever(RAGStore(index), e, use_reranker=True, reranker=rr)
    return {"A": RAGRetriever(RAGStore(V2), e), "P": mk(P_INDEX), "V6": mk(V6_INDEX)}


def elder_scores(res, cases, gold):
    with_gold = [c for c in cases if gold[c["case_id"]]]
    without = [c for c in cases if not gold[c["case_id"]]]
    hits = {c["case_id"] for c in with_gold if any(r.chunk.source_id in gold[c["case_id"]] for r in res[c["case_id"]][:3])}
    return {"top3": len(hits), "n": len(with_gold), "hits": sorted(hits),
            "no_gold_answered": sorted(c["case_id"] for c in without if res[c["case_id"]]), "no_gold_n": len(without),
            "top_sources": {c["case_id"]: [r.chunk.source_id for r in res[c["case_id"]]][:3] for c in cases}}


def phase_dev():
    check_lock()
    if CHOICE.exists():
        raise SystemExit("DEV result already recorded")
    pos, ood, gold = dev_sets()
    cases = [c for cs in pos.values() for c in cs] + [c for cs in ood.values() for c in cs]
    elder = elder_cases()
    egold = json.loads(ELDER_GOLD.read_text(encoding="utf-8"))["gold"]
    rets = build()
    res, times, eres = {}, {}, {}
    for name, ret in rets.items():
        res[name], times[name] = run(ret, cases)
        if name != "A":
            eres[name], _ = run(ret, elder)
    lat = {k: {"median_ms": median(v), "p95_ms": p95(v)} for k, v in times.items()}
    P, V = summarize(res["P"], pos, ood, gold), summarize(res["V6"], pos, ood, gold)
    EP, EV = elder_scores(eres["P"], elder, egold), elder_scores(eres["V6"], elder, egold)
    pt, vt = P["answerable_total"], V["answerable_total"]
    checks = {"D1": vt["top1"] >= pt["top1"] and vt["top3"] >= pt["top3"] and vt["no_result"] <= pt["no_result"],
              "D2": V["ood_rejected_total"] >= P["ood_rejected_total"],
              "D3": lat["V6"]["median_ms"] - lat["A"]["median_ms"] <= 150 and lat["V6"]["p95_ms"] <= 300,
              "E1": EV["top3"] >= EP["top3"] + 8 and set(EP["hits"]) <= set(EV["hits"]),
              "E2": len(EV["no_gold_answered"]) <= len(EP["no_gold_answered"])}
    changes = {k: (P[s]["ranks"][k], V[s]["ranks"][k]) for s in pos for k in P[s]["ranks"] if P[s]["ranks"][k] != V[s]["ranks"][k]}
    ood_ids = [c["case_id"] for cs in ood.values() for c in cs]
    out = {"locked_at": datetime.now().astimezone().isoformat(), "checks": checks, "feasible": all(checks.values()),
           "latency": lat, "P": P, "V6": V, "elder": {"P": EP, "V6": EV}, "rank_changes": changes,
           "ood_passing": {"P": [k for k in ood_ids if res["P"][k]], "V6": [k for k in ood_ids if res["V6"][k]]}}
    CHOICE.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, m in (("P (v4.3)", P), ("V6", V)):
        t = m["answerable_total"]
        print(f"{name:9s} Top-1 {t['top1']} Top-3 {t['top3']} /{t['n']} MRR {t['mrr']:.4f} no-result {t['no_result']} | OOD rejected {m['ood_rejected_total']}/{m['ood_n']}")
    print(f"elder Top-3: P {EP['top3']}/{EP['n']} -> V6 {EV['top3']}/{EV['n']}; lost {sorted(set(EP['hits']) - set(EV['hits']))}; "
          f"no-gold answered P {EP['no_gold_answered']} V6 {EV['no_gold_answered']}")
    for k, v in lat.items():
        print(f"latency {k}: median {v['median_ms']:.1f} P95 {v['p95_ms']:.1f}")
    print("rank changes:", changes)
    print("OOD passing:", out["ood_passing"])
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
    for name in ("P", "V6"):
        res, _ = run(rets[name], new + reg + ood)
        out[name] = {"new": score_pos(res, new), "regression": score_pos(res, reg), "ood_rejected": rejected(res, ood),
                     "ood_passing": [c["case_id"] for c in ood if res[c["case_id"]]],
                     "top_sources": {c["case_id"]: [r.chunk.source_id for r in res[c["case_id"]]][:3] for c in new + reg + ood}}
    P, V = out["P"], out["V6"]
    ok = (V["new"]["top3"] >= 7 and V["new"]["top3"] > P["new"]["top3"]
          and V["regression"]["top3"] >= P["regression"]["top3"] and V["regression"]["no_result"] <= P["regression"]["no_result"]
          and V["ood_rejected"] >= P["ood_rejected"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), **out, "passed": ok}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in out.items():
        print(f"{name}: new Top-3 {d['new']['top3']}/10 no-result {d['new']['no_result']} | regression Top-3 {d['regression']['top3']}/6 "
              f"no-result {d['regression']['no_result']} | OOD rejected {d['ood_rejected']}/10 passing {d['ood_passing']}")
        print("   ", d["top_sources"])
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
