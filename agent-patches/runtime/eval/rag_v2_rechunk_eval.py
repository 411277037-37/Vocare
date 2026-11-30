"""v2 fix round 5: re-chunked index R (rule: eval/data/rag_v2_rechunk_rule.md).

Rule hashed before the index was built (eval/results/rag_v2_rechunk_lock_20260930.txt).
Build (already done, deterministic from data/rag/documents_v2):
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m app.rag.cli build --offline \
        --index data/rag/index/health_education_v2_c220.sqlite3 --chunk-size 220 --chunk-overlap 44 --device mps

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_rechunk_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_rechunk_eval --phase confirm   # only after user approval
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.reranker import CrossEncoderReranker, reranker_passage
from app.rag.retriever import RAGRetriever, RerankedRAGRetriever
from app.rag.storage import RAG_INDEX_V1, RAGStore

from .rag_v2_fix_eval import HOLDOUT as ROUND2_HOLDOUT, V2, load_dev, median, p95
from .rag_v2_rerank_eval import gate, rejected, score_pos
from .rag_v2_selective_eval import metrics

RULE = Path("eval/data/rag_v2_rechunk_rule.md")
HOLDOUT = Path("eval/data/rag_v2_window_holdout.json")
R_INDEX = Path("data/rag/index/health_education_v2_c220.sqlite3")
LOCK = {str(RULE): "d35bc9b3d0b77d3f3df87e582209ec0ab34a64253c0de93e20992e716904046a",
        str(HOLDOUT): "8e474f5d2e48e66e925f9628b945b82dc27b658669025703750116d2df59cb71",
        str(R_INDEX): "53ba91807af17ccf1686ee19820492953029a9eb55af5af77208e297d4a49a25",
        str(V2): "c417be44340500d1ff7b01c25153da5be282b3627979cbd2a0759caee4f8687c"}
CHOICE = Path("eval/results/rag_v2_rechunk_choice_20260930.json")
POOL, FINAL_K, C_PRIME_T_R = 8, 5, -3.1
KNOWN = ("nv14", "h02")


def check_lock():
    for p, d in LOCK.items():
        if hashlib.sha256(Path(p).read_bytes()).hexdigest() != d:
            raise SystemExit(f"{p} changed after locking")


def build():
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    rr = CrossEncoderReranker(device="mps", dtype="float16", max_length=256)
    rr.load()
    a = RAGRetriever(RAGStore(V2), e)
    c = RerankedRAGRetriever(a, rr, candidate_pool=POOL, min_reranker_score=C_PRIME_T_R)
    r_base = RAGRetriever(RAGStore(R_INDEX), e)
    r = RerankedRAGRetriever(r_base, rr, candidate_pool=POOL, min_reranker_score=None, final_top_k=POOL)
    return e, rr, {"A": a, "C_prime": c, "R_ungated": r}


def run(ret, cases):
    for x in cases[:3]:
        ret.search(x["question"])
    res, times = {}, []
    for x in cases:
        r, _ = ret.search(x["question"])
        res[x["case_id"]] = r
        times.append(ret.last_timings["total_ms"])
    return res, times


def phase_dev():
    check_lock()
    if CHOICE.exists():
        raise SystemExit("DEV result already locked")
    dev_pos, val_pos, new_pos, old_ood, new_ood, expand = load_dev()
    r2 = json.loads(ROUND2_HOLDOUT.read_text(encoding="utf-8"))
    pos = {"dev": dev_pos, "val": val_pos, "new": new_pos, "round2": r2["answerable"]}
    ood = {"old_ood": old_ood, "new_ood": new_ood, "round2_ood": r2["unanswerable"]}
    allc = [c for cs in pos.values() for c in cs] + [c for cs in ood.values() for c in cs]
    e, rr, rets = build()
    v1 = RAGRetriever(RAGStore(RAG_INDEX_V1), e)
    ref = {k: score_pos({c["case_id"]: v1.search(c["question"])[0] for c in cs}, cs) for k, cs in (("dev", dev_pos), ("val", val_pos))}
    ref_old_rej = sum(not v1.search(c["question"])[0] for c in old_ood)

    res, times = {}, {}
    for name, ret in rets.items():
        res[name], times[name] = run(ret, allc)
    truncated_inputs = sum(rr.is_truncated(c["question"], reranker_passage(x.chunk))
                           for c in allc for x in res["R_ungated"][c["case_id"]])
    lat = {k: {"median_ms": median(v), "p95_ms": p95(v)} for k, v in times.items()}
    lat_ok = lat["R_ungated"]["median_ms"] - lat["A"]["median_ms"] <= 150 and lat["R_ungated"]["p95_ms"] <= 300
    C = metrics(res["C_prime"], (pos, ood), expand)
    A = metrics(res["A"], (pos, ood), expand)

    ranked = res["R_ungated"]
    bests = [ranked[c["case_id"]][0].reranker_score for c in allc if ranked[c["case_id"]]]
    lo, hi = math.floor(min(bests) * 10) / 10, math.ceil(max(bests) * 10) / 10
    grid = [round(lo + 0.1 * i, 1) for i in range(int(round((hi - lo) * 10)) + 1)]
    rows = []
    for t in grid:
        g = gate(ranked, t)
        m = metrics(g, (pos, ood), expand)

        def reg(a, b):
            return b["top1"] >= a["top1"] and b["top3"] >= a["top3"] and b["mrr"] >= a["mrr"] - 0.02 and b["no_result"] == 0
        f = {"F1_dev": reg(ref["dev"], m["dev"]), "F1_val": reg(ref["val"], m["val"]),
             "F2_new": m["new"]["top3"] >= 18 and m["new"]["no_result"] <= 1,
             "F3_old_ood": m["old_ood_rejected"] >= ref_old_rej - 2, "F4_latency": lat_ok,
             "F5_round2": m["round2"]["top3"] >= 22 and m["round2"]["no_result"] <= 1,
             "R1_ood_vs_C_prime": m["ood_rejected_total"] >= C["ood_rejected_total"],
             "R2_improves_on_C_prime": (m["answerable_all"]["false_rejection"] < C["answerable_all"]["false_rejection"]
                                        or m["answerable_all"]["top3"] > C["answerable_all"]["top3"])}
        rows.append({"T_r": t, "metrics": m, "checks": f, "feasible": all(f.values())})
    feas = [r for r in rows if r["feasible"]]
    chosen = None
    if feas:
        best = max(r["metrics"]["ood_rejected_total"] for r in feas)
        chosen = min((r for r in feas if r["metrics"]["ood_rejected_total"] == best), key=lambda r: r["T_r"])
    out = {"locked_at": datetime.now().astimezone().isoformat(), "latency": lat, "latency_ok": lat_ok,
           "truncated_reranker_inputs": truncated_inputs, "reference_v1": {"dev": ref["dev"], "val": ref["val"], "old_ood_rejected": ref_old_rej},
           "A": A, "C_prime": C, "chosen_T_r": chosen["T_r"] if chosen else None, "grid": rows}
    CHOICE.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    def line(name, m):
        a = m["answerable_all"]
        return (f"{name:12s} Top-1 {a['top1']}/80 Top-3 {a['top3']}/80 MRR {a['mrr']:.4f} false-rej {a['false_rejection']} | "
                f"OOD {m['ood_rejected_total']}/59 (old {m['old_ood_rejected']} new {m['new_ood_rejected']} r2 {m['round2_ood_rejected']})")
    for k, v in lat.items():
        print(f"latency {k}: median {v['median_ms']:.1f} P95 {v['p95_ms']:.1f}")
    print("latency ok:", lat_ok, "| truncated reranker inputs in R:", truncated_inputs)
    print(line("A", A)); print(line("C'", C))
    for r in rows:
        if r["feasible"] or abs(r["T_r"] * 10 % 5) < 1e-9 or r["T_r"] == -3.1:
            print(line(f"R T_r {r['T_r']}", r["metrics"]), "| feasible", r["feasible"],
                  "" if r["feasible"] else [k for k, v in r["checks"].items() if not v])
    t = chosen["T_r"] if chosen else C_PRIME_T_R
    g = gate(ranked, t)
    for k in KNOWN:
        gold = next(c for cs in pos.values() for c in cs if c["case_id"] == k)["gold_source_ids"]
        rk = lambda rs: next((i for i, x in enumerate(rs, 1) if x.chunk.source_id in gold), None)
        print(f"known {k}: C' rank {rk(res['C_prime'][k])} | R (T_r {t}) rank {rk(g[k])}")
    print("CHOSEN T_r:", out["chosen_T_r"])
    return 0


def phase_confirm():
    check_lock()
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if choice.get("chosen_T_r") is None:
        raise SystemExit("DEV not feasible: the held-out set must stay unused")
    if choice.get("confirmation"):
        raise SystemExit("confirmation already run")
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    pos, ood = hold["answerable"], hold["unanswerable"]
    _, _, rets = build()
    c_res, _ = run(rets["C_prime"], pos + ood)
    r_ranked, _ = run(rets["R_ungated"], pos + ood)
    r_res = gate(r_ranked, choice["chosen_T_r"])
    C = {"pos": score_pos(c_res, pos), "ood_rejected": rejected(c_res, ood)}
    R = {"pos": score_pos(r_res, pos), "ood_rejected": rejected(r_res, ood)}
    ok = (R["pos"]["top3"] >= C["pos"]["top3"] and R["pos"]["top1"] >= C["pos"]["top1"]
          and R["pos"]["no_result"] <= C["pos"]["no_result"]
          and (R["pos"]["top3"] > C["pos"]["top3"] or R["pos"]["no_result"] < C["pos"]["no_result"])
          and R["ood_rejected"] >= C["ood_rejected"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "C_prime": C, "R": R, "passed": ok,
                              "c_ood_passed": [c["case_id"] for c in ood if c_res[c["case_id"]]],
                              "r_ood_passed": [c["case_id"] for c in ood if r_res[c["case_id"]]]}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in (("C'", C), (f"R T_r={choice['chosen_T_r']}", R)):
        print(f"{name}: Top-1 {d['pos']['top1']}/24 Top-3 {d['pos']['top3']}/24 MRR {d['pos']['mrr']:.4f} "
              f"no-result {d['pos']['no_result']} | OOD rejected {d['ood_rejected']}/20")
    for name, d in (("C'", C), ("R", R)):
        print(f"{name} misses:", [(k, r) for k, r in d["pos"]["ranks"].items() if r != 1])
    print("OOD passing: C'", choice["confirmation"]["c_ood_passed"], "| R", choice["confirmation"]["r_ood_passed"])
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
