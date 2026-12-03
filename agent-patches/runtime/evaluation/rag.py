"""Measure Health RAG Top-1/Top-3 hit rate and reciprocal rank."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import DEFAULT_MIN_SCORE, RAGRetriever
from app.rag.storage import DEFAULT_RAG_INDEX, RAGIndexError, RAGStore

from .common import (
    append_jsonl,
    create_run_dir,
    iso_now,
    latency_statistics,
    wilson_interval,
    write_json,
    write_run_metadata,
)


DEFAULT_CASES = Path("evaluation/data/rag_cases.json")


def load_rag_cases(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    cases = payload.get("cases") if isinstance(payload, dict) else None
    if not isinstance(cases, list) or not cases:
        raise ValueError("RAG JSON must contain a non-empty cases array")
    for case in cases:
        if not isinstance(case.get("gold_source_ids"), list) or not case[
            "gold_source_ids"
        ]:
            raise ValueError(f"{case.get('case_id')} needs gold_source_ids")
    return cases


def evaluate_rag(
    *,
    cases_path: Path = DEFAULT_CASES,
    index_path: Path = DEFAULT_RAG_INDEX,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    device: str | None = None,
    min_score: float | None = DEFAULT_MIN_SCORE,
    output_root: Path = Path("evaluation/results"),
    retriever: Any | None = None,
) -> tuple[Path, dict[str, Any]]:
    cases = load_rag_cases(cases_path)
    run_dir = create_run_dir("rag", output_root)
    raw_path = run_dir / "raw.jsonl"
    resolved_retriever = retriever
    embedder = None
    if resolved_retriever is None:
        store = RAGStore(index_path)
        metadata = store.metadata()
        if metadata.get("embedding_model") != embedding_model:
            raise RAGIndexError(
                f"Index model is {metadata.get('embedding_model')!r}, expected {embedding_model!r}"
            )
        embedder = MultilingualE5Embedder(embedding_model, device=device)
        resolved_retriever = RAGRetriever(store, embedder)
    write_run_metadata(
        run_dir,
        metric="rag_top3_retrieval_hit_rate",
        configuration={
            "cases_path": str(cases_path.resolve()),
            "index_path": str(index_path.resolve()),
            "embedding_model": embedding_model,
            "requested_device": device,
            "top_k": 3,
            "min_score": min_score,
            "hit_definition": "at least one retrieved source_id is in gold_source_ids",
            "dataset_construction": (
                f"{len(cases)} manually labeled health queries with predefined "
                "acceptable gold source IDs."
            ),
            "warm_policy": (
                "The first successful query is reported as cold start; later "
                "successful queries form the warm retrieval distribution."
            ),
        },
    )

    top1_hit_count = 0
    top3_hit_count = 0
    reciprocal_ranks: list[float] = []
    hit_rank_counts: dict[str, int] = {"1": 0, "2": 0, "3": 0, "miss": 0}
    failures = 0
    latencies: list[float] = []
    for case in cases:
        started = time.perf_counter()
        record: dict[str, Any] = {
            "case_id": case["case_id"],
            "question": case["question"],
            "gold_source_ids": case["gold_source_ids"],
            "status": "ok",
            "recorded_at": iso_now(),
            "started_at_perf_counter": started,
        }
        try:
            results, internal_retrieval_ms = resolved_retriever.search(
                case["question"], limit=3, min_score=min_score
            )
            completed = time.perf_counter()
            retrieved_ids = [result.chunk.source_id for result in results]
            gold_ids = set(case["gold_source_ids"])
            hit_rank = next(
                (
                    rank
                    for rank, source_id in enumerate(retrieved_ids, start=1)
                    if source_id in gold_ids
                ),
                None,
            )
            top1_hit = hit_rank == 1
            top3_hit = hit_rank is not None
            reciprocal_rank = 1.0 / hit_rank if hit_rank is not None else 0.0
            latency_ms = (completed - started) * 1000
            record.update(
                {
                    "completed_at_perf_counter": completed,
                    "latency_ms": latency_ms,
                    "retriever_reported_ms": internal_retrieval_ms,
                    "retrieved": [
                        {
                            "rank": rank,
                            "source_id": result.chunk.source_id,
                            "chunk_id": result.chunk.chunk_id,
                            "title": result.chunk.title,
                            "section": result.chunk.section,
                            "score": result.score,
                        }
                        for rank, result in enumerate(results, start=1)
                    ],
                    "hit_rank": hit_rank,
                    "top1_hit": top1_hit,
                    "top3_hit": top3_hit,
                    # Keep the original field for downstream compatibility.
                    "hit": top3_hit,
                    "reciprocal_rank": reciprocal_rank,
                }
            )
            latencies.append(latency_ms)
            top1_hit_count += int(top1_hit)
            top3_hit_count += int(top3_hit)
            reciprocal_ranks.append(reciprocal_rank)
            hit_rank_counts[str(hit_rank) if hit_rank is not None else "miss"] += 1
        except Exception as exc:
            failures += 1
            reciprocal_ranks.append(0.0)
            hit_rank_counts["miss"] += 1
            completed = time.perf_counter()
            record.update(
                {
                    "status": "error",
                    "completed_at_perf_counter": completed,
                    "latency_ms": (completed - started) * 1000,
                    "hit_rank": None,
                    "top1_hit": False,
                    "top3_hit": False,
                    "hit": False,
                    "reciprocal_rank": 0.0,
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
            )
        append_jsonl(raw_path, record)

    summary = {
        "metric": "rag_top3_retrieval_hit_rate",
        "completed_at": iso_now(),
        "n": len(cases),
        # ``hits`` remains the Top-3 count for backward compatibility.
        "hits": top3_hit_count,
        "misses": len(cases) - top3_hit_count,
        "errors": failures,
        "top1_hits": top1_hit_count,
        "top1_hit_rate": top1_hit_count / len(cases),
        "top1_hit_rate_ci95": wilson_interval(top1_hit_count, len(cases)),
        "top3_hits": top3_hit_count,
        "top3_hit_rate": top3_hit_count / len(cases),
        "top3_hit_rate_ci95": wilson_interval(top3_hit_count, len(cases)),
        "mean_reciprocal_rank": sum(reciprocal_ranks) / len(cases),
        "hit_rank_counts": hit_rank_counts,
        "latency_ms": latency_statistics(latencies),
        "cold_start_latency_ms": latencies[0] if latencies else None,
        "warm_latency_ms": latency_statistics(latencies[1:]),
        "actual_embedding_device": getattr(embedder, "device", None),
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--index", type=Path, default=DEFAULT_RAG_INDEX)
    parser.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--device", choices=("mps", "cpu"))
    parser.add_argument("--min-score", type=float, default=DEFAULT_MIN_SCORE)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    run_dir, summary = evaluate_rag(
        cases_path=args.cases,
        index_path=args.index,
        embedding_model=args.embedding_model,
        device=args.device,
        min_score=args.min_score,
        output_root=args.output_root,
    )
    print(f"Results: {run_dir.resolve()}")
    print(
        f"Top-1 hit rate: {summary['top1_hits']}/{summary['n']} = "
        f"{summary['top1_hit_rate']:.4f}"
    )
    print(
        f"Top-3 hit rate: {summary['top3_hits']}/{summary['n']} = "
        f"{summary['top3_hit_rate']:.4f}"
    )
    print(f"MRR: {summary['mean_reciprocal_rank']:.4f}")
    return 0 if summary["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
