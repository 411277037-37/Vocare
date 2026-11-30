"""Corpus v4 (v3 + 1646, 757, 3627: headache, stroke warning signs, heat illness) vs production R.

Rule: eval/data/rag_v4_headache_rule.md; held-out: eval/data/rag_v4_headache_holdout.json
(both hashed before the documents were added, eval/results/rag_v4_headache_lock_20261023.txt).
Same DEV sets, pipeline and checks as eval/rag_v3_cold_eval.py.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v4_headache_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v4_headache_eval --phase confirm   # only after user approval
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.reranker import CrossEncoderReranker
from app.rag.retriever import RAGRetriever, RerankedRAGRetriever
from app.rag.storage import RAGStore

from .rag_v2_fix_eval import V2, median, p95
from .rag_v2_rerank_eval import rejected, score_pos
from .rag_v3_cold_eval import dev_sets as v3_dev_sets, run

RULE = Path("eval/data/rag_v4_headache_rule.md")
HOLDOUT = Path("eval/data/rag_v4_headache_holdout.json")
R_INDEX = Path("data/rag/index/health_education_v2_c220.sqlite3")
V4_INDEX = Path("data/rag/index/health_education_v4_c220.sqlite3")
LOCK = {str(RULE): "beef3da73546ae3cd2d5f47d84079ae2b60cd1f18970ada48076fc08fe7cfd1c",
        str(HOLDOUT): "6b6b62537ffb0809f819db7f01614fe30a80a48be9dd9ab64736a170f19ab089",
        str(R_INDEX): "53ba91807af17ccf1686ee19820492953029a9eb55af5af77208e297d4a49a25",
        str(V4_INDEX): "5d980663d13e89417e2c6b2d7d0390bd93c3b7088bd62e48c074e5043850ffd3"}
CHOICE = Path("eval/results/rag_v4_headache_choice_20261023.json")
POOL, T_R = 8, -1.8
NEW_DOCS = {"1646", "757", "3627"}
# Fixed in the rule, by document content (no retrieval was run). v14/h15 keep the v3 cold expansion.
V4_GOLD_EXPANSION = {"rag_18": "1646", "nv17": "3627", "nv18": "3627", "nv20": "3627",
                     "h14": "3627", "w22": "3627", "w23": "3627"}


def check_lock():
    for p, d in LOCK.items():
        if hashlib.sha256(Path(p).read_bytes()).hexdigest() != d:
            raise SystemExit(f"{p} changed after locking")


def build():
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    rr = CrossEncoderReranker(device="mps", dtype="float16", max_length=256)
    rr.load()
    mk = lambda index: RerankedRAGRetriever(RAGRetriever(RAGStore(index), e), rr,
                                            candidate_pool=POOL, min_reranker_score=T_R)
    return {"A": RAGRetriever(RAGStore(V2), e), "R": mk(R_INDEX), "V4": mk(V4_INDEX)}


def dev_sets():
    pos, ood, gold = v3_dev_sets()  # includes the v3 cold expansion (v14, h15)
    for k, extra in V4_GOLD_EXPANSION.items():
        gold[k] = gold[k] + [extra]
    return pos, ood, gold


def summarize(res, pos, ood, gold):
    out, tot = {}, {"top1": 0, "top3": 0, "no_result": 0, "mrr_sum": 0.0, "n": 0}
    for name, cs in pos.items():
        s = score_pos(res, cs, gold)
        out[name] = {k: s[k] for k in ("top1", "top3", "mrr", "no_result", "ranks")}
        for k in ("top1", "top3", "no_result"):
            tot[k] += s[k]
        tot["mrr_sum"] += s["mrr"] * len(cs)
        tot["n"] += len(cs)
    tot["mrr"] = tot.pop("mrr_sum") / tot["n"]
    out["answerable_total"] = tot
    out["ood"] = {name: rejected(res, cs) for name, cs in ood.items()}
    out["ood_rejected_total"] = sum(out["ood"].values())
    out["ood_n"] = sum(len(cs) for cs in ood.values())
    return out


def phase_dev():
    check_lock()
    if CHOICE.exists():
        raise SystemExit("DEV result already locked")
    pos, ood, gold = dev_sets()
    allc = [c for cs in pos.values() for c in cs] + [c for cs in ood.values() for c in cs]
    rets = build()
    res, times = {}, {}
    for name, ret in rets.items():
        res[name], times[name] = run(ret, allc)
    lat = {k: {"median_ms": median(v), "p95_ms": p95(v)} for k, v in times.items()}
    R, V = summarize(res["R"], pos, ood, gold), summarize(res["V4"], pos, ood, gold)
    rt, vt = R["answerable_total"], V["answerable_total"]
    checks = {"D1": vt["top1"] >= rt["top1"] and vt["top3"] >= rt["top3"] and vt["no_result"] <= rt["no_result"],
              "D2": V["ood_rejected_total"] >= R["ood_rejected_total"],
              "D3": lat["V4"]["median_ms"] - lat["A"]["median_ms"] <= 150 and lat["V4"]["p95_ms"] <= 300,
              "D4": vt["top3"] > rt["top3"] or vt["no_result"] < rt["no_result"]}
    changed = [(k, R[s]["ranks"][k], V[s]["ranks"][k]) for s in pos for k in R[s]["ranks"] if R[s]["ranks"][k] != V[s]["ranks"][k]]
    ood_ids = {c["case_id"] for cs in ood.values() for c in cs}
    new_top1 = sorted(k for k in res["V4"] if res["V4"][k] and res["V4"][k][0].chunk.source_id in NEW_DOCS)
    out = {"locked_at": datetime.now().astimezone().isoformat(), "latency": lat, "R": R, "V4": V, "checks": checks,
           "feasible": all(checks.values()), "rank_changes": changed,
           "ood_passing": {"R": sorted(k for k in ood_ids if res["R"][k]), "V4": sorted(k for k in ood_ids if res["V4"][k])},
           "queries_with_new_doc_top1": new_top1}
    CHOICE.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, m in (("R (production)", R), ("V4", V)):
        t = m["answerable_total"]
        print(f"{name:15s} answerable({t['n']}) Top-1 {t['top1']} Top-3 {t['top3']} MRR {t['mrr']:.4f} no-result {t['no_result']} | "
              f"OOD rejected {m['ood_rejected_total']}/{m['ood_n']} {m['ood']}")
    for k, v in lat.items():
        print(f"latency {k}: median {v['median_ms']:.1f} P95 {v['p95_ms']:.1f}")
    print("rank changes R -> V4:", changed)
    print("OOD passing:", out["ood_passing"])
    print("queries with a new document at top-1:", new_top1)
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
    head, reg, ood = hold["headache_answerable"], hold["regression_answerable"], hold["unanswerable"]
    rets = build()
    out = {}
    for name in ("R", "V4"):
        res, _ = run(rets[name], head + reg + ood)
        out[name] = {"headache": score_pos(res, head), "regression": score_pos(res, reg), "ood_rejected": rejected(res, ood),
                     "ood_passing": [c["case_id"] for c in ood if res[c["case_id"]]]}
    R, V = out["R"], out["V4"]
    ok = (V["headache"]["top3"] >= 8 and V["headache"]["top3"] > R["headache"]["top3"]
          and V["regression"]["top3"] >= R["regression"]["top3"] and V["regression"]["no_result"] <= R["regression"]["no_result"]
          and V["ood_rejected"] >= R["ood_rejected"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), **out, "passed": ok}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in out.items():
        print(f"{name}: headache Top-1 {d['headache']['top1']}/10 Top-3 {d['headache']['top3']}/10 no-result {d['headache']['no_result']} | "
              f"regression Top-1 {d['regression']['top1']}/6 Top-3 {d['regression']['top3']}/6 no-result {d['regression']['no_result']} | "
              f"OOD rejected {d['ood_rejected']}/10 passing {d['ood_passing']}")
        print("   misses:", [(k, r) for part in ("headache", "regression") for k, r in d[part]["ranks"].items() if r != 1])
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
