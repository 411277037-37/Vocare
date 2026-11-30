"""v2 fix round 3: windowed reranking W (rule: eval/data/rag_v2_window_rule.md).

Rule and held-out were hashed before windowing was implemented
(eval/results/rag_v2_window_lock_20260930.txt).

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_window_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_window_eval --phase confirm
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

from .rag_v2_fix_eval import HOLDOUT as ROUND2_HOLDOUT, V2, load_dev, median, p95
from .rag_v2_rerank_eval import gate, rejected, rerank_all, score_pos

RULE = Path("eval/data/rag_v2_window_rule.md")
HOLDOUT = Path("eval/data/rag_v2_window_holdout.json")
LOCK = {str(RULE): "0b5523a7a708cc46c0da573acbe18d85e0b5d6c62f0170b1f07ce612a179577a",
        str(HOLDOUT): "8e474f5d2e48e66e925f9628b945b82dc27b658669025703750116d2df59cb71"}
CHOICE = Path("eval/results/rag_v2_window_choice_20260930.json")
POOL = 8
C_PRIME_T_R = -3.1


def check_lock():
    for p, d in LOCK.items():
        if hashlib.sha256(Path(p).read_bytes()).hexdigest() != d:
            raise SystemExit(f"{p} changed after locking")


def build(windowed):
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    base = RAGRetriever(RAGStore(V2), e)
    rr = CrossEncoderReranker(device="mps", dtype="float16", max_length=256, windowed=windowed)
    rr.load()
    return e, base, rr, RerankedRAGRetriever(base, rr, candidate_pool=POOL, min_reranker_score=None, final_top_k=POOL)


def phase_dev():
    check_lock()
    if CHOICE.exists():
        raise SystemExit("DEV choice already locked")
    dev_pos, val_pos, new_pos, old_ood, new_ood, expand = load_dev()
    r2 = json.loads(ROUND2_HOLDOUT.read_text(encoding="utf-8"))
    r2_pos, r2_ood = r2["answerable"], r2["unanswerable"]
    e, base, rr, ret = build(windowed=True)
    v1 = RAGRetriever(RAGStore(RAG_INDEX_V1), e)
    ref = {k: score_pos({c["case_id"]: v1.search(c["question"])[0] for c in cs}, cs)
           for k, cs in (("dev", dev_pos), ("val", val_pos))}
    ref_old_rej = sum(not v1.search(c["question"])[0] for c in old_ood)

    allc = dev_pos + val_pos + new_pos + old_ood + new_ood + r2_pos + r2_ood
    ranked, times = rerank_all(ret, allc)
    windows, fallbacks = 0, 0
    for c in allc:  # window diagnostics (scores not used)
        ret.search(c["question"])
        windows += sum(rr.last_window_counts)
        fallbacks += rr.last_truncation_fallbacks
    base_times = []
    for c in allc:
        base.search(c["question"])
        base_times.append(base.last_timings["total_ms"])
    lat_ok = median(times) - median(base_times) <= 150 and p95(times) <= 300

    bests = [ranked[c["case_id"]][0].reranker_score for c in allc if ranked[c["case_id"]]]
    lo, hi = math.floor(min(bests) * 10) / 10, math.ceil(max(bests) * 10) / 10
    grid = [round(lo + 0.1 * i, 1) for i in range(int(round((hi - lo) * 10)) + 1)]
    rows = []
    for t in grid:
        g = gate(ranked, t)
        d, v, n = score_pos(g, dev_pos, expand), score_pos(g, val_pos), score_pos(g, new_pos)
        h = score_pos(g, r2_pos)
        oo, no, ho = rejected(g, old_ood), rejected(g, new_ood), rejected(g, r2_ood)

        def reg(a, b):
            return b["top1"] >= a["top1"] and b["top3"] >= a["top3"] and b["mrr"] >= a["mrr"] - 0.02 and b["no_result"] == 0
        f = {"F1_dev": reg(ref["dev"], d), "F1_val": reg(ref["val"], v),
             "F2_new": n["top3"] >= 18 and n["no_result"] <= 1, "F3_old_ood": oo >= ref_old_rej - 2,
             "F4_latency": lat_ok, "F5_round2": h["top3"] >= 22 and h["no_result"] <= 1}
        rows.append({"T_r": t, "dev": d, "val": v, "new": n, "round2": h, "old_ood_rejected": oo,
                     "new_ood_rejected": no, "round2_ood_rejected": ho, "checks": f, "feasible": all(f.values())})
    feas = [r for r in rows if r["feasible"]]
    chosen = None
    if feas:
        tot = lambda r: r["old_ood_rejected"] + r["new_ood_rejected"] + r["round2_ood_rejected"]
        best = max(tot(r) for r in feas)
        chosen = min((r for r in feas if tot(r) == best), key=lambda r: r["T_r"])
    out = {"locked_at": datetime.now().astimezone().isoformat(),
           "latency": {"median_ms": median(times), "p95_ms": p95(times), "baseline_median_ms": median(base_times),
                       "added_median_ms": median(times) - median(base_times), "ok": lat_ok, "n": len(times)},
           "windows": {"scored_windows": windows, "truncation_fallbacks": fallbacks, "questions": len(allc)},
           "reference_v1": {"dev": ref["dev"], "val": ref["val"], "old_ood_rejected": ref_old_rej},
           "chosen_T_r": chosen["T_r"] if chosen else None, "grid": rows}
    CHOICE.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"latency: median {median(times):.1f} p95 {p95(times):.1f} (A median {median(base_times):.1f}) ok={lat_ok}")
    print(f"windows scored {windows} over {len(allc)} questions; truncation fallbacks {fallbacks}")
    for r in rows:
        if r["feasible"] or abs(r["T_r"] * 10 % 5) < 1e-9 or r["T_r"] == -3.1:
            print(f"T_r {r['T_r']:>5}: dev {r['dev']['top1']}/{r['dev']['top3']} val {r['val']['top1']}/{r['val']['top3']}/{r['val']['mrr']:.4f} "
                  f"new {r['new']['top1']}/{r['new']['top3']} r2 {r['round2']['top1']}/{r['round2']['top3']} "
                  f"noRes(d/v/n/r2) {r['dev']['no_result']}/{r['val']['no_result']}/{r['new']['no_result']}/{r['round2']['no_result']} "
                  f"OOD old {r['old_ood_rejected']}/23 new {r['new_ood_rejected']}/16 r2 {r['round2_ood_rejected']}/20 "
                  f"feasible {r['feasible']} {'' if r['feasible'] else [k for k, v in r['checks'].items() if not v]}")
    print("CHOSEN T_r:", out["chosen_T_r"])
    return 0


def phase_confirm():
    check_lock()
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if choice.get("confirmation") or choice["chosen_T_r"] is None:
        raise SystemExit("nothing to confirm or already confirmed")
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    pos, ood = hold["answerable"], hold["unanswerable"]
    _, _, _, c_ret = build(windowed=False)
    c_ranked, _ = rerank_all(c_ret, pos + ood)
    _, _, _, w_ret = build(windowed=True)
    w_ranked, _ = rerank_all(w_ret, pos + ood)
    c_res, w_res = gate(c_ranked, C_PRIME_T_R), gate(w_ranked, choice["chosen_T_r"])
    C = {"pos": score_pos(c_res, pos), "ood_rejected": rejected(c_res, ood)}
    W = {"pos": score_pos(w_res, pos), "ood_rejected": rejected(w_res, ood)}
    tail = [c["case_id"] for c in pos if c["answer_beyond_256"]]
    sub = lambda d: {"top3": sum(d["pos"]["ranks"][k] is not None and d["pos"]["ranks"][k] <= 3 for k in tail), "n": len(tail)}
    ok = (W["pos"]["top3"] >= C["pos"]["top3"] and W["pos"]["top1"] >= C["pos"]["top1"]
          and W["pos"]["no_result"] <= C["pos"]["no_result"]
          and (W["pos"]["top3"] > C["pos"]["top3"] or W["pos"]["no_result"] < C["pos"]["no_result"])
          and W["ood_rejected"] >= C["ood_rejected"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "C_prime": C, "W": W,
                              "beyond_256_subset": {"C_prime": sub(C), "W": sub(W)}, "passed": ok,
                              "c_ood_passed": [c["case_id"] for c in ood if c_res[c["case_id"]]],
                              "w_ood_passed": [c["case_id"] for c in ood if w_res[c["case_id"]]]}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in ((f"C' T_r={C_PRIME_T_R}", C), (f"W T_r={choice['chosen_T_r']}", W)):
        print(f"{name}: Top-1 {d['pos']['top1']}/24 Top-3 {d['pos']['top3']}/24 MRR {d['pos']['mrr']:.4f} "
              f"no-result {d['pos']['no_result']} | beyond-256 Top-3 {sub(d)['top3']}/{len(tail)} | OOD rejected {d['ood_rejected']}/20")
    for name, d in (("C'", C), ("W", W)):
        print(f"{name} misses:", [(k, r) for k, r in d["pos"]["ranks"].items() if r != 1])
    print("OOD passing: C'", choice["confirmation"]["c_ood_passed"], "| W", choice["confirmation"]["w_ood_passed"])
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
