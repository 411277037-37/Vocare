"""Embed health questions and retrieve the best source passages."""

from __future__ import annotations

import dataclasses
import math
import time
import re
from datetime import datetime

from .embedder import TextEmbedder
from .reranker import (
    PassageReranker,
    WindowFallbackReranker,
    reranker_passage,
    validate_scores,
)
from .schemas import SearchResult
from .storage import RAGIndexError, RAGStore


# Retrieval gating is split on purpose:
#   raw cosine >= DEFAULT_MIN_COSINE_SIMILARITY   (relevance gate, cosine only)
#   -> hybrid score = cosine + lexical bonus       (ranking only, never a gate)
#   -> keep hybrid >= best hybrid - DEFAULT_HYBRID_SCORE_MARGIN
#   -> at most DEFAULT_MAX_CHUNKS chunks
DEFAULT_MAX_CHUNKS = 5
# Margin 0.01-0.04 changed no Top-1/Top-3 hit in the 2026-09-30 grid; it only
# changes how many chunks are returned. 0.02 is kept.
DEFAULT_HYBRID_SCORE_MARGIN = 0.02
# Raw E5 cosine (multilingual-e5-small), compressed toward the high end.
# Production value 0.85. The 2026-09-30 re-selection experiment
# (eval/results/rag_cosine_threshold_lock_20260930.txt) reached 0.855, but that
# value is kept in the experiment record only. Answerable and out-of-corpus
# cosines overlap, so no value separates them fully.
DEFAULT_MIN_COSINE_SIMILARITY = 0.85

# Backward-compatible aliases. DEFAULT_MIN_SCORE is the *cosine* gate.
DEFAULT_TOP_K = DEFAULT_MAX_CHUNKS
DEFAULT_SCORE_MARGIN = DEFAULT_HYBRID_SCORE_MARGIN
DEFAULT_MIN_SCORE = DEFAULT_MIN_COSINE_SIMILARITY
_UNSET: object = object()

# Second stage (cross-encoder reranker + evidence gate): PRODUCTION since
# 2026-09-30 on corpus v2. Selected by eval/data/rag_v2_rerank_rule.md on DEV
# and confirmed once on the untouched held-out set
# (eval/results/rag_v2_rerank_choice_20260930.json). float16 and max_length 256
# are what brought latency within the limit. The earlier float32 / 512-token
# run failed latency and was not adopted.
USE_HEALTH_RAG_RERANKER = True
DEFAULT_RERANKER_CANDIDATE_POOL: int | None = 8
# Raw bge-reranker-v2-m3 logit (no sigmoid; not a probability). -1.8 belongs
# to the 220-char index (re-selected on DEV, confirmed once on held-out,
# eval/results/rag_v2_rechunk_choice_20260930.json); -3.1 was the value for
# the 700-char index and must not be used with the current one. Since 2026-10-25 (corpus v6.1) it is -2.6:
# re-selected on DEV with the 60 elder questions included and confirmed once on held-out
# (eval/data/rag_v6_1_rule.md, eval/results/rag_v6_1_choice_20261025.json); -1.8 left most colloquial
# elder questions unanswered although the corpus covers them.
DEFAULT_MIN_RERANKER_SCORE: float | None = -2.6
PRODUCTION_RERANKER_DTYPE = "float16"
PRODUCTION_RERANKER_MAX_LENGTH = 256
# Selective window fallback (eval/data/rag_v2_selective_rule.md): only when no
# candidate passes the evidence gate AND some pool candidate is truncated at
# max_length, rescore just the truncated candidates in windows. Off until the
# pre-registered DEV + held-out procedure adopts it.
USE_HEALTH_RAG_WINDOW_FALLBACK = False
_TEXT_ONLY = re.compile(r"[^0-9A-Za-z\u3400-\u9fff]+")


def _bigrams(text: str) -> set[str]:
    normalized = _TEXT_ONLY.sub("", text).lower()
    if len(normalized) < 2:
        return {normalized} if normalized else set()
    return {normalized[index : index + 2] for index in range(len(normalized) - 1)}


def _lexical_boost(question: str, result: SearchResult) -> float:
    """Small title/section/content tie-breaker; ranking only, never the gate."""
    query = _bigrams(question)
    if not query:
        return 0.0

    def overlap(value: str) -> float:
        return len(query & _bigrams(value)) / len(query)

    chunk = result.chunk
    return (
        0.05 * overlap(chunk.title)
        + 0.025 * overlap(chunk.section)
        + 0.01 * overlap(chunk.category)
        + 0.05 * overlap(chunk.content)
    )


class RAGRetriever:
    def __init__(self, store: RAGStore, embedder: TextEmbedder) -> None:
        self.store = store
        self.embedder = embedder
        # Stage timings of the most recent search, for evaluation only.
        self.last_timings: dict[str, float] = {}

    def contextualize(self, results: list[SearchResult]) -> list[SearchResult]:
        return self.store.contextualize(results)

    def search(
        self,
        question: str,
        *,
        limit: int = DEFAULT_MAX_CHUNKS,
        min_cosine_similarity: float | None | object = _UNSET,
        hybrid_score_margin: float | None = None,
        min_score: float | None | object = _UNSET,
        max_chunks_per_source: int | None = None,
        min_chunks: int = 0,
        categories: set[str] | None = None,
        include_expired: bool = False,
        now: datetime | None = None,
    ) -> tuple[list[SearchResult], float]:
        """Gate on raw cosine, then rank by hybrid score.

        Optional, off by default: ``max_chunks_per_source`` keeps at most that
        many chunks of one document (after sorting, before the margin), and
        ``min_chunks`` stops the margin from cutting below that many chunks
        that already passed the cosine gate.

        ``min_score`` is a deprecated alias of ``min_cosine_similarity``; both
        are raw-cosine gates. ``None`` disables the gate.
        """
        if min_cosine_similarity is not _UNSET and min_score is not _UNSET:
            raise ValueError("pass min_cosine_similarity or min_score, not both")
        gate = (
            min_cosine_similarity
            if min_cosine_similarity is not _UNSET
            else min_score
            if min_score is not _UNSET
            else DEFAULT_MIN_COSINE_SIMILARITY
        )
        margin = (
            DEFAULT_HYBRID_SCORE_MARGIN
            if hybrid_score_margin is None
            else hybrid_score_margin
        )
        if margin < 0:
            raise ValueError("hybrid_score_margin cannot be negative")
        if limit < 1:
            raise ValueError("limit must be at least 1")
        if max_chunks_per_source is not None and max_chunks_per_source < 1:
            raise ValueError("max_chunks_per_source must be at least 1")
        if min_chunks < 0:
            raise ValueError("min_chunks cannot be negative")
        question = question.strip()
        if not question:
            raise ValueError("question cannot be blank")
        metadata = self.store.metadata()
        indexed_model = metadata.get("embedding_model")
        if not indexed_model:
            raise RAGIndexError("RAG index is empty. Run `python -m app.rag.cli build` first.")
        if indexed_model != self.embedder.model_name:
            raise RAGIndexError(
                f"Index uses {indexed_model}, but retriever uses {self.embedder.model_name}"
            )

        started = time.perf_counter()
        vector = self.embedder.encode([question], kind="query")[0]
        embedded = time.perf_counter()
        candidates = self.store.search(
            vector,
            limit=max(limit * 4, 20),
            categories=categories,
            include_expired=include_expired,
            now=now,
        )
        searched = time.perf_counter()
        # 1. Relevance gate: raw cosine only. The lexical bonus does not exist
        #    yet, so it cannot admit a chunk that failed here.
        if gate is not None:
            candidates = [
                result
                for result in candidates
                if result.cosine_similarity >= gate
            ]
        # 2. Ranking: hybrid score, computed only for chunks that passed.
        results = []
        for result in candidates:
            bonus = _lexical_boost(question, result)
            results.append(
                SearchResult(
                    chunk=result.chunk,
                    score=result.cosine_similarity + bonus,
                    cosine_similarity=result.cosine_similarity,
                    lexical_bonus=bonus,
                )
            )
        results.sort(key=lambda result: result.hybrid_score, reverse=True)
        if max_chunks_per_source is not None:
            per_source: dict[str, int] = {}
            diverse = []
            for result in results:
                seen = per_source.get(result.chunk.source_id, 0)
                if seen < max_chunks_per_source:
                    diverse.append(result)
                    per_source[result.chunk.source_id] = seen + 1
            results = diverse
        if results:
            # 3. Do not dilute a strong match with merely high-background E5
            #    scores. E5 scores are compressed, so a small hybrid-score gap
            #    is meaningful in this fixed, small corpus.
            cutoff = results[0].hybrid_score - margin
            within = [result for result in results if result.hybrid_score >= cutoff]
            # The list is sorted, so both are prefixes of it.
            results = within if len(within) >= min_chunks else results[:min_chunks]
        # 4. Chunk cap.
        results = results[:limit]
        finished = time.perf_counter()
        self.last_timings = {
            "embedding_ms": (embedded - started) * 1000,
            "vector_search_ms": (searched - embedded) * 1000,
            "gate_and_hybrid_ms": (finished - searched) * 1000,
            "total_ms": (finished - started) * 1000,
        }
        return results, (finished - started) * 1000


class RerankedRAGRetriever:
    """Cosine gate -> hybrid pool -> cross-encoder -> evidence gate -> top-K.

    Same ``search`` interface as ``RAGRetriever``. The 0.02 hybrid margin is
    not applied before reranking, so the reranker sees the whole pool. Scores
    are added in ``reranker_score``; cosine, lexical bonus and hybrid score are
    carried through unchanged.
    """

    def __init__(
        self,
        base: RAGRetriever,
        reranker: PassageReranker,
        *,
        candidate_pool: int,
        min_reranker_score: float | None,
        final_top_k: int = DEFAULT_MAX_CHUNKS,
        window_fallback: bool = False,
    ) -> None:
        if candidate_pool < 1:
            raise ValueError("candidate_pool must be at least 1")
        if final_top_k < 1:
            raise ValueError("final_top_k must be at least 1")
        self.base = base
        self.reranker = reranker
        self.candidate_pool = candidate_pool
        self.min_reranker_score = min_reranker_score
        self.final_top_k = final_top_k
        if window_fallback and not (
            callable(getattr(reranker, "is_truncated", None))
            and callable(getattr(reranker, "score_windowed", None))
        ):
            raise ValueError("window_fallback needs a reranker with is_truncated/score_windowed")
        if window_fallback and min_reranker_score is None:
            raise ValueError("window_fallback needs an evidence threshold")
        self.window_fallback = window_fallback
        self.last_timings: dict[str, float] = {}
        self.last_evidence_insufficient = False
        self.last_fallback: dict[str, object] = {}

    @property
    def store(self) -> RAGStore:
        return self.base.store

    @property
    def embedder(self) -> TextEmbedder:
        return self.base.embedder

    def contextualize(self, results: list[SearchResult]) -> list[SearchResult]:
        return self.base.contextualize(results)

    def search_followup(
        self, question: str, *, focus_question: str,
        limit: int = DEFAULT_MAX_CHUNKS,
        min_cosine_similarity: float | None | object = _UNSET,
    ) -> tuple[list[SearchResult], float]:
        """Keep the current turn's subject visible among already-gated passages."""
        return self.search(question, limit=limit, min_cosine_similarity=min_cosine_similarity,
                           focus_question=focus_question)

    def search(
        self,
        question: str,
        *,
        limit: int = DEFAULT_MAX_CHUNKS,
        min_cosine_similarity: float | None | object = _UNSET,
        min_score: float | None | object = _UNSET,
        categories: set[str] | None = None,
        include_expired: bool = False,
        now: datetime | None = None,
        focus_question: str | None = None,
    ) -> tuple[list[SearchResult], float]:
        started = time.perf_counter()
        gate_kwargs: dict[str, object] = {}
        if min_cosine_similarity is not _UNSET:
            gate_kwargs["min_cosine_similarity"] = min_cosine_similarity
        if min_score is not _UNSET:
            gate_kwargs["min_score"] = min_score
        # Stage 1: cosine gate + hybrid ranking, pool of N, no margin cut.
        candidates, _ = self.base.search(
            question,
            limit=self.candidate_pool,
            hybrid_score_margin=math.inf,
            categories=categories,
            include_expired=include_expired,
            now=now,
            **gate_kwargs,
        )
        first_stage = dict(self.base.last_timings)
        self.last_evidence_insufficient = False
        self.last_fallback = {"baseline_evidence_found": False, "truncated_candidates_count": 0,
                              "fallback_triggered": False, "fallback_window_count": 0,
                              "baseline_latency_ms": 0.0, "fallback_extra_latency_ms": 0.0}
        if not candidates:
            self.last_timings = {**first_stage, "reranker_ms": 0.0,
                                 "candidate_count": 0.0,
                                 "total_ms": (time.perf_counter() - started) * 1000}
            self.last_fallback["baseline_latency_ms"] = self.last_timings["total_ms"]
            return [], self.last_timings["total_ms"]

        # Stage 2: cross-encoder. A failure raises; no fallback score is used.
        rerank_started = time.perf_counter()
        scores = validate_scores(
            self.reranker.score(question.strip(), [reranker_passage(r.chunk) for r in candidates]),
            len(candidates),
        )
        rerank_ms = (time.perf_counter() - rerank_started) * 1000
        reranked = [
            dataclasses.replace(result, reranker_score=score)
            for result, score in zip(candidates, scores, strict=True)
        ]
        reranked.sort(key=lambda r: (r.reranker_score, r.hybrid_score), reverse=True)
        threshold = self.min_reranker_score
        baseline_found = threshold is None or reranked[0].reranker_score >= threshold
        self.last_fallback["baseline_evidence_found"] = baseline_found
        self.last_fallback["baseline_latency_ms"] = (time.perf_counter() - started) * 1000

        # Optional selective window fallback: only when stage 2 found no
        # evidence; only truncated candidates are rescored, the rest keep
        # their stage-2 score. Accepted queries never reach this branch.
        fallback_ms = 0.0
        if self.window_fallback and not baseline_found:
            fallback_started = time.perf_counter()
            reranked = self._window_fallback(question.strip(), reranked)
            fallback_ms = (time.perf_counter() - fallback_started) * 1000
            self.last_fallback["fallback_extra_latency_ms"] = fallback_ms

        # Stage 3: evidence gate on the best reranker score, then top-K.
        if threshold is not None and reranked[0].reranker_score < threshold:
            self.last_evidence_insufficient = True
            kept: list[SearchResult] = []
        else:
            passed = [
                r for r in reranked if threshold is None or r.reranker_score >= threshold
            ]
            if focus_question:
                # A short follow-up can name a location/activity that the
                # completed health question otherwise overwhelms. Only rank
                # passages that passed both gates; never admit a keyword hit.
                passed.sort(key=lambda r: (_lexical_boost(focus_question, r),
                                            r.reranker_score, r.hybrid_score), reverse=True)
            kept = passed[: min(limit, self.final_top_k)]
        total_ms = (time.perf_counter() - started) * 1000
        self.last_timings = {**first_stage, "reranker_ms": rerank_ms,
                             "fallback_ms": fallback_ms,
                             "candidate_count": float(len(candidates)), "total_ms": total_ms}
        return kept, total_ms

    def _window_fallback(self, question: str, reranked: list[SearchResult]) -> list[SearchResult]:
        reranker: WindowFallbackReranker = self.reranker  # type: ignore[assignment]
        passages = [reranker_passage(r.chunk) for r in reranked]
        truncated = [i for i, passage in enumerate(passages) if reranker.is_truncated(question, passage)]
        self.last_fallback["truncated_candidates_count"] = len(truncated)
        if not truncated:
            return reranked
        self.last_fallback["fallback_triggered"] = True
        scores = validate_scores(
            reranker.score_windowed(question, [passages[i] for i in truncated]), len(truncated)
        )
        counts = getattr(reranker, "last_window_counts", None)
        self.last_fallback["fallback_window_count"] = (
            int(sum(counts)) if counts is not None and len(counts) == len(truncated) else len(truncated)
        )
        updated = list(reranked)
        for index, score in zip(truncated, scores, strict=True):
            updated[index] = dataclasses.replace(updated[index], reranker_score=score)
        updated.sort(key=lambda r: (r.reranker_score, r.hybrid_score), reverse=True)
        return updated


def build_health_rag_retriever(
    store: RAGStore,
    embedder: TextEmbedder,
    *,
    use_reranker: bool = USE_HEALTH_RAG_RERANKER,
    reranker: PassageReranker | None = None,
    candidate_pool: int | None = None,
    min_reranker_score: float | None = None,
    window_fallback: bool = USE_HEALTH_RAG_WINDOW_FALLBACK,
) -> RAGRetriever | RerankedRAGRetriever:
    """Production RAG retriever. ``use_reranker=False`` is exactly the baseline."""
    base = RAGRetriever(store, embedder)
    if not use_reranker:
        return base
    pool = candidate_pool if candidate_pool is not None else DEFAULT_RERANKER_CANDIDATE_POOL
    threshold = (
        min_reranker_score if min_reranker_score is not None else DEFAULT_MIN_RERANKER_SCORE
    )
    if pool is None or threshold is None:
        raise ValueError(
            "The reranker has no selected candidate pool / evidence threshold; "
            "run eval.rag_reranker_eval before enabling it"
        )
    if reranker is None:
        from .reranker import CrossEncoderReranker

        reranker = CrossEncoderReranker(
            dtype=PRODUCTION_RERANKER_DTYPE, max_length=PRODUCTION_RERANKER_MAX_LENGTH
        )
    return RerankedRAGRetriever(
        base, reranker, candidate_pool=pool, min_reranker_score=threshold,
        window_fallback=window_fallback,
    )
