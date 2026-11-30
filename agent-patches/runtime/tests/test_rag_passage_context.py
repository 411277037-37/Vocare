"""Recover verified overlap context without changing retrieval or crossing provenance."""

import asyncio
import hashlib
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from app.agent.executor import AgentExecutor
from app.agent.test_executor import _plan, _result
from app.rag.context import build_rag_context
from app.rag.passage_context import restore_passage_context
from app.rag.retriever import RAGRetriever, RerankedRAGRetriever
from app.rag.schemas import SearchResult
from app.rag.service import HealthEducationRAG
from app.rag.storage import RAGStore
from tests.test_chat_advice_check import SequenceLLM


CONDITION = "• 只有先取得同意，才能保存個人照片描述，而且必須保留原來的來源資訊。"


def pair():
    template = _result().chunk
    left = replace(template, chunk_id="fixture:0", source_id="fixture", position=0,
                   content="無關的開場。\n" + CONDITION)
    right = replace(left, chunk_id="fixture:1", position=1,
                    content=left.content[-26:] + "\n• 其餘資料仍須獨立查核。")
    return left, right


def result(chunk):
    return SearchResult(chunk, score=0.92, cosine_similarity=0.9, lexical_bonus=0.02, reranker_score=2.5)


def test_a_cut_condition_is_restored_without_duplicate_overlap_or_unrelated_prefix():
    left, right = pair()
    raw = result(right)
    [prepared] = restore_passage_context([raw], [left, right])
    assert prepared.chunk.content.startswith(CONDITION)
    assert prepared.chunk.content.count("來源資訊") == 1
    assert "無關的開場" not in prepared.chunk.content
    assert prepared.chunk.content.endswith("其餘資料仍須獨立查核。")
    assert right.content == raw.chunk.content and "只有先取得同意" not in right.content
    assert prepared.chunk.chunk_id == right.chunk_id and prepared.chunk.position == right.position
    assert (prepared.score, prepared.cosine_similarity, prepared.lexical_bonus, prepared.reranker_score) == (0.92, 0.9, 0.02, 2.5)


def test_a_cut_sentence_end_is_completed_without_taking_the_next_unrelated_sentence():
    full = "• 如果條件甲成立，才可使用方法乙，並保留原始資料的出處。"
    template = _result().chunk
    left = replace(template, chunk_id="fixture:0", source_id="fixture", position=0, content=full[:-12])
    right = replace(left, chunk_id="fixture:1", position=1,
                    content=left.content[-14:] + full[-12:] + "\n• 無關的另一個事項。")
    [prepared] = restore_passage_context([result(left)], [left, right])
    assert prepared.chunk.content == full


@pytest.mark.parametrize("changes", [
    {"source_id": "other"}, {"section": "別的章節"}, {"revision_date": "2025-01-01"},
    {"source_url": "https://example.test/other"}, {"organization": "其他來源"},
    {"title": "不同版本"}, {"category": "其他分類"},
    {"content_type": "weather_alert"},
    {"temporal_scope": "time_sensitive", "valid_until": "2030-01-01T00:00:00+08:00"},
])
def test_neighbor_context_cannot_cross_source_section_revision_or_validity(changes):
    left, right = pair()
    raw = result(right)
    assert restore_passage_context([raw], [replace(left, **changes), right])[0] is raw


def test_a_position_gap_or_unverified_text_connection_never_gets_stitched():
    left, right = pair()
    gap = replace(right, position=2)
    raw = result(gap)
    assert restore_passage_context([raw], [left, gap])[0] is raw
    different = replace(left, content="這個段落沒有可驗證的重疊。")
    raw = result(right)
    assert restore_passage_context([raw], [different, right])[0] is raw


def test_stale_or_ambiguous_index_rows_do_not_supply_neighboring_facts():
    left, right = pair()
    raw = result(right)
    stale = replace(right, content=right.content + "索引已更換版本。")
    assert restore_passage_context([raw], [left, stale])[0] is raw
    duplicate = replace(left, chunk_id="fixture:duplicate", content="不同的內容。" + left.content)
    assert restore_passage_context([raw], [left, duplicate, right])[0] is raw


def test_context_preparation_preserves_result_order_and_is_read_only(tmp_path):
    left, right = pair()
    store = RAGStore(tmp_path / "index.db")
    store.replace_index([left, right], np.asarray([[1.0, 0.0], [1.0, 0.0]], dtype=np.float32),
                        embedding_model="synthetic-e5", document_count=1)
    before = hashlib.sha256(store.path.read_bytes()).hexdigest()
    raw = [result(right), result(left)]
    prepared = store.contextualize(raw)
    assert [r.chunk.chunk_id for r in prepared] == [r.chunk.chunk_id for r in raw]
    assert all(r.reranker_score == 2.5 and r.cosine_similarity == 0.9 for r in prepared)
    assert store.contextualize(prepared) == prepared
    assert hashlib.sha256(store.path.read_bytes()).hexdigest() == before


def test_no_results_require_no_database_creation(tmp_path):
    store = RAGStore(tmp_path / "unused.db")
    assert store.contextualize([]) == [] and not store.path.exists()


@pytest.mark.parametrize("reranked", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_only_generation_and_checking_get_the_restored_context(tmp_path, reranked, legacy):
    left, right = pair()
    store = RAGStore(tmp_path / "index.db")
    # The preceding chunk is below the raw relevance gate. It supplies only
    # the verified continuation of the same selected passage, not another hit.
    store.replace_index([left, right], np.asarray([[0.5, 0.8660254], [1.0, 0.0]], dtype=np.float32),
                        embedding_model="synthetic-e5", document_count=1)
    embedder = SimpleNamespace(model_name="synthetic-e5", encode=lambda *args, **kwargs:
                              np.asarray([[1.0, 0.0]], dtype=np.float32))
    retriever = RAGRetriever(store, embedder)
    if reranked:
        scorer = SimpleNamespace(score=lambda query, passages: [1.0] * len(passages))
        retriever = RerankedRAGRetriever(retriever, scorer, candidate_pool=8, min_reranker_score=0.0)
    raw, _ = retriever.search("照片描述")
    assert len(raw) == 1 and raw[0].chunk.content == right.content
    llm = SequenceLLM("取得同意後才保存照片描述[1]。")
    checked = []
    if legacy:
        answer = asyncio.run(HealthEducationRAG(retriever, llm).answer("照片描述"))
        assert answer.grounded
    else:
        executor = AgentExecutor(llm=llm, rag_retriever=retriever,
            rag_answer_check=lambda question, passages, answer: checked.append(passages) or [])
        answer = asyncio.run(executor.execute("照片描述", _plan("health_education", rag=True)))
        assert answer.status == "completed" and len(checked) == 1
        assert checked[0] == build_rag_context(list(answer.sources))
    assert len(answer.sources) == 1 and CONDITION in answer.sources[0].chunk.content
    assert CONDITION in llm.calls[0][0]["content"]
    after, _ = retriever.search("照片描述")
    assert after == raw
