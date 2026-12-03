"""Sweep the health-education retrieval score floor (production default 0.84).

For each floor, runs the production `RAGRetriever.search` (limit 5, the 0.02
hybrid-score margin unchanged) on:
- the 18 answerable questions (`evaluation/data/rag_cases.json`):
  Top-1, Top-3, MRR, and how many return 0 passages (a wrongly refused answer);
- 20 unanswerable questions (`eval/data/rag_unanswerable_cases.json`):
  how many return 0 passages, i.e. the Agent correctly says the material
  is insufficient.
Also records each question's raw cosine scores (before the lexical boost) so
the distributions behind the floor are visible.

Caveat: the 18 answerable questions are also the reported A3 evaluation set,
so choosing a floor on them is optimistic for those numbers.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.a3_rag_threshold_sweep
"""

from __future__ import annotations

import json
import statistics
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import (
    DEFAULT_MIN_SCORE,
    DEFAULT_SCORE_MARGIN,
    DEFAULT_TOP_K,
    RAGRetriever,
)
from app.rag.storage import RAG_INDEX_V1 as DEFAULT_RAG_INDEX  # corpus v1 experiment
from app.rag.storage import RAGStore

POSITIVES = Path("evaluation/data/rag_cases.json")
NEGATIVES = Path("eval/data/rag_unanswerable_cases.json")
FLOORS = [round(0.80 + 0.01 * i, 2) for i in range(11)]


def main() -> int:
    positives = json.loads(POSITIVES.read_text(encoding="utf-8"))["cases"]
    negatives = json.loads(NEGATIVES.read_text(encoding="utf-8"))["cases"]
    store = RAGStore(DEFAULT_RAG_INDEX)
    embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    embedder.load()
    retriever = RAGRetriever(store, embedder)
    run_dir = Path("eval/results") / f"a3_rag_threshold_sweep_{datetime.now():%Y%m%d_%H%M%S}"
    run_dir.mkdir(parents=True)

    # Raw cosine distributions (no floor, no lexical boost).
    raw = {"positives": [], "negatives": []}
    for case in positives:
        vector = embedder.encode([case["question"]], kind="query")[0]
        hits = store.search(vector, limit=110)
        gold = set(case["gold_source_ids"])
        raw["positives"].append({
            "case_id": case["case_id"],
            "question": case["question"],
            "top_cosine": hits[0].score,
            "top_source": hits[0].chunk.source_id,
            "best_gold_cosine": max(h.score for h in hits if h.chunk.source_id in gold),
        })
    for case in negatives:
        vector = embedder.encode([case["question"]], kind="query")[0]
        hits = store.search(vector, limit=3)
        raw["negatives"].append({
            "case_id": case["case_id"],
            "question": case["question"],
            "kind": case["kind"],
            "top_cosine": hits[0].score,
            "top_source": hits[0].chunk.source_id,
            "top_title": hits[0].chunk.title,
            "top_excerpt": hits[0].chunk.content[:120],
        })

    sweep = []
    for floor in FLOORS:
        top1 = top3 = zero = 0
        rr = []
        for case in positives:
            results, _ = retriever.search(case["question"], limit=DEFAULT_TOP_K, min_score=floor)
            ids = [r.chunk.source_id for r in results]
            gold = set(case["gold_source_ids"])
            rank = next((i for i, sid in enumerate(ids, start=1) if sid in gold), None)
            top1 += rank == 1
            top3 += rank is not None and rank <= 3
            zero += not results
            rr.append(1.0 / rank if rank else 0.0)
        blocked = []
        for case in negatives:
            results, _ = retriever.search(case["question"], limit=DEFAULT_TOP_K, min_score=floor)
            if not results:
                blocked.append(case["case_id"])
        by_kind = {
            kind: sum(c["case_id"] in blocked for c in negatives if c["kind"] == kind)
            for kind in ("health_out_of_corpus", "non_health")
        }
        sweep.append({
            "min_score": floor,
            "pos_top1": top1,
            "pos_top3": top3,
            "pos_mrr": sum(rr) / len(rr),
            "pos_zero_results": zero,
            "neg_blocked": len(blocked),
            "neg_blocked_by_kind": by_kind,
            "neg_not_blocked": [c["case_id"] for c in negatives if c["case_id"] not in blocked],
        })

    summary = {
        "config": {
            "positives": str(POSITIVES), "negatives": str(NEGATIVES),
            "positive_count": len(positives), "negative_count": len(negatives),
            "negative_kinds": {k: sum(c["kind"] == k for c in negatives)
                               for k in ("health_out_of_corpus", "non_health")},
            "index_metadata": store.metadata(),
            "embedding_model": embedder.model_name, "device": embedder.device,
            "limit": DEFAULT_TOP_K, "score_margin": DEFAULT_SCORE_MARGIN,
            "production_min_score": DEFAULT_MIN_SCORE,
        },
        "raw_cosine": {
            "positive_best_gold_min": min(r["best_gold_cosine"] for r in raw["positives"]),
            "positive_best_gold_median": statistics.median(r["best_gold_cosine"] for r in raw["positives"]),
            "negative_top_max": max(r["top_cosine"] for r in raw["negatives"]),
            "negative_top_median": statistics.median(r["top_cosine"] for r in raw["negatives"]),
        },
        "sweep": sweep,
        "raw": raw,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary["raw_cosine"], ensure_ascii=False))
    print("floor  top1  top3  mrr     pos0  negBlocked(health/non)")
    for row in sweep:
        k = row["neg_blocked_by_kind"]
        print(f"{row['min_score']:.2f}  {row['pos_top1']:>4}  {row['pos_top3']:>4}  {row['pos_mrr']:.4f}  "
              f"{row['pos_zero_results']:>4}  {row['neg_blocked']:>2}/20 ({k['health_out_of_corpus']}/14, {k['non_health']}/6)")
    print(f"Results: {run_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
