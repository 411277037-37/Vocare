"""Selective window fallback for Health Education RAG (scripted reranker, no model).

Rule: eval/data/rag_v2_selective_rule.md. Stage 1 is exactly C'; the fallback
runs only when no candidate passes the evidence gate AND some candidate is
truncated, and then rescores only the truncated candidates.
"""

from __future__ import annotations

import asyncio
import math

import numpy as np
import pytest

from app.agent.executor import RAG_NO_EVIDENCE_REPLY, AgentExecutor
from app.llm.provider import LLMProvider, LLMReply
from app.rag.reranker import RerankerError, max_per_passage
from app.rag.retriever import (
    RAGRetriever,
    RerankedRAGRetriever,
    build_health_rag_retriever,
)
from app.rag.schemas import RAGChunk
from app.rag.storage import RAGStore


QUESTION = "長輩要怎麼預防跌倒"
T_R = -3.1


class QueryEmbedder:
    model_name = "fake-e5"
    device = "cpu"

    def encode(self, texts, *, kind):
        return np.asarray([[1.0, 0.0] for _ in texts], dtype=np.float32)


class FallbackReranker:
    """Normal score, truncation flag and window scores scripted per source id."""

    model_name = "fake-reranker"

    def __init__(self, normal, *, truncated=(), windows=None):
        self.normal = normal
        self.truncated = set(truncated)
        self.windows = windows or {}  # source id -> list of window scores
        self.normal_calls: list[list[str]] = []
        self.window_calls: list[list[str]] = []
        self.last_window_counts: list[int] = []

    @staticmethod
    def _sid(passage):
        return passage.split("|", 1)[0]

    def score(self, query, passages):
        self.normal_calls.append([self._sid(p) for p in passages])
        return [self.normal[self._sid(p)] for p in passages]

    def is_truncated(self, query, passage):
        return self._sid(passage) in self.truncated

    def score_windowed(self, query, passages):
        ids = [self._sid(p) for p in passages]
        self.window_calls.append(ids)
        owners, flat = [], []
        for index, sid in enumerate(ids):
            owners += [index] * len(self.windows[sid])
            flat += self.windows[sid]
        self.last_window_counts = [len(self.windows[sid]) for sid in ids]
        return max_per_passage(owners, flat, len(ids))


def _chunk(index: int) -> RAGChunk:
    return RAGChunk(
        chunk_id=f"s{index}:000", source_id=f"s{index}", title=f"s{index}|標題",
        category="其他", section="段落", content="無關內容文字",
        source_url=f"https://example.test/{index}", organization="測試",
        revision_date="2026-01-01", position=0,
    )


def _base(tmp_path, cosines) -> RAGRetriever:
    chunks = [_chunk(i) for i in range(1, len(cosines) + 1)]
    emb = np.asarray([[c, math.sqrt(1 - c * c)] for c in cosines], dtype=np.float32)
    store = RAGStore(tmp_path / "rag.sqlite3")
    store.replace_index(chunks, emb, embedding_model="fake-e5", document_count=len(chunks))
    return RAGRetriever(store, QueryEmbedder())


def _retriever(tmp_path, reranker, *, n=3, fallback=True):
    base = _base(tmp_path, [0.90 - 0.01 * i for i in range(n)])
    return RerankedRAGRetriever(base, reranker, candidate_pool=8, min_reranker_score=T_R,
                                window_fallback=fallback)


class RecordingLLM(LLMProvider):
    def __init__(self):
        self.calls = []

    async def generate(self, messages):
        self.calls.append(messages)
        return LLMReply("依資料說明 [1]", "fake-llm", 1.0)


def _plan():
    return {"status": "ready", "route": "health_education",
            "decision": {"use_memory": False, "use_health_state": False,
                         "use_rag": True, "tool": None, "reason": "test"}}


def _ids(results):
    return [r.chunk.source_id for r in results]


# 1. Stage-1 evidence found -> no fallback, result identical to C'.
def test_no_fallback_when_stage_one_has_evidence(tmp_path) -> None:
    rr = FallbackReranker({"s1": -1.0, "s2": -5.0, "s3": -6.0}, truncated={"s2"}, windows={"s2": [9.0]})
    ret = _retriever(tmp_path, rr)
    results, _ = ret.search(QUESTION)
    assert _ids(results) == ["s1"] and rr.window_calls == []
    assert ret.last_fallback["baseline_evidence_found"] is True
    assert ret.last_fallback["fallback_triggered"] is False


# 2. No evidence and nothing truncated -> no fallback, still no evidence.
def test_no_fallback_without_truncated_candidates(tmp_path) -> None:
    rr = FallbackReranker({"s1": -4.0, "s2": -5.0, "s3": -6.0})
    ret = _retriever(tmp_path, rr)
    results, _ = ret.search(QUESTION)
    assert results == [] and rr.window_calls == []
    assert ret.last_fallback["truncated_candidates_count"] == 0
    assert ret.last_fallback["fallback_triggered"] is False
    assert ret.last_evidence_insufficient is True


# 3 + 4 + 5. No evidence and truncation -> fallback on truncated only; others not re-run.
def test_fallback_rescores_only_truncated_candidates(tmp_path) -> None:
    rr = FallbackReranker({"s1": -4.0, "s2": -5.0, "s3": -6.0}, truncated={"s2", "s3"},
                          windows={"s2": [-5.0, -2.0], "s3": [-6.5, -7.0, -8.0]})
    ret = _retriever(tmp_path, rr)
    results, _ = ret.search(QUESTION)
    assert rr.normal_calls == [["s1", "s2", "s3"]]  # stage 1 once; no re-run of s1
    assert rr.window_calls == [["s2", "s3"]]
    assert _ids(results) == ["s2"]
    fb = ret.last_fallback
    assert fb["fallback_triggered"] is True and fb["truncated_candidates_count"] == 2
    assert fb["fallback_window_count"] == 5 and fb["baseline_evidence_found"] is False


def test_non_truncated_candidates_keep_their_stage_one_score(tmp_path) -> None:
    rr = FallbackReranker({"s1": -3.5, "s2": -5.0}, truncated={"s2"}, windows={"s2": [-3.0]})
    ret = _retriever(tmp_path, rr, n=2)
    results, _ = ret.search(QUESTION)
    assert _ids(results) == ["s2"]
    rr2 = FallbackReranker({"s1": -3.5, "s2": -5.0}, truncated={"s2"}, windows={"s2": [-3.0]})
    ret2 = RerankedRAGRetriever(ret.base, rr2, candidate_pool=8, min_reranker_score=-4.0,
                                window_fallback=True)
    both, _ = ret2.search(QUESTION)  # stage 1 already passes at -4.0 -> no fallback
    assert rr2.window_calls == [] and [r.reranker_score for r in both] == [-3.5]


# 6. Parent score = max over its windows.
def test_window_score_is_the_max_of_its_windows(tmp_path) -> None:
    rr = FallbackReranker({"s1": -9.0}, truncated={"s1"}, windows={"s1": [-8.0, 1.25, -2.0]})
    results, _ = _retriever(tmp_path, rr, n=1).search(QUESTION)
    assert [r.reranker_score for r in results] == [1.25]


# 7. Fallback evidence reaches the Final LLM normally.
def test_fallback_evidence_is_sent_to_the_final_llm(tmp_path) -> None:
    rr = FallbackReranker({"s1": -4.0, "s2": -5.0}, truncated={"s2"}, windows={"s2": [0.5]})
    llm = RecordingLLM()
    result = asyncio.run(AgentExecutor(llm=llm, rag_retriever=_retriever(tmp_path, rr, n=2))
                         .execute(QUESTION, _plan()))
    assert result.status == "completed" and _ids(result.sources) == ["s2"]
    assert len(llm.calls) == 1 and "s2|" in llm.calls[0][0]["content"]


# 8. Fallback still below -3.1 -> no Final LLM call.
def test_fallback_without_evidence_does_not_call_the_final_llm(tmp_path) -> None:
    rr = FallbackReranker({"s1": -4.0, "s2": -5.0}, truncated={"s2"}, windows={"s2": [-3.2, -4.0]})
    llm = RecordingLLM()
    ret = _retriever(tmp_path, rr, n=2)
    result = asyncio.run(AgentExecutor(llm=llm, rag_retriever=ret).execute(QUESTION, _plan()))
    assert result.status == "no_evidence" and result.text == RAG_NO_EVIDENCE_REPLY
    assert llm.calls == [] and ret.last_fallback["fallback_triggered"] is True


# 9. Flag off -> exactly C'.
def test_flag_off_is_exactly_c_prime(tmp_path) -> None:
    scores = {"s1": -4.0, "s2": -5.0, "s3": 2.0}
    on = FallbackReranker(scores, truncated={"s2"}, windows={"s2": [5.0]})
    off = FallbackReranker(scores, truncated={"s2"}, windows={"s2": [5.0]})
    base = _base(tmp_path, [0.90, 0.89, 0.88])
    c_prime = RerankedRAGRetriever(base, off, candidate_pool=8, min_reranker_score=T_R)
    flag_off = RerankedRAGRetriever(base, on, candidate_pool=8, min_reranker_score=T_R,
                                    window_fallback=False)
    assert flag_off.search(QUESTION)[0] == c_prime.search(QUESTION)[0]
    rejected = FallbackReranker({"s1": -4.0, "s2": -5.0, "s3": -6.0}, truncated={"s2"}, windows={"s2": [5.0]})
    r, _ = RerankedRAGRetriever(base, rejected, candidate_pool=8, min_reranker_score=T_R).search(QUESTION)
    assert r == [] and rejected.window_calls == []


def test_factory_default_keeps_fallback_off(tmp_path) -> None:
    import app.rag.retriever as retriever_module

    assert retriever_module.USE_HEALTH_RAG_WINDOW_FALLBACK is False
    base = _base(tmp_path, [0.90])
    built = build_health_rag_retriever(base.store, base.embedder,
                                       reranker=FallbackReranker({"s1": 1.0}))
    assert built.window_fallback is False


# 10. Score fields stay separate after the fallback.
def test_fallback_keeps_cosine_and_hybrid_fields(tmp_path) -> None:
    rr = FallbackReranker({"s1": -4.0}, truncated={"s1"}, windows={"s1": [0.7]})
    ret = _retriever(tmp_path, rr, n=1)
    stage1 = ret.base.search(QUESTION, limit=8, hybrid_score_margin=math.inf)[0][0]
    result = ret.search(QUESTION)[0][0]
    assert result.cosine_similarity == stage1.cosine_similarity
    assert result.lexical_bonus == stage1.lexical_bonus
    assert result.score == result.hybrid_score == stage1.score
    assert result.reranker_score == 0.7


def test_fallback_needs_a_capable_reranker_and_a_threshold(tmp_path) -> None:
    class Plain:
        model_name = "plain"

        def score(self, query, passages):
            return [0.0] * len(passages)

    base = _base(tmp_path, [0.90])
    with pytest.raises(ValueError, match="is_truncated"):
        RerankedRAGRetriever(base, Plain(), candidate_pool=8, min_reranker_score=T_R, window_fallback=True)
    with pytest.raises(ValueError, match="threshold"):
        RerankedRAGRetriever(base, FallbackReranker({}), candidate_pool=8, min_reranker_score=None,
                             window_fallback=True)


def test_fallback_window_failure_raises(tmp_path) -> None:
    class Broken(FallbackReranker):
        def score_windowed(self, query, passages):
            return [math.nan] * len(passages)

    rr = Broken({"s1": -4.0}, truncated={"s1"})
    with pytest.raises(RerankerError):
        _retriever(tmp_path, rr, n=1).search(QUESTION)


# 11. The normal 256-token path of the real reranker is unchanged when not windowed.
def test_normal_path_does_not_window(monkeypatch) -> None:
    from app.rag.reranker import CrossEncoderReranker

    r = CrossEncoderReranker(max_length=256, dtype="float16")
    r._model = r._torch = r._tokenizer = object()
    seen = []
    monkeypatch.setattr(r, "_score_pairs", lambda q, ps: seen.extend(ps) or [0.0] * len(ps))
    monkeypatch.setattr(r, "windows", lambda q, p: pytest.fail("normal path must not window"))
    long = "標\n節\n" + "字" * 2000
    assert r.score("問", [long]) == [0.0] and seen == [long]
