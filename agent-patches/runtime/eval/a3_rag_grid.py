"""Choose the RAG score floor and margin by the pre-registered rule, then confirm.

Rule: eval/data/rag_threshold_selection_rule.md (hashed before this ran).
Production code is not edited; the floor is passed as `min_score` (raw-cosine
gate) and the margin as `hybrid_score_margin`.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.a3_rag_grid
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import app.rag.retriever as retriever_module
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import DEFAULT_TOP_K, RAGRetriever
from app.rag.storage import RAG_INDEX_V1 as DEFAULT_RAG_INDEX  # corpus v1 experiment
from app.rag.storage import RAGStore

DEV_POS = Path("evaluation/data/rag_cases.json")
DEV_NEG = Path("eval/data/rag_unanswerable_cases.json")
HOLDOUT = Path("eval/data/rag_threshold_holdout.json")
FLOORS = (0.84, 0.85, 0.86, 0.87, 0.88)
MARGINS = (0.01, 0.02, 0.03, 0.04)
PRODUCTION = (0.84, 0.02)


def evaluate(retriever, store, embedder, positives, negatives, floor, margin, health_ids):
    if True:  # margin passed explicitly (retriever refactor of 2026-09-30)
        per_pos, returned = {}, []
        for case in positives:
            results, _ = retriever.search(
                case["question"], limit=DEFAULT_TOP_K, min_score=floor, hybrid_score_margin=margin
            )
            ids = [r.chunk.source_id for r in results]
            gold = set(case["gold_source_ids"])
            per_pos[case["case_id"]] = next(
                (i for i, sid in enumerate(ids, start=1) if sid in gold), None
            )
            returned.append(len(results))
        blocked = [
            case["case_id"] for case in negatives
            if not retriever.search(
                case["question"], limit=DEFAULT_TOP_K, min_score=floor, hybrid_score_margin=margin
            )[0]
        ]
    ranks = list(per_pos.values())
    return {
        "min_score": floor,
        "margin": margin,
        "top1": sum(r == 1 for r in ranks),
        "top3": sum(r is not None and r <= 3 for r in ranks),
        "mrr": sum(1.0 / r for r in ranks if r) / len(ranks),
        "zero_results": sum(n == 0 for n in returned),
        "mean_passages": sum(returned) / len(returned),
        "neg_blocked": len(blocked),
        "neg_health_blocked": sum(c in health_ids for c in blocked),
        "neg_not_blocked": [c["case_id"] for c in negatives if c["case_id"] not in blocked],
        "ranks": per_pos,
    }


def main() -> int:
    store = RAGStore(DEFAULT_RAG_INDEX)
    embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    embedder.load()
    retriever = RAGRetriever(store, embedder)
    run_dir = Path("eval/results") / f"a3_rag_grid_{datetime.now():%Y%m%d_%H%M%S}"
    run_dir.mkdir(parents=True)

    dev_pos = json.loads(DEV_POS.read_text(encoding="utf-8"))["cases"]
    dev_neg_raw = json.loads(DEV_NEG.read_text(encoding="utf-8"))["cases"]
    dev_neg = [{"case_id": c["case_id"], "question": c["question"]} for c in dev_neg_raw]
    dev_health = {c["case_id"] for c in dev_neg_raw if c["kind"] == "health_out_of_corpus"}

    # Lowest best-gold raw cosine on dev positives, for the safety-gap tie-break.
    lowest_gold = min(
        max(h.score for h in store.search(embedder.encode([c["question"]], kind="query")[0], limit=110)
            if h.chunk.source_id in set(c["gold_source_ids"]))
        for c in dev_pos
    )

    grid = [
        evaluate(retriever, store, embedder, dev_pos, dev_neg, f, m, dev_health)
        for f in FLOORS for m in MARGINS
    ]
    base = next(g for g in grid if (g["min_score"], g["margin"]) == PRODUCTION)
    feasible = [
        g for g in grid
        if g["top1"] >= base["top1"] and g["top3"] >= base["top3"]
        and g["mrr"] >= base["mrr"] - 1e-9 and g["zero_results"] == 0
    ]
    feasible.sort(key=lambda g: (
        -g["neg_health_blocked"], -g["neg_blocked"],
        -(lowest_gold - g["min_score"]),
        g["margin"] != 0.02, -g["mrr"],
    ))
    chosen = feasible[0]

    holdout = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    h_pos, h_neg = holdout["answerable"], holdout["unanswerable"]
    h_ids = {c["case_id"] for c in h_neg}
    h_base = evaluate(retriever, store, embedder, h_pos, h_neg, *PRODUCTION, h_ids)
    base_hits = {c for c, r in h_base["ranks"].items() if r is not None and r <= 3}

    confirmation = []
    floor = chosen["min_score"]
    final = None
    while True:
        h = evaluate(retriever, store, embedder, h_pos, h_neg, floor, chosen["margin"], h_ids)
        lost = sorted(c for c in base_hits if not (h["ranks"][c] is not None and h["ranks"][c] <= 3))
        confirmation.append({**h, "lost_top3_vs_production": lost})
        if not lost or floor <= PRODUCTION[0]:
            final = (floor, chosen["margin"])
            break
        floor = round(floor - 0.01, 2)

    # Report-only: every floor at the chosen margin on held-out (not used to choose).
    holdout_report = [
        evaluate(retriever, store, embedder, h_pos, h_neg, f, chosen["margin"], h_ids)
        for f in FLOORS
    ]

    summary = {
        "rule": "eval/data/rag_threshold_selection_rule.md",
        "dev_lowest_best_gold_cosine": lowest_gold,
        "dev_production": base,
        "dev_grid": grid,
        "dev_feasible_order": [(g["min_score"], g["margin"]) for g in feasible],
        "dev_chosen": chosen,
        "holdout_production": h_base,
        "holdout_confirmation": confirmation,
        "final_choice": {"min_score": final[0], "margin": final[1]},
        "holdout_report_only": holdout_report,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"dev lowest best-gold cosine: {lowest_gold:.4f}")
    print("DEV floor margin top1 top3 mrr    zero passages negBlocked(health)")
    for g in grid:
        print(f"    {g['min_score']:.2f} {g['margin']:.2f}   {g['top1']:>3}  {g['top3']:>3} {g['mrr']:.4f} {g['zero_results']:>3}  "
              f"{g['mean_passages']:.2f}    {g['neg_blocked']:>2}/20 ({g['neg_health_blocked']}/14)")
    print("dev chosen:", (chosen["min_score"], chosen["margin"]))
    print("HOLDOUT production 0.84/0.02:",
          {k: h_base[k] for k in ("top1", "top3", "mrr", "zero_results", "neg_blocked")})
    for c in confirmation:
        print("HOLDOUT confirm", (c["min_score"], c["margin"]),
              {k: c[k] for k in ("top1", "top3", "mrr", "zero_results", "neg_blocked", "lost_top3_vs_production")})
    print("FINAL:", final)
    print("HOLDOUT report-only (chosen margin):")
    for h in holdout_report:
        print(f"    {h['min_score']:.2f} top1 {h['top1']} top3 {h['top3']} mrr {h['mrr']:.4f} zero {h['zero_results']} blocked {h['neg_blocked']}/16")
    print(f"Results: {run_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
