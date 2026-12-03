"""A3: health-education retrieval with the production retriever defaults.

`evaluation/rag.py` scores with `limit=3`; production (`AgentExecutor`) calls
`RAGRetriever.search` with `limit=DEFAULT_TOP_K` (5), `min_score=DEFAULT_MIN_SCORE`
(0.84), and the retriever itself applies the 0.02 score-margin cut. This script
uses exactly those production defaults. Hit definition is unchanged from
`evaluation/rag.py`: the first returned chunk whose source_id is a gold source.
MRR is computed over the returned list (at most 5 chunks).

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.a3_rag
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
    USE_HEALTH_RAG_RERANKER,
    build_health_rag_retriever,
)
from app.rag.storage import DEFAULT_RAG_INDEX, RAGStore

CASES = Path("evaluation/data/rag_cases.json")


def main() -> int:
    cases = json.loads(CASES.read_text(encoding="utf-8"))["cases"]
    store = RAGStore(DEFAULT_RAG_INDEX)
    embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    embedder.load()
    # Production retrieval pipeline (cosine gate + hybrid pool + reranker when enabled).
    retriever = build_health_rag_retriever(store, embedder)
    run_dir = Path("eval/results") / f"a3_rag_{datetime.now():%Y%m%d_%H%M%S}"
    run_dir.mkdir(parents=True)

    records = []
    for case in cases:
        results, _ms = retriever.search(case["question"], limit=DEFAULT_TOP_K)  # production defaults
        ids = [result.chunk.source_id for result in results]
        gold = set(case["gold_source_ids"])
        rank = next((i for i, sid in enumerate(ids, start=1) if sid in gold), None)
        records.append(
            {
                "case_id": case["case_id"],
                "question": case["question"],
                "gold_source_ids": case["gold_source_ids"],
                "returned_count": len(results),
                "retrieved": [
                    {"rank": i, "source_id": r.chunk.source_id,
                     "title": r.chunk.title, "score": r.score}
                    for i, r in enumerate(results, start=1)
                ],
                "hit_rank": rank,
                "top1": rank == 1,
                "top3": rank is not None and rank <= 3,
                "reciprocal_rank": 1.0 / rank if rank else 0.0,
            }
        )

    n = len(records)
    summary = {
        "config": {
            "cases_path": str(CASES.resolve()),
            "index": str(Path(DEFAULT_RAG_INDEX).resolve()),
            "index_metadata": store.metadata(),
            "embedding_model": embedder.model_name,
            "device": embedder.device,
            "limit": DEFAULT_TOP_K,
            "min_score": DEFAULT_MIN_SCORE,
            "score_margin": DEFAULT_SCORE_MARGIN,
            "reranker_enabled": USE_HEALTH_RAG_RERANKER,
            "retriever": type(retriever).__name__,
        },
        "n": n,
        "top1_hits": sum(r["top1"] for r in records),
        "top3_hits": sum(r["top3"] for r in records),
        "top1_rate": sum(r["top1"] for r in records) / n,
        "top3_rate": sum(r["top3"] for r in records) / n,
        "mrr": sum(r["reciprocal_rank"] for r in records) / n,
        "zero_result_cases": [r["case_id"] for r in records if r["returned_count"] == 0],
        "returned_count": {
            "min": min(r["returned_count"] for r in records),
            "median": statistics.median(r["returned_count"] for r in records),
            "max": max(r["returned_count"] for r in records),
            "all": [r["returned_count"] for r in records],
        },
        "misses_or_not_top1": [
            {k: r[k] for k in ("case_id", "question", "gold_source_ids", "hit_rank", "retrieved")}
            for r in records
            if not r["top1"]
        ],
    }
    (run_dir / "raw.json").write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("n", "top1_hits", "top3_hits", "top1_rate", "top3_rate", "mrr", "zero_result_cases", "returned_count")}, ensure_ascii=False))
    print(f"Results: {run_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
