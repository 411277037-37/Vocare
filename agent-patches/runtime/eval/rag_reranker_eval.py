"""Health Education RAG: second-stage reranker + evidence gate evaluation.

Rule (pre-registered, hashed before any reranker score existed):
    eval/data/rag_reranker_selection_rule.md

Phases (run in order; each is reproducible):
    --phase dev         grid over candidate pool x threshold on DEV, select by
                        the rule, write CSV/JSON and the lock file.
    --phase validation  run once on the existing validation set with the locked
                        setting; decide adoption. Never changes the setting.
    --phase final       evaluate eval/data/rag_final_holdout.json with the
                        locked setting, or report that it does not exist yet.

Final holdout must be created or collected separately and must not be
inspected during parameter tuning.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_reranker_eval --phase dev
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import platform
import statistics
import time
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.reranker import (
    DEFAULT_RERANKER_MAX_LENGTH,
    DEFAULT_RERANKER_MODEL,
    DEFAULT_RERANKER_REVISION,
    CrossEncoderReranker,
)
from app.rag.retriever import (
    DEFAULT_HYBRID_SCORE_MARGIN,
    DEFAULT_MAX_CHUNKS,
    DEFAULT_MIN_COSINE_SIMILARITY,
    RAGRetriever,
    RerankedRAGRetriever,
)
from app.rag.storage import RAG_INDEX_V1 as DEFAULT_RAG_INDEX  # corpus v1 experiment
from app.rag.storage import RAGStore

RULE = Path("eval/data/rag_reranker_selection_rule.md")
RULE_SHA = "72b3ae09bf719aa0b8dbf3cd4b4967668eee99ad5a8f6c540701a304660c2b3a"
DEV_POS = Path("evaluation/data/rag_cases.json")
DEV_NEG = Path("eval/data/rag_unanswerable_cases.json")
VALIDATION = Path("eval/data/rag_threshold_holdout.json")
FINAL_HOLDOUT = Path("eval/data/rag_final_holdout.json")
RESULTS = Path("eval/results")
LOCK_JSON = RESULTS / "rag_reranker_lock_20260930.json"
LOCK_TXT = RESULTS / "rag_reranker_lock_20260930.txt"
POOLS = (8, 10, 15)
FINAL_TOP_K = DEFAULT_MAX_CHUNKS
TIMING_REPEATS = 5
WARMUP_QUERIES = 5
BASELINE_DEV = {"top1": 17, "top3": 18}
MIN_OOD_FOR_ADOPTION = 9          # rule: "clearly above" 6/14
MAX_ADDED_MEDIAN_MS = 150.0       # rule: added median retrieval time
MAX_TOTAL_P95_MS = 300.0          # rule: total retrieval P95


def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def pct(values, q):
    values = sorted(values)
    if not values:
        return None
    k = (len(values) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def stats(values):
    return {"n": len(values), "median": pct(values, 0.5), "p95": pct(values, 0.95),
            "min": min(values) if values else None, "max": max(values) if values else None}


def five(values):
    return {"min": min(values), "p25": pct(values, 0.25), "median": pct(values, 0.5),
            "p75": pct(values, 0.75), "max": max(values)}


def rank_of(results, gold):
    return next((i for i, r in enumerate(results, 1) if r.chunk.source_id in gold), None)


def answerable_metrics(results_by_id, cases):
    ranks = [rank_of(results_by_id[c["case_id"]], set(c["gold_source_ids"])) for c in cases]
    return {"top1": sum(r == 1 for r in ranks), "top3": sum(r is not None and r <= 3 for r in ranks),
            "mrr": sum(1 / r for r in ranks if r) / len(ranks),
            "no_evidence": sum(not results_by_id[c["case_id"]] for c in cases), "n": len(cases),
            "ranks": {c["case_id"]: r for c, r in zip(cases, ranks)}}


def ood_metrics(results_by_id, cases):
    rejected = [c["case_id"] for c in cases if not results_by_id[c["case_id"]]]
    return {"rejected": len(rejected), "total": len(cases), "rejection_rate": len(rejected) / len(cases),
            "false_evidence": len(cases) - len(rejected),
            "passed": [c["case_id"] for c in cases if c["case_id"] not in rejected]}


def load_models():
    embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    started = time.perf_counter()
    embedder.load()
    e5_load_ms = (time.perf_counter() - started) * 1000
    reranker = CrossEncoderReranker(device="mps")
    started = time.perf_counter()
    reranker.load()
    rr_load_ms = (time.perf_counter() - started) * 1000
    base = RAGRetriever(RAGStore(DEFAULT_RAG_INDEX), embedder)
    return base, reranker, {"e5_load_ms": e5_load_ms, "reranker_load_ms": rr_load_ms,
                            "e5_device": embedder.device, "reranker_device": reranker.device}


def warm_up(base, reranker, questions):
    started = time.perf_counter()
    for q in questions[:WARMUP_QUERIES]:
        base.search(q)
        RerankedRAGRetriever(base, reranker, candidate_pool=15, min_reranker_score=None).search(q)
    return (time.perf_counter() - started) * 1000


def run_baseline(base, cases):
    """BASELINE results + per-call timings over TIMING_REPEATS."""
    results, timings = {}, []
    for c in cases:
        for rep in range(TIMING_REPEATS):
            r, _ = base.search(c["question"])
            timings.append(dict(base.last_timings))
            if rep == 0:
                results[c["case_id"]] = r
            elif [x.chunk.chunk_id for x in r] != [x.chunk.chunk_id for x in results[c["case_id"]]]:
                raise RuntimeError(f"baseline not deterministic for {c['case_id']}")
    return results, timings


def run_pool(base, reranker, cases, pool):
    """Reranked pool (no evidence gate) per case + timings; scores checked stable."""
    retriever = RerankedRAGRetriever(base, reranker, candidate_pool=pool, min_reranker_score=None,
                                     final_top_k=pool)
    ranked, timings, max_drift = {}, [], 0.0
    for c in cases:
        for rep in range(TIMING_REPEATS):
            r, _ = retriever.search(c["question"])
            timings.append(dict(retriever.last_timings))
            if rep == 0:
                ranked[c["case_id"]] = r
            else:
                first = {x.chunk.chunk_id: x.reranker_score for x in ranked[c["case_id"]]}
                for x in r:
                    max_drift = max(max_drift, abs(first[x.chunk.chunk_id] - x.reranker_score))
    return ranked, timings, max_drift


def apply_gate(ranked, threshold):
    """Evidence gate on an already reranked pool (same logic as production)."""
    out = {}
    for cid, r in ranked.items():
        if not r or (threshold is not None and r[0].reranker_score < threshold):
            out[cid] = []
        else:
            out[cid] = [x for x in r if threshold is None or x.reranker_score >= threshold][:FINAL_TOP_K]
    return out


def latency_summary(timings):
    keys = ("embedding_ms", "vector_search_ms", "gate_and_hybrid_ms", "reranker_ms", "total_ms")
    return {k: stats([t[k] for t in timings if k in t]) for k in keys if any(k in t for t in timings)}


def load_dev():
    pos = json.loads(DEV_POS.read_text(encoding="utf-8"))["cases"]
    neg = json.loads(DEV_NEG.read_text(encoding="utf-8"))["cases"]
    return (pos, [c for c in neg if c["kind"] == "health_out_of_corpus"],
            [c for c in neg if c["kind"] == "non_health"])


def phase_dev():
    if sha(RULE) != RULE_SHA:
        raise SystemExit("Selection rule changed after pre-registration; refusing to run")
    if LOCK_JSON.exists():
        raise SystemExit(f"{LOCK_JSON} exists: the DEV selection is already locked")
    pos, ood, nonhealth = load_dev()
    base, reranker, load_info = load_models()
    warm_ms = warm_up(base, reranker, [c["question"] for c in pos])
    all_cases = pos + ood + nonhealth

    base_res, base_t = run_baseline(base, all_cases)
    baseline = {"answerable": answerable_metrics(base_res, pos), "ood": ood_metrics(base_res, ood),
                "non_health": ood_metrics(base_res, nonhealth), "latency": latency_summary(base_t)}
    baseline_mrr = baseline["answerable"]["mrr"]

    pools = {}
    for n in POOLS:
        ranked, timings, drift = run_pool(base, reranker, all_cases, n)
        pools[n] = {"ranked": ranked, "latency": latency_summary(timings), "max_score_drift": drift,
                    "candidate_counts": stats([t["candidate_count"] for t in timings])}

    # Score distribution and threshold grid (DEV answerable + DEV health OOD).
    def best(n, cases):
        return [pools[n]["ranked"][c["case_id"]][0].reranker_score for c in cases
                if pools[n]["ranked"][c["case_id"]]]
    distribution = {n: {"answerable_best": five(best(n, pos)), "ood_best": five(best(n, ood)) if best(n, ood) else None,
                        "non_health_best": best(n, nonhealth),
                        "overlap": bool(best(n, ood)) and max(best(n, ood)) >= min(best(n, pos))}
                    for n in POOLS}
    combined = [s for n in POOLS for s in best(n, pos) + best(n, ood)]
    lo, hi = math.floor(min(combined) * 10) / 10, math.ceil(max(combined) * 10) / 10
    grid = [None] + [round(lo + 0.1 * i, 1) for i in range(int(round((hi - lo) * 10)) + 1)]

    rows = []
    for n in POOLS:
        for t in grid:
            gated = apply_gate(pools[n]["ranked"], t)
            a, o = answerable_metrics(gated, pos), ood_metrics(gated, ood)
            rows.append({"pool": n, "threshold": t, "answerable": a, "ood": o,
                         "non_health": ood_metrics(gated, nonhealth)})

    def feasible(row):
        a = row["answerable"]
        return (row["threshold"] is not None and a["top1"] >= BASELINE_DEV["top1"]
                and a["top3"] == BASELINE_DEV["top3"] and a["mrr"] >= baseline_mrr - 1e-12
                and a["no_evidence"] == 0)
    candidates = [r for r in rows if feasible(r)]
    if not candidates:
        chosen = None
    else:
        best_rej = max(r["ood"]["rejected"] for r in candidates)
        tied = [r for r in candidates if r["ood"]["rejected"] == best_rej]
        chosen = sorted(tied, key=lambda r: (r["threshold"], r["pool"]))[0]

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = RESULTS / f"rag_reranker_dev_{stamp}.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["candidate_pool", "reranker_threshold", "final_top_k", "dev_top1", "dev_top3", "dev_mrr",
                    "dev_answerable_evidence_rejected", "dev_ood_rejected", "dev_ood_total",
                    "dev_ood_rejection_rate", "dev_ood_false_evidence", "dev_nonhealth_rejected",
                    "reranker_median_ms", "reranker_p95_ms", "retrieval_median_ms", "retrieval_p95_ms",
                    "feasible", "selected"])
        for r in rows:
            lat = pools[r["pool"]]["latency"]
            w.writerow([r["pool"], "none" if r["threshold"] is None else f"{r['threshold']:.1f}", FINAL_TOP_K,
                        r["answerable"]["top1"], r["answerable"]["top3"], f"{r['answerable']['mrr']:.6f}",
                        r["answerable"]["no_evidence"], r["ood"]["rejected"], r["ood"]["total"],
                        f"{r['ood']['rejection_rate']:.4f}", r["ood"]["false_evidence"], r["non_health"]["rejected"],
                        f"{lat['reranker_ms']['median']:.2f}", f"{lat['reranker_ms']['p95']:.2f}",
                        f"{lat['total_ms']['median']:.2f}", f"{lat['total_ms']['p95']:.2f}",
                        feasible(r), r is chosen])

    # Per-query detail for the chosen setting (nearest-to-threshold answerable, OOD that pass).
    detail = None
    if chosen:
        n, t = chosen["pool"], chosen["threshold"]
        ranked = pools[n]["ranked"]
        detail = {
            "answerable_best_scores": sorted(
                [{"case_id": c["case_id"], "question": c["question"],
                  "best": ranked[c["case_id"]][0].reranker_score if ranked[c["case_id"]] else None}
                 for c in pos], key=lambda x: (x["best"] is None, x["best"] or 0)),
            "ood_best_scores": sorted(
                [{"case_id": c["case_id"], "question": c["question"],
                  "best": ranked[c["case_id"]][0].reranker_score if ranked[c["case_id"]] else None,
                  "best_title": ranked[c["case_id"]][0].chunk.title if ranked[c["case_id"]] else None}
                 for c in ood], key=lambda x: -(x["best"] if x["best"] is not None else -99)),
        }
        base_total = baseline["latency"]["total_ms"]["median"]
        prop_lat = pools[n]["latency"]
        adoption_dev = {
            "1_top3_18": chosen["answerable"]["top3"] == 18,
            "2_top1_ge_17": chosen["answerable"]["top1"] >= 17,
            "3_mrr_ge_baseline": chosen["answerable"]["mrr"] >= baseline_mrr - 1e-12,
            "4_no_answerable_rejected_dev": chosen["answerable"]["no_evidence"] == 0,
            "5_ood_ge_9_of_14": chosen["ood"]["rejected"] >= MIN_OOD_FOR_ADOPTION,
            "7_added_median_le_150ms": prop_lat["total_ms"]["median"] - base_total <= MAX_ADDED_MEDIAN_MS,
            "7_total_p95_le_300ms": prop_lat["total_ms"]["p95"] <= MAX_TOTAL_P95_MS,
        }
    else:
        adoption_dev = {"no_feasible_setting": False}

    def strip(row):
        return {k: v for k, v in row.items()}
    report = {
        "phase": "DEV", "generated_at": datetime.now().astimezone().isoformat(),
        "rule": str(RULE), "rule_sha256": RULE_SHA,
        "config": {"embedding_model": DEFAULT_EMBEDDING_MODEL, "cosine_gate": DEFAULT_MIN_COSINE_SIMILARITY,
                   "hybrid_margin_baseline": DEFAULT_HYBRID_SCORE_MARGIN, "final_top_k": FINAL_TOP_K,
                   "reranker_model": DEFAULT_RERANKER_MODEL, "reranker_revision": DEFAULT_RERANKER_REVISION,
                   "reranker_max_length": DEFAULT_RERANKER_MAX_LENGTH, "score": "raw logit (no sigmoid)",
                   "pools": POOLS, "grid": grid, "timing_repeats": TIMING_REPEATS,
                   "platform": platform.platform(), "python": platform.python_version(), **load_info,
                   "warmup_ms_excluded": warm_ms},
        "baseline": baseline, "distribution": distribution,
        "pools": {n: {k: v for k, v in pools[n].items() if k != "ranked"} for n in POOLS},
        "grid_rows": [strip(r) for r in rows],
        "selected": None if not chosen else {"candidate_pool": chosen["pool"], "reranker_threshold": chosen["threshold"],
                                             "final_top_k": FINAL_TOP_K, "answerable": chosen["answerable"],
                                             "ood": chosen["ood"], "non_health": chosen["non_health"],
                                             "latency": pools[chosen["pool"]]["latency"]},
        "selected_detail": detail, "adoption_dev": adoption_dev,
        "hashes": {str(p): sha(p) for p in (RULE, DEV_POS, DEV_NEG, Path(DEFAULT_RAG_INDEX),
                                            Path("app/rag/retriever.py"), Path("app/rag/reranker.py"))},
    }
    json_path = RESULTS / f"rag_reranker_dev_{stamp}.json"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    LOCK_JSON.write_text(json.dumps({"locked_at": report["generated_at"], "dev_report": str(json_path),
                                     "selected": report["selected"] and {k: report["selected"][k] for k in
                                                 ("candidate_pool", "reranker_threshold", "final_top_k")},
                                     "baseline_dev_mrr": baseline_mrr, "adoption_dev": adoption_dev},
                                    ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"DEV  baseline: top1 {baseline['answerable']['top1']}/18 top3 {baseline['answerable']['top3']}/18 "
          f"mrr {baseline_mrr:.4f} ood {baseline['ood']['rejected']}/14 | total median "
          f"{baseline['latency']['total_ms']['median']:.1f} p95 {baseline['latency']['total_ms']['p95']:.1f} ms")
    for n in POOLS:
        d = distribution[n]
        print(f"pool {n}: answerable best {json.dumps({k: round(v, 3) for k, v in d['answerable_best'].items()})} "
              f"| OOD best {json.dumps({k: round(v, 3) for k, v in d['ood_best'].items()}) if d['ood_best'] else None} "
              f"| overlap {d['overlap']} | drift {pools[n]['max_score_drift']:.2e} | reranker median "
              f"{pools[n]['latency']['reranker_ms']['median']:.1f} p95 {pools[n]['latency']['reranker_ms']['p95']:.1f} "
              f"| total median {pools[n]['latency']['total_ms']['median']:.1f} p95 {pools[n]['latency']['total_ms']['p95']:.1f}")
    print("feasible (pool, T, oodRejected):",
          [(r["pool"], r["threshold"], r["ood"]["rejected"]) for r in candidates][:60])
    print("SELECTED:", report["selected"] and {k: report["selected"][k] for k in ("candidate_pool", "reranker_threshold", "final_top_k")})
    if chosen:
        print("  DEV proposed:", {k: chosen["answerable"][k] for k in ("top1", "top3", "mrr", "no_evidence")},
              "ood", chosen["ood"]["rejected"], "/14 passed:", chosen["ood"]["passed"])
    print("adoption (DEV part):", adoption_dev)
    print(f"CSV {csv_path}\nJSON {json_path}\nLOCK {LOCK_JSON}")
    return 0


def phase_validation():
    lock = json.loads(LOCK_JSON.read_text(encoding="utf-8"))
    if lock.get("validation_run"):
        raise SystemExit("Validation already run once; it is not re-run")
    sel = lock["selected"]
    val = json.loads(VALIDATION.read_text(encoding="utf-8"))
    pos, ood = val["answerable"], val["unanswerable"]
    base, reranker, load_info = load_models()
    warm_ms = warm_up(base, reranker, [c["question"] for c in pos])
    base_res, base_t = run_baseline(base, pos + ood)
    baseline = {"answerable": answerable_metrics(base_res, pos), "ood": ood_metrics(base_res, ood),
                "latency": latency_summary(base_t)}
    out = {"phase": "VALIDATION", "generated_at": datetime.now().astimezone().isoformat(),
           "note": "Existing validation already used for cosine 0.85; not an independent final test. "
                   "Run once; results never change the locked setting.",
           "locked_setting": sel, "baseline": baseline, "load": load_info, "warmup_ms_excluded": warm_ms,
           "hashes": {str(VALIDATION): sha(VALIDATION), str(LOCK_JSON): sha(LOCK_JSON)}}
    if sel:
        ranked, timings, drift = run_pool(base, reranker, pos + ood, sel["candidate_pool"])
        gated = apply_gate(ranked, sel["reranker_threshold"])
        proposed = {"answerable": answerable_metrics(gated, pos), "ood": ood_metrics(gated, ood),
                    "latency": latency_summary(timings), "max_score_drift": drift,
                    "answerable_best": sorted(((c["case_id"], ranked[c["case_id"]][0].reranker_score)
                                               for c in pos if ranked[c["case_id"]]), key=lambda x: x[1]),
                    "ood_best": sorted(((c["case_id"], ranked[c["case_id"]][0].reranker_score)
                                        for c in ood if ranked[c["case_id"]]), key=lambda x: -x[1])}
        a = proposed["answerable"]
        cond6 = (a["top1"] >= 17 and a["top3"] == 18 and a["mrr"] >= 0.9722222222222222 - 1e-12
                 and a["no_evidence"] == 0 and proposed["ood"]["rejected"] >= baseline["ood"]["rejected"])
        out["proposed"] = proposed
        out["condition_6_validation_ok"] = cond6
        dev_ok = all(lock["adoption_dev"].values())
        out["adopt"] = bool(dev_ok and cond6)
    else:
        out["adopt"] = False
    path = RESULTS / f"rag_reranker_validation_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    lock["validation_run"] = str(path)
    lock["adopt"] = out["adopt"]
    LOCK_JSON.write_text(json.dumps(lock, ensure_ascii=False, indent=2), encoding="utf-8")
    b = baseline
    print(f"VALIDATION baseline: top1 {b['answerable']['top1']}/18 top3 {b['answerable']['top3']}/18 "
          f"mrr {b['answerable']['mrr']:.4f} noEvidence {b['answerable']['no_evidence']} ood {b['ood']['rejected']}/16 "
          f"| total median {b['latency']['total_ms']['median']:.1f} p95 {b['latency']['total_ms']['p95']:.1f}")
    if sel:
        p = out["proposed"]
        print(f"VALIDATION proposed: top1 {p['answerable']['top1']}/18 top3 {p['answerable']['top3']}/18 "
              f"mrr {p['answerable']['mrr']:.4f} noEvidence {p['answerable']['no_evidence']} "
              f"ood {p['ood']['rejected']}/16 passed {p['ood']['passed']} | reranker median "
              f"{p['latency']['reranker_ms']['median']:.1f} p95 {p['latency']['reranker_ms']['p95']:.1f} | total median "
              f"{p['latency']['total_ms']['median']:.1f} p95 {p['latency']['total_ms']['p95']:.1f}")
        print("answerable lowest best scores:", p["answerable_best"][:4])
        print("OOD highest best scores:", p["ood_best"][:6])
        print("condition 6:", out["condition_6_validation_ok"])
    print("ADOPT:", out["adopt"], "\nJSON", path)
    return 0


def phase_final():
    if not FINAL_HOLDOUT.exists():
        print("FINAL HOLDOUT NOT YET AVAILABLE (file missing)")
        return 0
    data = json.loads(FINAL_HOLDOUT.read_text(encoding="utf-8"))
    if not data.get("answerable") and not data.get("unanswerable"):
        print("FINAL HOLDOUT NOT YET AVAILABLE")
        print("Final holdout must be created or collected separately and must not be "
              "inspected during parameter tuning.")
        return 0
    lock = json.loads(LOCK_JSON.read_text(encoding="utf-8"))
    base, reranker, _ = load_models()
    pos, ood = data.get("answerable", []), data.get("unanswerable", [])
    base_res, _ = run_baseline(base, pos + ood)
    out = {"phase": "FINAL", "baseline": {"answerable": answerable_metrics(base_res, pos) if pos else None,
                                          "ood": ood_metrics(base_res, ood) if ood else None}}
    if lock.get("selected"):
        ranked, _, _ = run_pool(base, reranker, pos + ood, lock["selected"]["candidate_pool"])
        gated = apply_gate(ranked, lock["selected"]["reranker_threshold"])
        out["proposed"] = {"answerable": answerable_metrics(gated, pos) if pos else None,
                           "ood": ood_metrics(gated, ood) if ood else None}
    path = RESULTS / f"rag_reranker_final_{datetime.now():%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str)[:3000])
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("dev", "validation", "final"), required=True)
    args = parser.parse_args()
    return {"dev": phase_dev, "validation": phase_validation, "final": phase_final}[args.phase]()


if __name__ == "__main__":
    raise SystemExit(main())
