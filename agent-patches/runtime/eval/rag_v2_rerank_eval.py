"""v2 fix round 2: lightweight reranker C' (rule: eval/data/rag_v2_rerank_rule.md).

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_rerank_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_rerank_eval --phase confirm
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.reranker import CrossEncoderReranker
from app.rag.retriever import RAGRetriever, RerankedRAGRetriever
from app.rag.storage import RAG_INDEX_V1, RAGStore

from .rag_v2_fix_eval import HOLDOUT, V2, load_dev, median, p95

RULE = Path("eval/data/rag_v2_rerank_rule.md")
RULE_SHA = "81d3fb3ee999bfb2e4fb756b61e0d4f6b884307bde58bceb86a00fe45bc497f9"
HOLDOUT_SHA = "d6765c3fef60f9a5df6764bfc8cc586dd7a318ce83349d92736333b05a81c139"
CHOICE = Path("eval/results/rag_v2_rerank_choice_20260930.json")
POOL, FINAL_K = 8, 5


def build():
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    base = RAGRetriever(RAGStore(V2), e)
    rr = CrossEncoderReranker(device="mps", dtype="float16", max_length=256)
    rr.load()
    return e, base, RerankedRAGRetriever(base, rr, candidate_pool=POOL, min_reranker_score=None, final_top_k=POOL)


def rerank_all(ret, cases, warm=True):
    if warm:
        for c in cases[:3]:
            ret.search(c["question"])
    ranked, times = {}, []
    for c in cases:
        res, _ = ret.search(c["question"])
        ranked[c["case_id"]] = res
        times.append(ret.last_timings["total_ms"])
    return ranked, times


def gate(ranked, t):
    out = {}
    for k, r in ranked.items():
        out[k] = [] if (not r or (t is not None and r[0].reranker_score < t)) else \
            [x for x in r if t is None or x.reranker_score >= t][:FINAL_K]
    return out


def score_pos(results, cases, override=None):
    ranks = []
    for c in cases:
        g = set((override or {}).get(c["case_id"], c["gold_source_ids"]))
        ranks.append(next((i for i, r in enumerate(results[c["case_id"]], 1) if r.chunk.source_id in g), None))
    return {"top1": sum(r == 1 for r in ranks), "top3": sum(r is not None and r <= 3 for r in ranks),
            "mrr": sum(1 / r for r in ranks if r) / len(ranks), "no_result": sum(not results[c["case_id"]] for c in cases),
            "n": len(cases), "ranks": {c["case_id"]: r for c, r in zip(cases, ranks)}}


def rejected(results, cases):
    return sum(not results[c["case_id"]] for c in cases)


def phase_dev():
    if hashlib.sha256(RULE.read_bytes()).hexdigest() != RULE_SHA:
        raise SystemExit("rule changed")
    if CHOICE.exists():
        raise SystemExit("already locked")
    dev_pos, val_pos, new_pos, old_ood, new_ood, expand = load_dev()
    e, base, ret = build()
    v1 = RAGRetriever(RAGStore(RAG_INDEX_V1), e)
    ref = {k: score_pos({c["case_id"]: v1.search(c["question"])[0] for c in cs}, cs)
           for k, cs in (("dev", dev_pos), ("val", val_pos))}
    ref_old_rej = sum(not v1.search(c["question"])[0] for c in old_ood)

    allc = dev_pos + val_pos + new_pos + old_ood + new_ood
    ranked, times = rerank_all(ret, allc)
    base_times = []
    for c in allc:
        base.search(c["question"])
        base_times.append(base.last_timings["total_ms"])
    lat_ok = median(times) - median(base_times) <= 150 and p95(times) <= 300

    bests = [ranked[c["case_id"]][0].reranker_score for c in dev_pos + val_pos + new_pos + old_ood + new_ood if ranked[c["case_id"]]]
    lo, hi = math.floor(min(bests) * 10) / 10, math.ceil(max(bests) * 10) / 10
    grid = [round(lo + 0.1 * i, 1) for i in range(int(round((hi - lo) * 10)) + 1)]
    rows = []
    for t in grid:
        g = gate(ranked, t)
        d, v, n = score_pos(g, dev_pos, expand), score_pos(g, val_pos), score_pos(g, new_pos)
        oo, no = rejected(g, old_ood), rejected(g, new_ood)

        def reg(a, b):
            return b["top1"] >= a["top1"] and b["top3"] >= a["top3"] and b["mrr"] >= a["mrr"] - 0.02 and b["no_result"] == 0
        f = {"F1_dev": reg(ref["dev"], d), "F1_val": reg(ref["val"], v),
             "F2_new": n["top3"] >= 18 and n["no_result"] <= 1, "F3_old_ood": oo >= ref_old_rej - 2, "F4_latency": lat_ok}
        rows.append({"T_r": t, "dev": d, "val": v, "new": n, "old_ood_rejected": oo, "new_ood_rejected": no,
                     "checks": f, "feasible": all(f.values())})
    feas = [r for r in rows if r["feasible"]]
    chosen = None
    if feas:
        best = max(r["old_ood_rejected"] + r["new_ood_rejected"] for r in feas)
        chosen = min((r for r in feas if r["old_ood_rejected"] + r["new_ood_rejected"] == best), key=lambda r: r["T_r"])
    out = {"locked_at": datetime.now().astimezone().isoformat(),
           "latency": {"median_ms": median(times), "p95_ms": p95(times), "baseline_median_ms": median(base_times), "ok": lat_ok},
           "reference_v1": {"dev": ref["dev"], "val": ref["val"], "old_ood_rejected": ref_old_rej},
           "chosen_T_r": chosen["T_r"] if chosen else None,
           "grid": rows}
    CHOICE.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"latency: median {median(times):.1f} p95 {p95(times):.1f} (baseline median {median(base_times):.1f}) ok={lat_ok}")
    for r in rows:
        if r["feasible"] or r["T_r"] in (grid[0], grid[-1]) or abs(r["T_r"] * 10 % 10) < 1e-9:
            print(f"T_r {r['T_r']:>5}: dev {r['dev']['top1']}/{r['dev']['top3']} val {r['val']['top1']}/{r['val']['top3']}/{r['val']['mrr']:.4f} "
                  f"new {r['new']['top1']}/{r['new']['top3']} noRes(d/v/n) {r['dev']['no_result']}/{r['val']['no_result']}/{r['new']['no_result']} "
                  f"oldOOD {r['old_ood_rejected']}/23 newOOD {r['new_ood_rejected']}/16 feasible {r['feasible']}")
    print("CHOSEN T_r:", out["chosen_T_r"])
    return 0


def phase_confirm():
    if hashlib.sha256(HOLDOUT.read_bytes()).hexdigest() != HOLDOUT_SHA:
        raise SystemExit("holdout changed")
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if choice.get("confirmation") or choice["chosen_T_r"] is None:
        raise SystemExit("nothing to confirm or already confirmed")
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    e, base, ret = build()
    pos, ood = hold["answerable"], hold["unanswerable"]
    a_res = {c["case_id"]: base.search(c["question"])[0] for c in pos + ood}
    ranked, _ = rerank_all(ret, pos + ood)
    c_res = gate(ranked, choice["chosen_T_r"])
    A = {"pos": score_pos(a_res, pos), "ood_rejected": rejected(a_res, ood)}
    C = {"pos": score_pos(c_res, pos), "ood_rejected": rejected(c_res, ood)}
    ok = (C["pos"]["top3"] >= 22 and C["pos"]["no_result"] <= 1 and C["pos"]["top1"] >= A["pos"]["top1"]
          and C["ood_rejected"] >= A["ood_rejected"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "A": A, "C_prime": C, "passed": ok,
                              "c_ood_passed": [c["case_id"] for c in ood if c_res[c["case_id"]]],
                              "a_ood_passed": [c["case_id"] for c in ood if a_res[c["case_id"]]]}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in (("A", A), (f"C' T_r={choice['chosen_T_r']}", C)):
        print(f"{name}: Top-1 {d['pos']['top1']}/24 Top-3 {d['pos']['top3']}/24 MRR {d['pos']['mrr']:.4f} "
              f"no-result {d['pos']['no_result']} | OOD rejected {d['ood_rejected']}/20")
    print("C' misses:", [(k, r) for k, r in C["pos"]["ranks"].items() if r != 1])
    print("OOD still passing: A", choice["confirmation"]["a_ood_passed"], "| C'", choice["confirmation"]["c_ood_passed"])
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
