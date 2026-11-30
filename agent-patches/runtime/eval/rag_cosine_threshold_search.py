"""Select the Health Education RAG raw-cosine gate by a pre-registered rule.

Rule (hashed before this ran): eval/data/rag_cosine_threshold_rule.md
Pipeline: raw cosine >= T -> hybrid ranking -> hybrid margin 0.02 -> 5 chunks.
Production code is not edited here; T is passed as `min_cosine_similarity`.

DEV selects; VALIDATION only confirms the DEV choice via the fallback rule.
VALIDATION numbers for other T are written to the CSV for transparency and are
never read by the selection code.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_cosine_threshold_search
"""

from __future__ import annotations

import csv
import hashlib
import json
import platform
import statistics
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import (
    DEFAULT_HYBRID_SCORE_MARGIN,
    DEFAULT_MAX_CHUNKS,
    DEFAULT_MIN_COSINE_SIMILARITY,
    RAGRetriever,
)
from app.rag.storage import RAG_INDEX_V1 as DEFAULT_RAG_INDEX  # corpus v1 experiment
from app.rag.storage import RAGStore

RULE = Path("eval/data/rag_cosine_threshold_rule.md")
DEV_POS = Path("evaluation/data/rag_cases.json")
DEV_NEG = Path("eval/data/rag_unanswerable_cases.json")
VALIDATION = Path("eval/data/rag_threshold_holdout.json")
THRESHOLDS = [round(0.800 + 0.005 * i, 3) for i in range(21)]
CURRENT = 0.85  # production raw-cosine gate before this selection
STAMP = "20260930"
OUT_CSV = Path(f"eval/results/rag_cosine_threshold_search_{STAMP}.csv")
OUT_JSON = Path(f"eval/results/rag_cosine_threshold_search_{STAMP}.json")
OUT_LOCK = Path(f"eval/results/rag_cosine_threshold_lock_{STAMP}.txt")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rank_of(results, gold: set[str]) -> int | None:
    return next((i for i, r in enumerate(results, start=1) if r.chunk.source_id in gold), None)


def answerable_metrics(results_by_case, cases) -> dict:
    ranks = [rank_of(results_by_case[c["case_id"]], set(c["gold_source_ids"])) for c in cases]
    return {
        "top1": sum(r == 1 for r in ranks),
        "top3": sum(r is not None and r <= 3 for r in ranks),
        "mrr": sum(1.0 / r for r in ranks if r) / len(ranks),
        "no_result": sum(not results_by_case[c["case_id"]] for c in cases),
        "n": len(cases),
        "ranks": {c["case_id"]: r for c, r in zip(cases, ranks)},
    }


def ood_metrics(results_by_case, cases) -> dict:
    rejected = [c["case_id"] for c in cases if not results_by_case[c["case_id"]]]
    return {
        "rejected": len(rejected),
        "total": len(cases),
        "rejection_rate": len(rejected) / len(cases),
        "false_retrieval": len(cases) - len(rejected),
        "not_rejected": [c["case_id"] for c in cases if c["case_id"] not in rejected],
    }


def main() -> int:
    dev_pos = json.loads(DEV_POS.read_text(encoding="utf-8"))["cases"]
    dev_neg_all = json.loads(DEV_NEG.read_text(encoding="utf-8"))["cases"]
    dev_ood = [c for c in dev_neg_all if c["kind"] == "health_out_of_corpus"]
    dev_nonhealth = [c for c in dev_neg_all if c["kind"] == "non_health"]
    validation = json.loads(VALIDATION.read_text(encoding="utf-8"))
    val_pos, val_ood = validation["answerable"], validation["unanswerable"]

    store = RAGStore(DEFAULT_RAG_INDEX)
    embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    embedder.load()
    retriever = RAGRetriever(store, embedder)

    def run(cases, gate):
        return {
            c["case_id"]: retriever.search(
                c["question"],
                limit=DEFAULT_MAX_CHUNKS,
                min_cosine_similarity=gate,
                hybrid_score_margin=DEFAULT_HYBRID_SCORE_MARGIN,
            )[0]
            for c in cases
        }

    def run_hybrid_gate(cases, gate):
        # Counterfactual "hybrid >= gate" (the pipeline never worked this way):
        # ungated retrieval, then the hybrid threshold. Filtering a sorted list
        # by a score floor commutes with the margin and the chunk cap.
        ungated = run(cases, None)
        return {k: [r for r in v if r.hybrid_score >= gate] for k, v in ungated.items()}

    # ---- Raw cosine distributions (no gate, no bonus) --------------------
    def raw_cosines(cases, with_gold):
        rows = []
        for c in cases:
            hits = store.search(embedder.encode([c["question"]], kind="query")[0], limit=110)
            row = {"case_id": c["case_id"], "question": c["question"],
                   "top1_cosine": hits[0].cosine_similarity, "top1_source": hits[0].chunk.source_id}
            if with_gold:
                gold = set(c["gold_source_ids"])
                row["best_gold_cosine"] = max(h.cosine_similarity for h in hits if h.chunk.source_id in gold)
            rows.append(row)
        return rows

    dist = {
        "DEV": {"answerable": raw_cosines(dev_pos, True), "ood": raw_cosines(dev_ood, False),
                "non_health_supplementary": raw_cosines(dev_nonhealth, False)},
        "VALIDATION": {"answerable": raw_cosines(val_pos, True), "ood": raw_cosines(val_ood, False)},
    }

    def describe(values):
        return {"n": len(values), "min": min(values), "median": statistics.median(values),
                "max": max(values), "values_sorted": sorted(values)}

    dist_summary = {}
    for split, d in dist.items():
        ans_top1 = [r["top1_cosine"] for r in d["answerable"]]
        ans_gold = [r["best_gold_cosine"] for r in d["answerable"]]
        ood_top1 = [r["top1_cosine"] for r in d["ood"]]
        dist_summary[split] = {
            "answerable_top1_cosine": describe(ans_top1),
            "answerable_best_gold_cosine": describe(ans_gold),
            "ood_top1_cosine": describe(ood_top1),
            "answerable_min_top1_cosine": min(ans_top1),
            "answerable_min_best_gold_cosine": min(ans_gold),
            "ood_max_top1_cosine": max(ood_top1),
            "overlap_top1": max(ood_top1) >= min(ans_top1),
            "overlap_gold": max(ood_top1) >= min(ans_gold),
            "ood_above_min_answerable_gold": sorted(
                r["case_id"] for r in d["ood"] if r["top1_cosine"] >= min(ans_gold)
            ),
        }
    all_values = [v for split in dist.values() for group in split.values()
                  for r in group for k, v in r.items() if k.endswith("cosine")]
    range_note = (
        "0.800-0.900 covers every observed raw cosine that matters"
        if 0.80 <= min(dist_summary["DEV"]["answerable_min_best_gold_cosine"],
                        dist_summary["VALIDATION"]["answerable_min_best_gold_cosine"]) <= 0.90
        else "observed cosines fall outside 0.800-0.900; range should be widened"
    )

    # ---- DEV selection (VALIDATION never read here) -----------------------
    dev_rows = {}
    for t in THRESHOLDS:
        dev_rows[t] = {
            "answerable": answerable_metrics(run(dev_pos, t), dev_pos),
            "ood": ood_metrics(run(dev_ood, t), dev_ood),
            "non_health": ood_metrics(run(dev_nonhealth, t), dev_nonhealth),
        }
    dev_current = dev_rows[CURRENT]["answerable"]
    feasible = [
        t for t in THRESHOLDS
        if dev_rows[t]["answerable"]["top1"] >= dev_current["top1"]
        and dev_rows[t]["answerable"]["top3"] >= dev_current["top3"]
        and dev_rows[t]["answerable"]["mrr"] >= dev_current["mrr"] - 1e-12
    ]
    best_reject = max(dev_rows[t]["ood"]["rejected"] for t in feasible)
    dev_choice = min(t for t in feasible if dev_rows[t]["ood"]["rejected"] == best_reject)

    # ---- VALIDATION confirmation with the pre-registered fallback --------
    val_current_results = run(val_pos, CURRENT)
    val_current = answerable_metrics(val_current_results, val_pos)
    answered_under_current = {k for k, v in val_current_results.items() if v}
    confirmation = []
    t = dev_choice
    while True:
        res = run(val_pos, t)
        m = answerable_metrics(res, val_pos)
        new_refusals = sorted(k for k in answered_under_current if not res[k])
        failed = (m["top1"] < val_current["top1"] or m["top3"] < val_current["top3"]
                  or m["mrr"] < val_current["mrr"] - 1e-12 or bool(new_refusals))
        confirmation.append({"threshold": t, "top1": m["top1"], "top3": m["top3"],
                             "mrr": m["mrr"], "no_result": m["no_result"],
                             "new_refusals_vs_current": new_refusals, "passed": not failed})
        if not failed or t <= THRESHOLDS[0]:
            break
        t = round(t - 0.005, 3)
    selected = t
    validation_passed = confirmation[-1]["passed"]

    # ---- Full table incl. VALIDATION (report only) ------------------------
    val_rows = {
        t: {"answerable": answerable_metrics(run(val_pos, t), val_pos),
            "ood": ood_metrics(run(val_ood, t), val_ood)}
        for t in THRESHOLDS
    }
    header = [
        "threshold", "dev_top1", "dev_top3", "dev_mrr", "dev_no_result",
        "dev_ood_rejected", "dev_ood_total", "dev_ood_rejection_rate", "dev_ood_false_retrieval",
        "dev_nonhealth_rejected", "dev_nonhealth_total",
        "validation_top1", "validation_top3", "validation_mrr", "validation_no_result",
        "validation_ood_rejected", "validation_ood_total", "validation_ood_rejection_rate",
        "validation_ood_false_retrieval", "dev_feasible", "dev_choice", "selected",
    ]
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        for t in THRESHOLDS:
            d, v = dev_rows[t], val_rows[t]
            w.writerow([
                f"{t:.3f}", d["answerable"]["top1"], d["answerable"]["top3"], f"{d['answerable']['mrr']:.6f}",
                d["answerable"]["no_result"], d["ood"]["rejected"], d["ood"]["total"],
                f"{d['ood']['rejection_rate']:.4f}", d["ood"]["false_retrieval"],
                d["non_health"]["rejected"], d["non_health"]["total"],
                v["answerable"]["top1"], v["answerable"]["top3"], f"{v['answerable']['mrr']:.6f}",
                v["answerable"]["no_result"], v["ood"]["rejected"], v["ood"]["total"],
                f"{v['ood']['rejection_rate']:.4f}", v["ood"]["false_retrieval"],
                t in feasible, t == dev_choice, t == selected,
            ])

    # ---- Before / after ---------------------------------------------------
    def snapshot(label, pos_results, ood_results, pos_cases, ood_cases):
        a = answerable_metrics(pos_results, pos_cases)
        o = ood_metrics(ood_results, ood_cases)
        return {"label": label, "top1": a["top1"], "top3": a["top3"], "mrr": a["mrr"],
                "no_result": a["no_result"], "ood_rejected": o["rejected"], "ood_total": o["total"],
                "ood_rejection_rate": o["rejection_rate"]}

    comparison = {}
    for split, pos, ood in (("DEV", dev_pos, dev_ood), ("VALIDATION", val_pos, val_ood)):
        comparison[split] = [
            snapshot("A_actual_current: raw cosine >= 0.85", run(pos, CURRENT), run(ood, CURRENT), pos, ood),
            snapshot("A_counterfactual: hybrid >= 0.85 (never deployed)",
                     run_hybrid_gate(pos, CURRENT), run_hybrid_gate(ood, CURRENT), pos, ood),
            snapshot(f"B_new: raw cosine >= {selected:.3f}", run(pos, selected), run(ood, selected), pos, ood),
        ]

    hashes = {str(p): sha(p) for p in (RULE, DEV_POS, DEV_NEG, VALIDATION, Path("app/rag/retriever.py"),
                                        Path("app/rag/schemas.py"), Path(DEFAULT_RAG_INDEX))}
    report = {
        "generated_at": datetime.now().astimezone().isoformat(),
        "git_commit": "not available: project is not a git repository",
        "hashes": hashes,
        "config": {"thresholds": THRESHOLDS, "hybrid_score_margin": DEFAULT_HYBRID_SCORE_MARGIN,
                   "max_chunks": DEFAULT_MAX_CHUNKS, "current_cosine_gate": CURRENT,
                   "production_constant_at_run": DEFAULT_MIN_COSINE_SIMILARITY,
                   "embedding_model": embedder.model_name, "device": embedder.device,
                   "index_metadata": store.metadata(), "python": platform.python_version()},
        "range_note": range_note,
        "distributions": dist_summary,
        "distribution_rows": dist,
        "dev_current": {k: dev_current[k] for k in ("top1", "top3", "mrr", "no_result")},
        "dev_feasible": feasible,
        "dev_best_ood_rejected": best_reject,
        "dev_choice": dev_choice,
        "validation_current": {k: val_current[k] for k in ("top1", "top3", "mrr", "no_result")},
        "validation_confirmation": confirmation,
        "validation_passed": validation_passed,
        "selected": selected,
        "comparison": comparison,
    }
    OUT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "RAG raw-cosine gate — final selection",
        f"generated_at: {report['generated_at']}",
        f"selected raw cosine threshold: {selected:.3f}",
        f"hybrid score margin: {DEFAULT_HYBRID_SCORE_MARGIN}",
        f"max chunks: {DEFAULT_MAX_CHUNKS}",
        f"selection rule: {RULE} (sha256 {hashes[str(RULE)]})",
        f"DEV choice: {dev_choice:.3f}; DEV feasible: {', '.join(f'{t:.3f}' for t in feasible)}",
        f"VALIDATION confirmation steps: {json.dumps(confirmation, ensure_ascii=False)}",
        f"VALIDATION passed: {validation_passed}",
        "",
        "Comparison (Top-1 / Top-3 / MRR / no-result / OOD rejected):",
    ]
    for split, rows in comparison.items():
        for r in rows:
            lines.append(f"  {split:<10} {r['label']:<52} {r['top1']}/{r['top3']}/{r['mrr']:.4f}/"
                         f"{r['no_result']}  OOD {r['ood_rejected']}/{r['ood_total']} ({r['ood_rejection_rate']:.4f})")
    lines += ["", "Raw cosine overlap:"]
    for split, s in dist_summary.items():
        lines.append(f"  {split}: answerable min top-1 {s['answerable_min_top1_cosine']:.4f}, "
                     f"answerable min best-gold {s['answerable_min_best_gold_cosine']:.4f}, "
                     f"OOD max top-1 {s['ood_max_top1_cosine']:.4f}, overlap={s['overlap_gold']}")
    lines += ["", f"git commit: {report['git_commit']}", "dataset / code sha256:"]
    lines += [f"  {k}: {v}" for k, v in hashes.items()]
    OUT_LOCK.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print("\n".join(lines))
    print("\nthreshold  DEV top1 top3 mrr    noRes oodRej | VALIDATION top1 top3 mrr    noRes oodRej")
    for t in THRESHOLDS:
        d, v = dev_rows[t], val_rows[t]
        mark = " <DEV" if t == dev_choice else ""
        mark += " <SELECTED" if t == selected else ""
        print(f"  {t:.3f}     {d['answerable']['top1']:>3}  {d['answerable']['top3']:>3} {d['answerable']['mrr']:.4f}"
              f"  {d['answerable']['no_result']:>3}  {d['ood']['rejected']:>2}/14 |"
              f"            {v['answerable']['top1']:>3}  {v['answerable']['top3']:>3} {v['answerable']['mrr']:.4f}"
              f"  {v['answerable']['no_result']:>3}  {v['ood']['rejected']:>2}/16{mark}")
    print(f"\n{range_note}\nCSV: {OUT_CSV}\nJSON: {OUT_JSON}\nLOCK: {OUT_LOCK}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
