"""Health Education RAG gating: raw-cosine relevance gate, then hybrid ranking.

Chunk embeddings are [c, sqrt(1 - c^2)] against a query of [1, 0], so each
chunk's raw cosine is exactly c. The lexical bonus comes from the production
`_lexical_boost` (title/section/category/content bigram overlap).
"""

from __future__ import annotations

import asyncio
import math

import numpy as np
import pytest

from app.agent.executor import RAG_NO_EVIDENCE_REPLY, AgentExecutor
from app.llm.provider import LLMProvider, LLMReply
from app.rag import retriever as retriever_module
from app.rag.retriever import (
    DEFAULT_HYBRID_SCORE_MARGIN,
    DEFAULT_MAX_CHUNKS,
    DEFAULT_MIN_COSINE_SIMILARITY,
    DEFAULT_MIN_SCORE,
    DEFAULT_SCORE_MARGIN,
    DEFAULT_TOP_K,
    RAGRetriever,
)
from app.rag.schemas import RAGChunk, SearchResult
from app.rag.storage import RAGStore


QUESTION = "長輩要怎麼預防跌倒"
NEUTRAL = "無關內容文字"


class QueryEmbedder:
    model_name = "fake-e5"
    device = "cpu"

    def encode(self, texts, *, kind):
        return np.asarray([[1.0, 0.0] for _ in texts], dtype=np.float32)


def _chunk(index: int, *, text: str = NEUTRAL) -> RAGChunk:
    return RAGChunk(
        chunk_id=f"s{index}:000",
        source_id=f"s{index}",
        title=text,
        category="其他",
        section="段落",
        content=text,
        source_url=f"https://example.test/{index}",
        organization="測試",
        revision_date="2026-01-01",
        position=0,
    )


def _retriever(tmp_path, chunks_and_cosines) -> RAGRetriever:
    chunks = [chunk for chunk, _ in chunks_and_cosines]
    embeddings = np.asarray(
        [[c, math.sqrt(max(0.0, 1.0 - c * c))] for _, c in chunks_and_cosines],
        dtype=np.float32,
    )
    store = RAGStore(tmp_path / "rag.sqlite3")
    store.replace_index(chunks, embeddings, embedding_model="fake-e5", document_count=len(chunks))
    return RAGRetriever(store, QueryEmbedder())


# --------------------------------------------------------------------------
# Configuration names
# --------------------------------------------------------------------------


def test_settings_have_explicit_names_and_backward_compatible_aliases() -> None:
    assert DEFAULT_MAX_CHUNKS == 5
    assert DEFAULT_HYBRID_SCORE_MARGIN == 0.02
    assert DEFAULT_TOP_K == DEFAULT_MAX_CHUNKS
    assert DEFAULT_SCORE_MARGIN == DEFAULT_HYBRID_SCORE_MARGIN
    # The old name is the cosine gate, never a hybrid threshold.
    assert DEFAULT_MIN_SCORE == DEFAULT_MIN_COSINE_SIMILARITY


def test_production_cosine_gate_is_0_85() -> None:
    # Configuration check only. The gating tests below pass their own gate
    # explicitly; 0.855 exists only in the 2026-09-30 experiment record.
    assert DEFAULT_MIN_COSINE_SIMILARITY == 0.85


# --------------------------------------------------------------------------
# 1 / 3. The lexical bonus can neither pass nor re-admit a chunk
# --------------------------------------------------------------------------


def test_low_cosine_chunk_is_gated_out_even_with_a_high_lexical_bonus(tmp_path) -> None:
    retriever = _retriever(
        tmp_path,
        [(_chunk(1, text=QUESTION), 0.80), (_chunk(2), 0.86)],
    )

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert [r.chunk.source_id for r in results] == ["s2"]


def test_lexical_bonus_cannot_readmit_a_chunk_below_the_gate(tmp_path) -> None:
    # 0.84 cosine + a large bonus is a hybrid score well above 0.85, but the
    # gate is on cosine, so nothing passes.
    retriever = _retriever(tmp_path, [(_chunk(1, text=QUESTION), 0.84)])
    ungated, _ = retriever.search(QUESTION, min_cosine_similarity=None)
    assert ungated[0].hybrid_score > 0.85

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert results == []


def test_every_returned_chunk_passed_the_cosine_gate(tmp_path) -> None:
    pairs = [(_chunk(i, text=QUESTION if i % 2 else NEUTRAL), c)
             for i, c in enumerate((0.80, 0.83, 0.849, 0.85, 0.86, 0.88), start=1)]
    retriever = _retriever(tmp_path, pairs)

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85, hybrid_score_margin=1.0)

    assert results
    assert all(r.cosine_similarity >= 0.85 for r in results)
    assert {r.chunk.source_id for r in results} == {"s4", "s5", "s6"}


# --------------------------------------------------------------------------
# 2. After the gate, the lexical bonus may reorder
# --------------------------------------------------------------------------


def test_lexical_bonus_reorders_chunks_that_passed_the_gate(tmp_path) -> None:
    retriever = _retriever(
        tmp_path,
        [(_chunk(1), 0.87), (_chunk(2, text=QUESTION), 0.86)],
    )

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85, hybrid_score_margin=1.0)

    assert [r.chunk.source_id for r in results] == ["s2", "s1"]
    assert results[0].cosine_similarity < results[1].cosine_similarity
    assert results[0].hybrid_score > results[1].hybrid_score


# --------------------------------------------------------------------------
# 4. Hybrid-score margin
# --------------------------------------------------------------------------


def test_hybrid_margin_keeps_only_chunks_close_to_the_best(tmp_path) -> None:
    retriever = _retriever(
        tmp_path,
        [(_chunk(1), 0.900), (_chunk(2), 0.885), (_chunk(3), 0.870)],
    )

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert [r.chunk.source_id for r in results] == ["s1", "s2"]
    best = results[0].hybrid_score
    assert all(best - r.hybrid_score <= DEFAULT_HYBRID_SCORE_MARGIN + 1e-9 for r in results)


def test_hybrid_margin_uses_the_hybrid_score_not_the_cosine(tmp_path) -> None:
    # s1 has the best cosine (0.90); s2 (0.87) has a large lexical bonus and
    # the best hybrid score. A cosine margin would keep s1; the hybrid margin
    # keeps s2 and drops s1, which is more than 0.02 below s2's hybrid score.
    retriever = _retriever(
        tmp_path,
        [(_chunk(1), 0.90), (_chunk(2, text=QUESTION), 0.87)],
    )

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert [r.chunk.source_id for r in results] == ["s2"]
    ungated, _ = retriever.search(QUESTION, min_cosine_similarity=0.85, hybrid_score_margin=1.0)
    by_id = {r.chunk.source_id: r for r in ungated}
    assert by_id["s1"].cosine_similarity > by_id["s2"].cosine_similarity
    assert by_id["s2"].hybrid_score - by_id["s1"].hybrid_score > DEFAULT_HYBRID_SCORE_MARGIN


# --------------------------------------------------------------------------
# 5. Maximum chunks
# --------------------------------------------------------------------------


def test_at_most_five_chunks_are_returned_by_default(tmp_path) -> None:
    retriever = _retriever(tmp_path, [(_chunk(i), 0.90) for i in range(1, 8)])

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert len(results) == DEFAULT_MAX_CHUNKS == 5


# --------------------------------------------------------------------------
# 6. Nothing passes the gate -> the Agent says the material is insufficient
# --------------------------------------------------------------------------


class ExplodingLLM(LLMProvider):
    async def generate(self, messages):
        raise AssertionError("no-evidence replies must not call the LLM")


def test_no_chunk_passing_the_gate_leads_to_the_no_evidence_reply(tmp_path) -> None:
    retriever = _retriever(tmp_path, [(_chunk(1, text=QUESTION), 0.80)])
    executor = AgentExecutor(
        llm=ExplodingLLM(),
        rag_retriever=retriever,
        rag_min_cosine_similarity=0.85,
    )
    plan = {
        "status": "ready",
        "route": "health_education",
        "decision": {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": True,
            "tool": None,
            "reason": "test",
        },
    }

    result = asyncio.run(executor.execute(QUESTION, plan))

    assert result.status == "no_evidence"
    assert result.text == RAG_NO_EVIDENCE_REPLY
    assert result.sources == ()


# --------------------------------------------------------------------------
# 7. Cosine and hybrid scores are separate fields and cannot be mixed
# --------------------------------------------------------------------------


def test_returned_results_keep_cosine_bonus_and_hybrid_apart(tmp_path) -> None:
    retriever = _retriever(
        tmp_path,
        [(_chunk(1, text=QUESTION), 0.86), (_chunk(2), 0.87)],
    )

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85, hybrid_score_margin=1.0)
    by_id = {r.chunk.source_id: r for r in results}

    assert by_id["s1"].cosine_similarity == pytest.approx(0.86, abs=1e-6)
    assert by_id["s2"].cosine_similarity == pytest.approx(0.87, abs=1e-6)
    assert by_id["s1"].lexical_bonus > 0
    assert by_id["s2"].lexical_bonus == 0
    for r in results:
        assert r.score == pytest.approx(r.cosine_similarity + r.lexical_bonus)
        assert r.hybrid_score == r.score


def test_store_results_are_pure_cosine(tmp_path) -> None:
    retriever = _retriever(tmp_path, [(_chunk(1, text=QUESTION), 0.86)])

    raw = retriever.store.search(np.asarray([1.0, 0.0], dtype=np.float32), limit=1)

    assert raw[0].lexical_bonus == 0.0
    assert raw[0].score == raw[0].cosine_similarity


def test_search_result_rejects_a_mixed_score() -> None:
    chunk = _chunk(1)
    with pytest.raises(ValueError, match="must not be mixed"):
        SearchResult(chunk=chunk, score=0.95, cosine_similarity=0.86, lexical_bonus=0.0)
    with pytest.raises(ValueError, match="explicit cosine"):
        SearchResult(chunk=chunk, score=0.95, lexical_bonus=0.09)
    legacy = SearchResult(chunk=chunk, score=0.9)
    assert legacy.cosine_similarity == 0.9 and legacy.lexical_bonus == 0.0


def test_min_score_is_an_alias_of_the_cosine_gate(tmp_path) -> None:
    retriever = _retriever(tmp_path, [(_chunk(1, text=QUESTION), 0.84), (_chunk(2), 0.86)])

    via_alias, _ = retriever.search(QUESTION, min_score=0.85)
    via_name, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert [r.chunk.source_id for r in via_alias] == [r.chunk.source_id for r in via_name] == ["s2"]
    with pytest.raises(ValueError, match="not both"):
        retriever.search(QUESTION, min_score=0.85, min_cosine_similarity=0.85)


def test_default_gate_is_the_production_cosine_threshold(tmp_path) -> None:
    just_below = DEFAULT_MIN_COSINE_SIMILARITY - 0.001
    retriever = _retriever(
        tmp_path,
        [(_chunk(1, text=QUESTION), just_below), (_chunk(2), DEFAULT_MIN_COSINE_SIMILARITY + 0.001)],
    )

    results, _ = retriever.search(QUESTION)

    assert [r.chunk.source_id for r in results] == ["s2"]
    assert retriever_module.DEFAULT_MIN_COSINE_SIMILARITY == DEFAULT_MIN_COSINE_SIMILARITY


# --------------------------------------------------------------------------
# Optional diversity / minimum-kept options (off by default)
# --------------------------------------------------------------------------


def _multi_chunk_retriever(tmp_path, spec) -> RAGRetriever:
    """spec: list of (source_index, position, cosine); chunks of one source share a source_id."""
    import dataclasses

    chunks = [dataclasses.replace(_chunk(src), chunk_id=f"s{src}:{pos:03d}", position=pos)
              for src, pos, _ in spec]
    emb = np.asarray([[c, math.sqrt(1 - c * c)] for *_, c in spec], dtype=np.float32)
    store = RAGStore(tmp_path / "rag.sqlite3")
    store.replace_index(chunks, emb, embedding_model="fake-e5", document_count=len({s for s, *_ in spec}))
    return RAGRetriever(store, QueryEmbedder())


def test_per_source_cap_lets_other_documents_through(tmp_path) -> None:
    retriever = _multi_chunk_retriever(
        tmp_path, [(1, 0, 0.93), (1, 1, 0.92), (1, 2, 0.91), (2, 0, 0.90)]
    )

    default, _ = retriever.search(QUESTION, hybrid_score_margin=1.0)
    capped, _ = retriever.search(QUESTION, hybrid_score_margin=1.0, max_chunks_per_source=2)

    assert [r.chunk.chunk_id for r in default] == ["s1:000", "s1:001", "s1:002", "s2:000"]
    assert [r.chunk.chunk_id for r in capped] == ["s1:000", "s1:001", "s2:000"]


def test_defaults_keep_the_existing_behaviour(tmp_path) -> None:
    retriever = _retriever(tmp_path, [(_chunk(1), 0.90), (_chunk(2), 0.85)])
    assert [r.chunk.source_id for r in retriever.search(QUESTION)[0]] == ["s1"]
    assert (retriever.search(QUESTION)[0]
            == retriever.search(QUESTION, max_chunks_per_source=None, min_chunks=0)[0])


def test_min_chunks_stops_the_margin_from_cutting_below_it(tmp_path) -> None:
    retriever = _retriever(tmp_path, [(_chunk(1), 0.95), (_chunk(2), 0.88), (_chunk(3), 0.86), (_chunk(4), 0.80)])

    kept, _ = retriever.search(QUESTION, min_chunks=3)

    assert [r.chunk.source_id for r in kept] == ["s1", "s2", "s3"]  # s4 fails the gate


def test_min_chunks_never_admits_chunks_below_the_cosine_gate(tmp_path) -> None:
    retriever = _retriever(tmp_path, [(_chunk(1), 0.95), (_chunk(2), 0.80)])

    kept, _ = retriever.search(QUESTION, min_chunks=3)

    assert [r.chunk.source_id for r in kept] == ["s1"]
