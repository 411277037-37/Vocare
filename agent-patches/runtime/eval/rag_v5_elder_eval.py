"""Corpus v5 (v4 + ten pages for the gaps the elder question set found) vs production v4 (R4).

Rule: eval/data/rag_v5_elder_rule.md; held-out: eval/data/rag_v5_elder_holdout.json
(both hashed before the documents were added, eval/results/rag_v5_elder_lock_20261024.txt).
Same DEV sets, pipeline and checks as eval/rag_v4_headache_eval.py; the elder question set is reported, not checked.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v5_elder_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v5_elder_eval --phase confirm   # only after user approval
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
from .rag_v3_cold_eval import run
from .rag_v4_headache_eval import dev_sets as v4_dev_sets, summarize

RULE = Path("eval/data/rag_v5_elder_rule.md")
HOLDOUT = Path("eval/data/rag_v5_elder_holdout.json")
ELDER = Path("eval/data/rag_elder_questions_20261024.json")
R4_INDEX = Path("data/rag/index/health_education_v4_c220.sqlite3")
V5_INDEX = Path("data/rag/index/health_education_v5_c220.sqlite3")
LOCK = {str(RULE): "b754f41e17ae4cac57148a43586e4d27b6efb124cb3050afae76907892ce04ad",
        str(HOLDOUT): "4717dea0008794482dd457f10ccc5af9ad139c33bf9f2d22dced515b2998c8ba",
        str(R4_INDEX): "5d980663d13e89417e2c6b2d7d0390bd93c3b7088bd62e48c074e5043850ffd3",
        str(V5_INDEX): "3b3ddc773886485e8c16002103e90dc1bf6a16130a5c7c8a803354ddc462cedf"}
CHOICE = Path("eval/results/rag_v5_elder_choice_20261024.json")
POOL, T_R = 8, -1.8
NEW_DOCS = {"917", "1695", "958", "1027", "740", "704", "1038", "3411", "mohw-73952", "mohw-75291"}
# Fixed in the rule, by document content (no retrieval was run), on top of the v3/v4 expansions.
V5_GOLD_EXPANSION = {"rag_01": ["740", "mohw-73952"], "nv16": ["740", "mohw-73952"], "w09": ["740"],
                     "rag_05": ["958"], "h16": ["958"], "h06": ["1038"], "nv07": ["1038", "3411"]}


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
    return {"A": RAGRetriever(RAGStore(V2), e), "R4": mk(R4_INDEX), "V5": mk(V5_INDEX)}


def dev_sets():
    pos, ood, gold = v4_dev_sets()
    for k, extra in V5_GOLD_EXPANSION.items():
        gold[k] = gold[k] + extra
    return pos, ood, gold


def elder_cases():
    data = json.loads(ELDER.read_text(encoding="utf-8"))
    return [{"case_id": f"e{i:02d}", "category": category, "question": q}
            for i, (category, q) in enumerate((c, q) for c, qs in data["categories"].items() for q in qs)]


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
    R, V = summarize(res["R4"], pos, ood, gold), summarize(res["V5"], pos, ood, gold)
    rt, vt = R["answerable_total"], V["answerable_total"]
    checks = {"D1": vt["top1"] >= rt["top1"] and vt["top3"] >= rt["top3"] and vt["no_result"] <= rt["no_result"],
              "D2": V["ood_rejected_total"] >= R["ood_rejected_total"],
              "D3": lat["V5"]["median_ms"] - lat["A"]["median_ms"] <= 150 and lat["V5"]["p95_ms"] <= 300,
              "D4": vt["top3"] > rt["top3"] or vt["no_result"] < rt["no_result"]}
    changed = [(k, R[s]["ranks"][k], V[s]["ranks"][k]) for s in pos for k in R[s]["ranks"] if R[s]["ranks"][k] != V[s]["ranks"][k]]
    ood_ids = {c["case_id"] for cs in ood.values() for c in cs}
    new_top1 = sorted(k for k in res["V5"] if res["V5"][k] and res["V5"][k][0].chunk.source_id in NEW_DOCS)
    # Reported only: the elder question set (no gold), answered or not, and by which document.
    elder = elder_cases()
    elder_res = {name: run(rets[name], elder)[0] for name in ("R4", "V5")}
    elder_report = {name: {"answered": sum(bool(r[c["case_id"]]) for c in elder),
                           "by_case": {c["case_id"]: (r[c["case_id"]][0].chunk.source_id if r[c["case_id"]] else None) for c in elder}}
                    for name, r in elder_res.items()}
    out = {"locked_at": datetime.now().astimezone().isoformat(), "latency": lat, "R4": R, "V5": V, "checks": checks,
           "feasible": all(checks.values()), "rank_changes": changed,
           "ood_passing": {"R4": sorted(k for k in ood_ids if res["R4"][k]), "V5": sorted(k for k in ood_ids if res["V5"][k])},
           "queries_with_new_doc_top1": new_top1, "elder_set": elder_report}
    CHOICE.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, m in (("R4 (production)", R), ("V5", V)):
        t = m["answerable_total"]
        print(f"{name:15s} answerable({t['n']}) Top-1 {t['top1']} Top-3 {t['top3']} MRR {t['mrr']:.4f} no-result {t['no_result']} | "
              f"OOD rejected {m['ood_rejected_total']}/{m['ood_n']} {m['ood']}")
    for k, v in lat.items():
        print(f"latency {k}: median {v['median_ms']:.1f} P95 {v['p95_ms']:.1f}")
    print("rank changes R4 -> V5:", changed)
    print("OOD passing:", out["ood_passing"])
    print("queries with a new document at top-1:", new_top1)
    print("elder set answered: R4", elder_report["R4"]["answered"], "/ 60 | V5", elder_report["V5"]["answered"], "/ 60")
    gained = [c["question"] for c in elder if not elder_report["R4"]["by_case"][c["case_id"]] and elder_report["V5"]["by_case"][c["case_id"]]]
    lost = [c["question"] for c in elder if elder_report["R4"]["by_case"][c["case_id"]] and not elder_report["V5"]["by_case"][c["case_id"]]]
    print("   newly answered:", gained); print("   no longer answered:", lost)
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
    for name in ("R4", "V5"):
        res, _ = run(rets[name], new + reg + ood)
        out[name] = {"new": score_pos(res, new), "regression": score_pos(res, reg), "ood_rejected": rejected(res, ood),
                     "ood_passing": [c["case_id"] for c in ood if res[c["case_id"]]]}
    R, V = out["R4"], out["V5"]
    ok = (V["new"]["top3"] >= 8 and V["new"]["top3"] > R["new"]["top3"]
          and V["regression"]["top3"] >= R["regression"]["top3"] and V["regression"]["no_result"] <= R["regression"]["no_result"]
          and V["ood_rejected"] >= R["ood_rejected"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), **out, "passed": ok}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in out.items():
        print(f"{name}: new Top-1 {d['new']['top1']}/10 Top-3 {d['new']['top3']}/10 no-result {d['new']['no_result']} | "
              f"regression Top-1 {d['regression']['top1']}/6 Top-3 {d['regression']['top3']}/6 no-result {d['regression']['no_result']} | "
              f"OOD rejected {d['ood_rejected']}/10 passing {d['ood_passing']}")
        print("   misses:", [(k, r) for part in ("new", "regression") for k, r in d[part]["ranks"].items() if r != 1])
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
