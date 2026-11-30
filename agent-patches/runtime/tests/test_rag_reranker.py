"""Second-stage reranker + evidence gate for Health Education RAG (mocked model).

No model is downloaded: a scripted reranker returns fixed scores per chunk, so
these tests check the pipeline logic, not bge-reranker-v2-m3 itself.
"""

from __future__ import annotations

import asyncio
import math

import numpy as np
import pytest

from app.agent.executor import (
    RAG_NO_EVIDENCE_REPLY,
    AgentExecutionError,
    AgentExecutor,
)
from app.llm.provider import LLMProvider, LLMReply
from app.rag.context import build_rag_context
from app.rag.reranker import RerankerError, reranker_passage
from app.rag.retriever import (
    USE_HEALTH_RAG_RERANKER,
    RAGRetriever,
    RerankedRAGRetriever,
    build_health_rag_retriever,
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


class ScriptedReranker:
    """Score = scripted value per source id; records what it was asked."""

    model_name = "fake-reranker"

    def __init__(self, scores: dict[str, float]):
        self.scores = scores
        self.calls: list[list[str]] = []

    def score(self, query, passages):
        self.calls.append(list(passages))
        return [self.scores[p.split("\n", 1)[0]] for p in passages]


def _chunk(index: int, *, text: str = NEUTRAL) -> RAGChunk:
    # Title doubles as the scripted-score key (first line of the passage).
    return RAGChunk(
        chunk_id=f"s{index}:000", source_id=f"s{index}", title=f"s{index}|{text}",
        category="其他", section="段落", content=text,
        source_url=f"https://example.test/{index}", organization="測試",
        revision_date="2026-01-01", position=0,
    )


def _base(tmp_path, pairs) -> RAGRetriever:
    chunks = [c for c, _ in pairs]
    emb = np.asarray([[c, math.sqrt(max(0.0, 1 - c * c))] for _, c in pairs], dtype=np.float32)
    store = RAGStore(tmp_path / "rag.sqlite3")
    store.replace_index(chunks, emb, embedding_model="fake-e5", document_count=len(chunks))
    return RAGRetriever(store, QueryEmbedder())


def _scripted(pairs, scores):
    return ScriptedReranker({f"s{i}|{t}": scores[f"s{i}"] for i, t in pairs})


def _reranked(tmp_path, spec, scores, *, pool=10, threshold=0.0, top_k=5):
    """spec: list of (index, cosine, text)."""
    base = _base(tmp_path, [(_chunk(i, text=t), c) for i, c, t in spec])
    reranker = _scripted([(i, t) for i, _, t in spec], scores)
    return RerankedRAGRetriever(base, reranker, candidate_pool=pool,
                                min_reranker_score=threshold, final_top_k=top_k), reranker


def _seen_ids(reranker):
    return [p.split("|", 1)[0] for call in reranker.calls for p in call]


# 1-4. Cosine gate first; lexical bonus only ranks and cannot bypass it --------


def test_chunk_below_cosine_gate_never_reaches_the_reranker(tmp_path) -> None:
    retriever, reranker = _reranked(
        tmp_path,
        [(1, 0.80, QUESTION), (2, 0.86, NEUTRAL)],
        {"s1": 9.0, "s2": 1.0},
    )

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert _seen_ids(reranker) == ["s2"]
    assert [r.chunk.source_id for r in results] == ["s2"]


def test_lexical_bonus_orders_the_pool_but_cannot_bypass_the_gate(tmp_path) -> None:
    retriever, reranker = _reranked(
        tmp_path,
        [(1, 0.849, QUESTION), (2, 0.87, NEUTRAL), (3, 0.86, QUESTION)],
        {"s1": 9.0, "s2": 1.0, "s3": 1.0},
    )

    retriever.search(QUESTION, min_cosine_similarity=0.85)

    # s1 has the largest bonus but a cosine below 0.85; the pool order is by
    # hybrid score, so the lexically matching s3 comes before s2.
    assert _seen_ids(reranker) == ["s3", "s2"]


# 5-6. Reranker reorders; its score never overwrites cosine or hybrid ----------


def test_reranker_can_change_the_hybrid_order(tmp_path) -> None:
    retriever, _ = _reranked(
        tmp_path,
        [(1, 0.90, NEUTRAL), (2, 0.86, NEUTRAL)],
        {"s1": 0.5, "s2": 3.0},
    )

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert [r.chunk.source_id for r in results] == ["s2", "s1"]
    assert results[0].hybrid_score < results[1].hybrid_score


def test_reranker_score_is_a_separate_field(tmp_path) -> None:
    base = _base(tmp_path, [(_chunk(1, text=QUESTION), 0.86), (_chunk(2), 0.88)])
    plain, _ = base.search(QUESTION, min_cosine_similarity=0.85, hybrid_score_margin=math.inf)
    retriever = RerankedRAGRetriever(
        base, _scripted([(1, QUESTION), (2, NEUTRAL)], {"s1": 2.5, "s2": -1.0}),
        candidate_pool=10, min_reranker_score=None,
    )

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)
    before = {r.chunk.source_id: r for r in plain}

    for r in results:
        b = before[r.chunk.source_id]
        assert r.cosine_similarity == b.cosine_similarity
        assert r.lexical_bonus == b.lexical_bonus
        assert r.score == b.score == r.hybrid_score
        assert b.reranker_score is None
    assert {r.chunk.source_id: r.reranker_score for r in results} == {"s1": 2.5, "s2": -1.0}


def test_search_result_rejects_a_non_finite_reranker_score() -> None:
    with pytest.raises(ValueError, match="finite"):
        SearchResult(chunk=_chunk(1), score=0.9, reranker_score=math.nan)


# 7-9, 16. Evidence gate ----------------------------------------------------------


class RecordingLLM(LLMProvider):
    def __init__(self):
        self.calls = []

    async def generate(self, messages):
        self.calls.append(messages)
        return LLMReply("依資料說明 [1]", "fake-llm", 1.0)


def _rag_plan():
    return {"status": "ready", "route": "health_education",
            "decision": {"use_memory": False, "use_health_state": False,
                         "use_rag": True, "tool": None, "reason": "test"}}


def test_best_reranker_score_below_threshold_is_evidence_insufficient(tmp_path) -> None:
    retriever, _ = _reranked(
        tmp_path, [(1, 0.90, NEUTRAL), (2, 0.88, NEUTRAL)], {"s1": -2.0, "s2": -3.0},
        threshold=0.0,
    )

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert results == []
    assert retriever.last_evidence_insufficient is True


def test_evidence_insufficient_does_not_call_the_final_llm(tmp_path) -> None:
    retriever, _ = _reranked(tmp_path, [(1, 0.90, NEUTRAL)], {"s1": -2.0}, threshold=0.0)
    llm = RecordingLLM()
    executor = AgentExecutor(llm=llm, rag_retriever=retriever)

    result = asyncio.run(executor.execute(QUESTION, _rag_plan()))

    assert result.status == "no_evidence"
    assert result.text == RAG_NO_EVIDENCE_REPLY
    assert llm.calls == []


def test_only_chunks_that_pass_the_evidence_gate_reach_the_llm(tmp_path) -> None:
    retriever, _ = _reranked(
        tmp_path,
        [(1, 0.90, NEUTRAL), (2, 0.89, NEUTRAL), (3, 0.88, NEUTRAL)],
        {"s1": 3.0, "s2": -1.0, "s3": 1.0},
        threshold=0.0,
    )
    llm = RecordingLLM()
    executor = AgentExecutor(llm=llm, rag_retriever=retriever)

    result = asyncio.run(executor.execute(QUESTION, _rag_plan()))

    assert [s.chunk.source_id for s in result.sources] == ["s1", "s3"]
    system = llm.calls[0][0]["content"]
    assert "s1|" in system and "s3|" in system and "s2|" not in system


# 10-11. Final top-K and candidate pool --------------------------------------------


def test_followup_keeps_the_named_subject_without_changing_raw_results_or_gates(tmp_path) -> None:
    spec = [(i, 0.91 - i * 0.001, NEUTRAL) for i in range(1, 6)]
    spec += [(6, 0.90, "浴室中的測試資料"), (7, 0.80, "浴室中的低餘弦資料"),
             (8, 0.90, "浴室中的低重排分數資料")]
    scores = {f"s{i}": 5.0 - i * 0.1 for i in range(1, 6)}
    scores.update(s6=0.2, s7=9.0, s8=-1.0)
    retriever, reranker = _reranked(tmp_path, spec, scores, pool=8, threshold=0.0, top_k=5)
    raw, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)
    followed, _ = retriever.search_followup(QUESTION, focus_question="那浴室呢？",
                                           min_cosine_similarity=0.85)
    raw_again, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)
    assert [r.chunk.source_id for r in raw] == [f"s{i}" for i in range(1, 6)]
    assert raw_again == raw
    assert followed[0].chunk.source_id == "s6" and len(followed) == 5
    assert {r.chunk.source_id for r in followed}.isdisjoint({"s7", "s8"})
    assert "s7" not in _seen_ids(reranker)
    assert all(r.cosine_similarity >= 0.85 and r.reranker_score >= 0.0 for r in followed)


def test_final_top_k_caps_the_evidence(tmp_path) -> None:
    spec = [(i, 0.90 - i * 0.001, NEUTRAL) for i in range(1, 9)]
    retriever, _ = _reranked(tmp_path, spec, {f"s{i}": 1.0 for i in range(1, 9)}, top_k=5)

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert len(results) == 5


def test_candidate_pool_limits_what_the_reranker_sees(tmp_path) -> None:
    spec = [(i, 0.90 - i * 0.001, NEUTRAL) for i in range(1, 13)]
    retriever, reranker = _reranked(tmp_path, spec, {f"s{i}": 1.0 for i in range(1, 13)}, pool=8)

    retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert len(reranker.calls) == 1 and len(reranker.calls[0]) == 8


def test_hybrid_margin_is_not_applied_before_reranking(tmp_path) -> None:
    # 0.90 vs 0.85 is far outside the 0.02 margin, yet both reach the reranker.
    retriever, reranker = _reranked(
        tmp_path, [(1, 0.90, NEUTRAL), (2, 0.85, NEUTRAL)], {"s1": 1.0, "s2": 2.0}
    )

    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    assert sorted(_seen_ids(reranker)) == ["s1", "s2"]
    assert results[0].chunk.source_id == "s2"


# 12-13. Feature flag ---------------------------------------------------------


def test_flag_off_is_the_exact_baseline(tmp_path) -> None:
    spec = [(_chunk(1, text=QUESTION), 0.86), (_chunk(2), 0.88), (_chunk(3), 0.80)]
    store_dir = tmp_path
    base = _base(store_dir, spec)
    expected, _ = base.search(QUESTION)

    built = build_health_rag_retriever(base.store, base.embedder, use_reranker=False)
    actual, _ = built.search(QUESTION)

    assert type(built) is RAGRetriever
    assert actual == expected


def test_flag_on_uses_the_reranking_pipeline(tmp_path) -> None:
    base = _base(tmp_path, [(_chunk(1), 0.90)])
    reranker = _scripted([(1, NEUTRAL)], {"s1": 1.0})

    built = build_health_rag_retriever(
        base.store, base.embedder, use_reranker=True, reranker=reranker,
        candidate_pool=8, min_reranker_score=0.0,
    )
    results, _ = built.search(QUESTION)

    assert isinstance(built, RerankedRAGRetriever)
    assert results[0].reranker_score == 1.0


def test_flag_on_without_a_selected_threshold_is_refused(tmp_path, monkeypatch) -> None:
    import app.rag.retriever as retriever_module

    monkeypatch.setattr(retriever_module, "DEFAULT_MIN_RERANKER_SCORE", None)
    base = _base(tmp_path, [(_chunk(1), 0.90)])
    with pytest.raises(ValueError, match="no selected"):
        build_health_rag_retriever(base.store, base.embedder, use_reranker=True,
                                   reranker=_scripted([(1, NEUTRAL)], {"s1": 1.0}))


# 14. Reranker failures are explicit ------------------------------------------------


class BadReranker:
    model_name = "bad"

    def __init__(self, mode):
        self.mode = mode

    def score(self, query, passages):
        if self.mode == "raise":
            raise RerankerError("model crashed")
        if self.mode == "short":
            return [1.0] * (len(passages) - 1)
        return [math.nan] * len(passages)


@pytest.mark.parametrize("mode", ["raise", "short", "nan"])
def test_reranker_failure_raises_instead_of_using_a_wrong_score(tmp_path, mode) -> None:
    base = _base(tmp_path, [(_chunk(1), 0.90), (_chunk(2), 0.89)])
    retriever = RerankedRAGRetriever(base, BadReranker(mode), candidate_pool=8, min_reranker_score=0.0)

    with pytest.raises(RerankerError):
        retriever.search(QUESTION)


def test_reranker_failure_surfaces_as_a_failed_capability(tmp_path) -> None:
    base = _base(tmp_path, [(_chunk(1), 0.90)])
    retriever = RerankedRAGRetriever(base, BadReranker("raise"), candidate_pool=8, min_reranker_score=0.0)
    llm = RecordingLLM()

    with pytest.raises(AgentExecutionError, match="model crashed"):
        asyncio.run(AgentExecutor(llm=llm, rag_retriever=retriever).execute(QUESTION, _rag_plan()))
    assert llm.calls == []


# 15. Source attribution ----------------------------------------------------------


def test_source_numbering_follows_the_reranked_evidence(tmp_path) -> None:
    retriever, _ = _reranked(
        tmp_path, [(1, 0.90, NEUTRAL), (2, 0.86, NEUTRAL)], {"s1": 0.5, "s2": 3.0}
    )
    results, _ = retriever.search(QUESTION, min_cosine_similarity=0.85)

    context = build_rag_context(results)

    assert context.index("s2|") < context.index("s1|")
    assert "https://example.test/2" in context and "https://example.test/1" in context


def test_reranker_sees_title_section_and_content() -> None:
    chunk = _chunk(7, text="內文")
    assert reranker_passage(chunk) == "s7|內文\n段落\n內文"


def test_production_reranker_settings() -> None:
    import app.rag.retriever as retriever_module

    # Adopted 2026-09-30 by eval/data/rag_v2_rerank_rule.md (DEV + held-out).
    assert retriever_module.USE_HEALTH_RAG_RERANKER is True
    assert retriever_module.DEFAULT_MIN_COSINE_SIMILARITY == 0.85
    assert retriever_module.DEFAULT_RERANKER_CANDIDATE_POOL == 8
    # -1.8 from the 2026-09-30 re-chunk; -2.6 since 2026-10-25 (eval/data/rag_v6_1_rule.md).
    assert retriever_module.DEFAULT_MIN_RERANKER_SCORE == -2.6
    assert retriever_module.PRODUCTION_RERANKER_DTYPE == "float16"
    assert retriever_module.PRODUCTION_RERANKER_MAX_LENGTH == 256


def test_default_factory_builds_the_reranked_pipeline_without_loading(tmp_path) -> None:
    base = _base(tmp_path, [(_chunk(1), 0.90)])

    built = build_health_rag_retriever(base.store, base.embedder)

    assert isinstance(built, RerankedRAGRetriever)
    assert built.reranker.dtype == "float16" and built.reranker.max_length == 256
    assert built.reranker.device == "not-loaded"  # loads lazily / at voice preload


def test_production_index_is_the_v4_corpus_at_220_chars() -> None:
    from app.rag.chunker import DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_SIZE
    from app.rag.storage import DEFAULT_RAG_INDEX, RAG_INDEX_V2_C700

    # 220-char chunks since 2026-09-30 (eval/data/rag_v2_rechunk_rule.md): the threshold -1.8 is only
    # valid with this chunk size. Corpus v7.1 since 2026-11-11 (eval/data/rag_v7_1_rule.md).
    assert DEFAULT_RAG_INDEX.name == "health_education_v7_1_c220.sqlite3"
    assert (DEFAULT_CHUNK_SIZE, DEFAULT_CHUNK_OVERLAP) == (220, 44)
    assert RAG_INDEX_V2_C700.name == "health_education_v2.sqlite3"
