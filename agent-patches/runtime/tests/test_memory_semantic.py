"""Memory relation shortlisting: embedding lifecycle, Top-K, threshold, fallback."""

import logging
import sqlite3
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from app.memory.semantic import (
    DEFAULT_MEMORY_RELATION_MIN_SCORE,
    DEFAULT_MEMORY_RELATION_TOP_K,
    MEMORY_EMBEDDING_KIND,
    MemorySemanticError,
    MemorySemanticRetriever,
    relation_query_texts,
)
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore


NOW = datetime(2026, 9, 6, 10, tzinfo=timezone(timedelta(hours=8)))

# A deliberately tiny, deterministic semantic space. Each topic is one axis, so
# same-topic texts score 1.0 against each other and 0.0 against every other
# topic. Mixed texts land between the axes.
TOPICS = ("散步", "咖啡", "血壓", "音樂", "女兒")


class FakeEmbedder:
    """Keyword-axis embedder with the same contract as MultilingualE5Embedder."""

    model_name = "fake-memory-e5"
    device = "cpu"

    def __init__(self):
        self.calls = []

    def encode(self, texts, *, kind):
        assert kind in {"query", "passage"}
        self.calls.append((tuple(texts), kind))
        rows = []
        for text in texts:
            vector = np.array(
                [1.0 if topic in text else 0.0 for topic in TOPICS],
                dtype=np.float32,
            )
            if not vector.any():
                # An off-topic text still needs a unit vector; park it on its own
                # axis so it is orthogonal to every topic.
                vector = np.zeros(len(TOPICS) + 1, dtype=np.float32)
                vector[-1] = 1.0
            else:
                vector = np.append(vector, 0.0).astype(np.float32)
                vector /= np.linalg.norm(vector)
            rows.append(vector)
        return np.asarray(rows, dtype=np.float32)


class BrokenEmbedder:
    model_name = "broken-e5"
    device = "cpu"

    def encode(self, texts, *, kind):
        raise RuntimeError("embedding backend is unavailable")


def _candidate(
    content,
    *,
    memory_type="routine",
    relation="new",
    target_memory_id=None,
    persistence=2,
    sensitive="none",
):
    return {
        "type": memory_type,
        "content": content,
        "personalization": {"score": 2, "reason": "r"},
        "future_relevance": {"score": 2, "reason": "r"},
        "persistence": {"score": persistence, "reason": "r"},
        "confidence": "high",
        "sensitive": sensitive,
        "event_time": None,
        "relation": relation,
        "target_memory_id": target_memory_id,
    }


def _store(tmp_path, *, now=NOW):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=now)
    return store


def _retriever(**kwargs):
    return MemorySemanticRetriever(FakeEmbedder(), **kwargs)


def _embeddings(store):
    with store.transaction() as connection:
        return {
            int(row["memory_id"]): dict(row)
            for row in connection.execute("SELECT * FROM memory_embeddings")
        }


def _search(store, retriever, queries, **kwargs):
    with store.transaction() as connection:
        retriever.backfill(connection, now=NOW)
        return retriever.search(queries, connection=connection, now=NOW, **kwargs)


def _extract(store, retriever, texts, candidates_by_source, *, now=NOW):
    def extractor(text, *, existing_memories, now):
        seen.append(list(existing_memories))
        return candidates_by_source(text, existing_memories)

    seen: list[list[dict]] = []
    summary = extract_pending_memories(
        texts,
        store=store,
        extractor=extractor,
        retriever=retriever,
        now=now,
    )
    return summary, seen


# --------------------------------------------------------------------------
# 1. A stored memory gets an embedding
# --------------------------------------------------------------------------


def test_new_memory_is_embedded_during_extraction(tmp_path):
    store = _store(tmp_path)
    retriever = _retriever()

    summary, _ = _extract(
        store,
        retriever,
        ["我每天晚上都會去散步"],
        lambda text, existing: [_candidate("使用者每天晚上會散步")],
    )

    assert summary.stored_count == 1
    assert summary.embedding_index_failure_count == 0
    stored = _embeddings(store)
    row_id = summary.stored_row_ids[0]
    assert stored[row_id]["content"] == "使用者每天晚上會散步"
    assert stored[row_id]["embedding_model"] == "fake-memory-e5"
    assert stored[row_id]["embedding_kind"] == MEMORY_EMBEDDING_KIND
    assert stored[row_id]["embedding_dim"] == len(TOPICS) + 1


def test_index_memory_rejects_blank_content_and_bad_ids(tmp_path):
    store = _store(tmp_path)
    retriever = _retriever()
    with store.transaction() as connection:
        with pytest.raises(ValueError):
            retriever.index_memory(connection, 1, "   ", now=NOW)
        with pytest.raises(ValueError):
            retriever.index_memory(connection, 0, "內容", now=NOW)


# --------------------------------------------------------------------------
# 2. Semantic retrieval finds the related memory
# --------------------------------------------------------------------------


def test_semantic_retrieval_finds_the_related_active_memory(tmp_path):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者每天晚上會散步"), 6, "散步來源", now=NOW)
    store.save_memory(
        _candidate("使用者每天早上喝咖啡", memory_type="preference"),
        6,
        "咖啡來源",
        now=NOW,
    )
    retriever = _retriever()

    matches = _search(store, retriever, ["我最近比較少去散步了"])

    assert [match.memory["content"] for match in matches] == ["使用者每天晚上會散步"]
    assert matches[0].score == pytest.approx(1.0)
    assert matches[0].memory["status"] == "active"


def test_retrieval_uses_every_user_line_as_its_own_query(tmp_path):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者每天晚上會散步"), 6, "散步", now=NOW)
    store.save_memory(
        _candidate("使用者每天量血壓", memory_type="routine", sensitive="health"),
        6,
        "血壓",
        now=NOW,
    )
    source = "待分析的對話紀錄：\n使用者：我今天有去散步\nAI：真好\n使用者：血壓也量了\nAI：很棒"

    queries = relation_query_texts(source)
    matches = _search(store, _retriever(), queries)

    assert queries == ["我今天有去散步", "血壓也量了"]
    # AI turns and the transcript scaffolding never become queries: they add
    # noise that outranks genuine matches on short E5 vectors.
    assert not any(query.startswith("AI：") for query in queries)
    assert not any("待分析的對話紀錄" in query for query in queries)
    assert {match.memory["content"] for match in matches} == {
        "使用者每天晚上會散步",
        "使用者每天量血壓",
    }


def test_relation_query_texts_handles_plain_and_blank_sources():
    assert relation_query_texts("  ") == []
    assert relation_query_texts("我喜歡散步") == ["我喜歡散步"]


@pytest.mark.parametrize("query", [
    "幫我把這段程式碼的變數改成駝峰命名。",
    "請幫我重構這段程式碼，順便修正函式命名。",
    "幫我把我的程式碼改成駝峰命名。",
    "请帮我修改这段代码的变量名。",
    "Please refactor this code into smaller functions.",
    "Rename the variables in my code to camelCase.",
    "幫我解釋這段程式碼裡的變數。",
])
def test_task_only_code_requests_skip_even_spuriously_identical_vectors(tmp_path, query):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者會編織毛衣"), 6, "毛衣", now=NOW)
    retriever = _retriever()
    with store.transaction() as connection:
        retriever.backfill(connection, now=NOW)
        # FakeEmbedder maps both off-topic texts to the same unit vector.
        # The intent guard, not a lucky low cosine, must remove the query.
        calls_before = len(retriever.embedder.calls)
        assert retriever.search([query], connection=connection) == []
        assert len(retriever.embedder.calls) == calls_before
    assert relation_query_texts(query) == []
    transcript = f"待分析的對話紀錄：\n使用者：{query}\nAI：我以前是老師"
    assert relation_query_texts(transcript) == []


@pytest.mark.parametrize("query", [
    "我以前是程式設計師，習慣使用駝峰命名。",
    "我平常喜歡寫程式，女兒也在學。",
    "你記得我以前寫過什麼程式嗎？",
    "幫我記住，我現在喜歡用駝峰命名。",
    "幫我修改程式碼，我女兒美玲住在高雄。",
    "Please refactor this code. I used to teach programming.",
    "Explain this code; my daughter wrote it for me.",
    "請寫程式幫我記住晚上吃藥的時間。",
    "Write code to remind me to take my medication.",
    "請修改程式碼，媽媽以前常陪著學。",
])
def test_code_personal_facts_and_recollections_are_not_blacklisted(tmp_path, query):
    store = _store(tmp_path)
    # A perfectly matching vector isolates the intent guard from the fake
    # embedder's topic axes (some mixed inputs also mention family).
    row_id = store.save_memory(_candidate(query), 6, "程式", now=NOW)
    retriever = _retriever()
    assert relation_query_texts(query) == [query]
    assert [m.memory["id"] for m in _search(store, retriever, [query])] == [row_id]


def test_mixed_query_batch_keeps_personal_memories_and_excludes_code_task(tmp_path):
    store = _store(tmp_path)
    walking = store.save_memory(_candidate("使用者每天晚上會散步"), 6, "散步", now=NOW)
    store.save_memory(_candidate("使用者會編織毛衣"), 6, "毛衣", now=NOW)
    task = "幫我把這段程式碼的變數改成駝峰命名。"
    source = f"使用者：{task}\nAI：我喜歡毛衣\n使用者：我最近比較少去散步了"
    queries = relation_query_texts(source)
    assert queries == ["我最近比較少去散步了"]
    matches = _search(store, _retriever(), [task, *queries])
    assert [m.memory["id"] for m in matches] == [walking]


@pytest.mark.parametrize("retriever", [None, BrokenEmbedder()], ids=["bounded", "failed_embedding"])
def test_task_only_input_does_not_reappear_in_recency_fallback(tmp_path, retriever):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者每天晚上會散步"), 6, "散步", now=NOW)
    before = store.all_memories()
    seen = []

    def extractor(text, *, existing_memories, **kwargs):
        seen.append(existing_memories)
        return []

    summary = extract_pending_memories(
        ["幫我把這段程式碼的變數改成駝峰命名。"], store=store,
        retriever=MemorySemanticRetriever(retriever) if retriever is not None else None,
        extractor=extractor, now=NOW,
    )
    assert seen == [[]]
    assert summary.relation_candidate_count == summary.stored_count == 0
    assert store.all_memories() == before


@pytest.mark.parametrize("backfill_failure", [False, True])
def test_task_only_source_cannot_see_uncommitted_memories_from_an_earlier_source(tmp_path, monkeypatch, backfill_failure):
    store = _store(tmp_path)
    retriever = _retriever()
    if backfill_failure:
        def fail_backfill(*args, **kwargs):
            raise RuntimeError("simulated backfill failure")

        monkeypatch.setattr(retriever, "backfill_store", fail_backfill)
    seen = []
    task = "幫我把這段程式碼的變數改成駝峰命名。"

    def extractor(text, *, existing_memories, **kwargs):
        seen.append([memory["content"] for memory in existing_memories])
        if text == task:
            return []
        candidate = _candidate("使用者每天晚上會散步")
        if existing_memories:
            candidate.update(relation="update", target_memory_id=existing_memories[0]["id"])
        return [candidate]

    summary = extract_pending_memories(
        ["我每天晚上會散步", task, "我平常晚上都會散步"],
        store=store, retriever=retriever, extractor=extractor, now=NOW,
    )
    assert seen == [[], [], ["使用者每天晚上會散步"]]
    assert summary.new_count == summary.update_count == 1
    assert store.all_memories()[0]["frequency"] == 2


# --------------------------------------------------------------------------
# 3. Unrelated memories are excluded by the threshold
# --------------------------------------------------------------------------


def test_unrelated_memory_is_excluded_by_the_similarity_threshold(tmp_path):
    store = _store(tmp_path)
    store.save_memory(
        _candidate("使用者每天早上喝咖啡", memory_type="preference"),
        6,
        "咖啡來源",
        now=NOW,
    )
    retriever = _retriever()

    matches = _search(store, retriever, ["我女兒住在高雄"])

    assert matches == []


def test_no_threshold_match_gives_the_llm_an_empty_relation_context(tmp_path):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者每天晚上會散步"), 6, "散步來源", now=NOW)
    retriever = _retriever()

    summary, seen = _extract(
        store,
        retriever,
        ["我女兒住在高雄"],
        lambda text, existing: [
            _candidate("使用者的女兒住在高雄", memory_type="relationship")
        ],
    )

    assert seen == [[]]
    assert summary.relation_candidate_count == 0
    assert summary.new_count == 1
    assert summary.conflict_count == 0


def test_threshold_is_configurable_per_search(tmp_path):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者每天早上喝咖啡"), 6, "咖啡", now=NOW)
    retriever = _retriever()

    assert _search(store, retriever, ["我女兒住在高雄"], min_score=-1.0)
    assert _search(store, retriever, ["我女兒住在高雄"], min_score=0.5) == []


# --------------------------------------------------------------------------
# 4. Top-K bounds the relation context
# --------------------------------------------------------------------------


def test_top_k_limits_the_number_of_returned_candidates(tmp_path):
    store = _store(tmp_path)
    for index in range(12):
        store.save_memory(
            _candidate(f"使用者散步紀錄 {index}"),
            6,
            f"散步來源 {index}",
            now=NOW + timedelta(seconds=index),
        )
    retriever = _retriever(top_k=3)

    matches = _search(store, retriever, ["我今天去散步了"])

    assert len(matches) == 3
    assert len(_search(store, retriever, ["我今天去散步了"], top_k=5)) == 5


@pytest.mark.parametrize("bad_top_k", [0, -1])
def test_retriever_rejects_a_non_positive_top_k(bad_top_k):
    with pytest.raises(ValueError):
        _retriever(top_k=bad_top_k)


@pytest.mark.parametrize("bad_min_score", [-1.5, 1.5])
def test_retriever_rejects_an_out_of_range_threshold(bad_min_score):
    with pytest.raises(ValueError):
        _retriever(min_score=bad_min_score)


def test_hundreds_of_active_memories_still_yield_only_top_k_to_the_llm(tmp_path):
    """Scaling behaviour, not a benchmark: relation context must not grow with N."""
    store = _store(tmp_path)
    for index in range(400):
        topic = TOPICS[index % len(TOPICS)]
        store.save_memory(
            _candidate(f"使用者{topic}紀錄 {index}"),
            6,
            f"來源 {index}",
            now=NOW + timedelta(seconds=index),
        )
    assert store.count() == 400
    # The previous behaviour would have handed the model the 50-row window.
    assert len(store.retrieve_for_matching()) == 50
    retriever = _retriever()

    summary, seen = _extract(
        store,
        retriever,
        ["我今天也去散步了"],
        lambda text, existing: [],
    )

    assert summary.semantic_retrieval_count == 1
    assert summary.semantic_fallback_count == 0
    assert len(seen) == 1
    assert len(seen[0]) == DEFAULT_MEMORY_RELATION_TOP_K
    assert summary.relation_candidate_count == DEFAULT_MEMORY_RELATION_TOP_K
    # Every shortlisted memory is genuinely on-topic, not merely recent.
    assert all("散步" in memory["content"] for memory in seen[0])


# --------------------------------------------------------------------------
# 5. Update refreshes the embedding
# --------------------------------------------------------------------------


def test_update_refreshes_the_embedding_for_the_same_row(tmp_path):
    store = _store(tmp_path)
    retriever = _retriever()

    def candidates(text, existing):
        if not existing:
            return [_candidate("使用者每天晚上會散步")]
        return [
            _candidate(
                "使用者每天晚上會散步半小時",
                relation="update",
                target_memory_id=existing[0]["id"],
            )
        ]

    summary, _ = _extract(
        store, retriever, ["我晚上會散步", "我晚上散步半小時"], candidates
    )

    assert summary.update_count == 1
    assert store.count() == 1
    row = store.all_memories()[0]
    stored = _embeddings(store)
    assert row["content"] == "使用者每天晚上會散步半小時"
    assert stored[row["id"]]["content"] == row["content"]
    assert stored[row["id"]]["updated_at"]


def test_a_stale_vector_is_never_used_and_is_rebuilt(tmp_path):
    store = _store(tmp_path)
    row_id = store.save_memory(_candidate("使用者每天早上喝咖啡"), 6, "咖啡", now=NOW)
    retriever = _retriever()
    with store.transaction() as connection:
        assert retriever.backfill(connection, now=NOW) == 1
        # Simulate content drifting away from the vector it was built from.
        connection.execute(
            "UPDATE memories SET content = ? WHERE id = ?",
            ("使用者每天晚上會散步", row_id),
        )
        # The stale row is invisible until it is rebuilt.
        assert retriever.search(["我去散步了"], connection=connection) == []
        assert retriever.backfill(connection, now=NOW) == 1
        matches = retriever.search(["我去散步了"], connection=connection)

    assert [match.memory["id"] for match in matches] == [row_id]
    assert _embeddings(store)[row_id]["content"] == "使用者每天晚上會散步"


def test_a_vector_from_another_model_is_treated_as_missing(tmp_path):
    store = _store(tmp_path)
    row_id = store.save_memory(_candidate("使用者每天晚上會散步"), 6, "散步", now=NOW)
    retriever = _retriever()
    with store.transaction() as connection:
        retriever.backfill(connection, now=NOW)
        connection.execute(
            "UPDATE memory_embeddings SET embedding_model = 'other-model' "
            "WHERE memory_id = ?",
            (row_id,),
        )
        assert retriever.search(["我去散步了"], connection=connection) == []
        assert retriever.backfill(connection, now=NOW) == 1
        assert retriever.search(["我去散步了"], connection=connection)


# --------------------------------------------------------------------------
# 6. Conflict: old superseded, new active, retrieval sees only the new row
# --------------------------------------------------------------------------


def test_conflict_supersedes_the_old_row_and_retrieval_returns_only_the_new_one(
    tmp_path,
):
    store = _store(tmp_path)
    retriever = _retriever()

    def candidates(text, existing):
        if not existing:
            return [_candidate("使用者每天晚上會散步")]
        return [
            _candidate(
                "使用者最近很少散步",
                relation="conflict",
                target_memory_id=existing[0]["id"],
                persistence=1,
            )
        ]

    summary, _ = _extract(
        store, retriever, ["我晚上會散步", "我膝蓋不好，很少散步了"], candidates
    )

    rows = store.all_memories()
    old_row, new_row = rows[0], rows[1]
    assert summary.conflict_count == 1
    assert old_row["status"] == "superseded"
    assert new_row["status"] == "active"
    assert new_row["supersedes"] == old_row["id"]

    matches = _search(store, retriever, ["我今天有去散步嗎"])
    assert [match.memory["id"] for match in matches] == [new_row["id"]]
    # The superseded row keeps its vector for audit, but can never be shortlisted.
    assert old_row["id"] in _embeddings(store)


# --------------------------------------------------------------------------
# 7. Expired memories are not retrievable
# --------------------------------------------------------------------------


def test_expired_memory_is_not_returned_by_semantic_retrieval(tmp_path):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者最近在散步", persistence=1), 5, "散步", now=NOW)
    retriever = _retriever()

    assert _search(store, retriever, ["我去散步了"])

    assert store.expire_active(now=NOW + timedelta(days=31)) == 1
    assert _search(store, retriever, ["我去散步了"]) == []
    assert store.all_memories()[0]["status"] == "expired"


def test_backfill_only_embeds_active_rows(tmp_path):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者最近在散步", persistence=1), 5, "散步", now=NOW)
    store.save_memory(_candidate("使用者每天喝咖啡"), 6, "咖啡", now=NOW)
    store.expire_active(now=NOW + timedelta(days=31))
    retriever = _retriever()

    with store.transaction() as connection:
        embedded = retriever.backfill(connection, now=NOW)

    assert embedded == 1
    assert set(_embeddings(store)) == {2}


# --------------------------------------------------------------------------
# 8. Existing databases without embeddings are backfilled
# --------------------------------------------------------------------------


def test_legacy_database_without_the_embedding_table_is_migrated_and_backfilled(
    tmp_path,
):
    """A database written before this feature must keep working untouched."""
    db_path = tmp_path / "legacy.db"
    legacy = MemoryStore(db_path)
    legacy.initialize(now=NOW)
    with legacy.transaction() as connection:
        connection.execute("DROP TABLE memory_embeddings")
    legacy_id = legacy.save_memory(_candidate("使用者每天晚上會散步"), 6, "散步", now=NOW)
    with sqlite3.connect(db_path) as raw:
        tables = {
            row[0]
            for row in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert "memory_embeddings" not in tables

    reopened = MemoryStore(db_path)
    assert reopened.initialize(now=NOW) == 0
    retriever = _retriever()

    matches = _search(reopened, retriever, ["我今天去散步了"])

    assert [match.memory["id"] for match in matches] == [legacy_id]
    assert reopened.all_memories()[0]["first_source_text"] == "散步"


def test_backfill_is_incremental_and_batched(tmp_path):
    store = _store(tmp_path)
    for index in range(5):
        store.save_memory(
            _candidate(f"使用者散步 {index}"),
            6,
            f"來源 {index}",
            now=NOW + timedelta(seconds=index),
        )
    retriever = _retriever(backfill_batch_size=2)

    with store.transaction() as connection:
        assert retriever.backfill(connection, now=NOW, limit=2) == 2
        assert retriever.backfill(connection, now=NOW) == 3
        assert retriever.backfill(connection, now=NOW) == 0
    assert len(_embeddings(store)) == 5
    # batch_size 2 over 3 remaining rows means two encode calls, not three.
    assert [len(texts) for texts, _ in retriever.embedder.calls] == [2, 2, 1]


# --------------------------------------------------------------------------
# 9. Embedding failure falls back without corrupting anything
# --------------------------------------------------------------------------


def test_embedding_failure_falls_back_to_the_bounded_window_and_warns(
    tmp_path, caplog
):
    store = _store(tmp_path)
    for index in range(3):
        store.save_memory(
            _candidate(f"使用者散步 {index}"),
            6,
            f"來源 {index}",
            now=NOW + timedelta(seconds=index),
        )
    retriever = MemorySemanticRetriever(BrokenEmbedder())

    with caplog.at_level(logging.WARNING, logger="app.memory.service"):
        summary, seen = _extract(
            store,
            retriever,
            ["我今天去散步了"],
            lambda text, existing: [],
        )

    assert summary.semantic_fallback_count == 1
    assert summary.semantic_retrieval_count == 0
    # The LLM still sees the previous bounded window, never an empty set.
    assert len(seen[0]) == 3
    assert summary.relation_candidate_count == 3
    assert any("falling back" in record.message for record in caplog.records)


def test_fallback_does_not_write_partial_or_wrong_vectors(tmp_path, caplog):
    store = _store(tmp_path)
    retriever = MemorySemanticRetriever(BrokenEmbedder())

    with caplog.at_level(logging.WARNING):
        summary, _ = _extract(
            store,
            retriever,
            ["我今天去散步了"],
            lambda text, existing: [_candidate("使用者每天晚上會散步")],
        )

    assert summary.stored_count == 1
    assert summary.embedding_index_failure_count == 1
    # The memory itself is intact; only its vector is missing.
    assert store.all_memories()[0]["content"] == "使用者每天晚上會散步"
    assert _embeddings(store) == {}

    # Self-healing: a working retriever backfills the row on the next pass.
    assert _search(store, _retriever(), ["我去散步了"])


def test_a_dimension_change_raises_instead_of_scoring_wrong_vectors(tmp_path):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者每天晚上會散步"), 6, "散步", now=NOW)
    retriever = _retriever()
    with store.transaction() as connection:
        retriever.backfill(connection, now=NOW)
        connection.execute(
            "UPDATE memory_embeddings SET embedding_dim = embedding_dim - 1"
        )
        with pytest.raises(MemorySemanticError):
            retriever.search(["我去散步了"], connection=connection)


# --------------------------------------------------------------------------
# 10. The retriever never decides the relation
# --------------------------------------------------------------------------


def test_retriever_never_changes_the_lifecycle_by_itself(tmp_path):
    store = _store(tmp_path)
    row_id = store.save_memory(_candidate("使用者每天晚上會散步"), 6, "散步", now=NOW)
    before = store.all_memories()
    retriever = _retriever()

    matches = _search(store, retriever, ["我今天去散步了"])

    assert [match.memory["id"] for match in matches] == [row_id]
    assert store.all_memories() == before
    assert not hasattr(matches[0], "relation_decision")


def test_semantic_retrieval_is_off_unless_a_retriever_is_supplied(tmp_path):
    store = _store(tmp_path)
    for index in range(3):
        store.save_memory(
            _candidate(f"使用者散步 {index}"),
            6,
            f"來源 {index}",
            now=NOW + timedelta(seconds=index),
        )

    summary, seen = _extract(store, None, ["我今天去散步了"], lambda text, existing: [])

    assert summary.semantic_retrieval_count == 0
    assert summary.semantic_fallback_count == 0
    assert len(seen[0]) == 3
    assert _embeddings(store) == {}


def test_default_relation_settings_are_configurable_not_hardcoded():
    # 16, not 8: at 125+ memories one conflict case falls to rank 9 (see the
    # store-size x K sweep documented beside the constant).
    assert DEFAULT_MEMORY_RELATION_TOP_K == 16
    assert 0.0 < DEFAULT_MEMORY_RELATION_MIN_SCORE < 1.0
    custom = _retriever(top_k=3, min_score=0.5)
    assert (custom.top_k, custom.min_score) == (3, 0.5)


# --------------------------------------------------------------------------
# 11. Preserved semantics under the new relation path
# --------------------------------------------------------------------------


def test_health_observation_handoff_stays_in_the_same_transaction(tmp_path):
    from app.health.storage import HealthObservationStore

    store = _store(tmp_path)
    retriever = _retriever()

    summary, _ = _extract(
        store,
        retriever,
        ["我最近常常忘記吃藥"],
        lambda text, existing: [
            _candidate("使用者常常忘記吃藥", memory_type="fact", sensitive="health")
        ],
    )

    assert summary.health_observation_count == 1
    observations = HealthObservationStore(store.db_path).list_recent(days=30, now=NOW)
    assert [item.memory_id for item in observations] == list(summary.stored_row_ids)


def test_a_failing_candidate_rolls_back_memory_health_and_embeddings_together(
    tmp_path,
):
    store = _store(tmp_path)
    retriever = _retriever()

    def candidates(text, existing):
        return [
            _candidate("使用者常常忘記吃藥", memory_type="fact", sensitive="health"),
            # An invalid relation target must abort the whole batch.
            _candidate("使用者每天散步", relation="update", target_memory_id=999),
        ]

    with pytest.raises(ValueError):
        _extract(store, retriever, ["我最近常常忘記吃藥"], candidates)

    assert store.all_memories() == []
    assert _embeddings(store) == {}


def test_low_confidence_recall_marking_is_unchanged(tmp_path):
    from app.memory.context import build_memory_context

    store = _store(tmp_path)
    retriever = _retriever()
    low = _candidate("使用者好像偶爾會忘記吃藥", memory_type="fact")
    low["confidence"] = "low"

    _extract(store, retriever, ["我好像偶爾會忘記吃藥"], lambda text, existing: [low])

    row = store.all_memories()[0]
    assert row["confidence"] == "low"
    assert "（尚未確認）" in build_memory_context(store.retrieve_active())


def test_financial_memories_stay_out_of_recall_but_remain_relatable(tmp_path):
    store = _store(tmp_path)
    store.save_memory(
        _candidate("使用者每月退休金約三萬元", memory_type="fact", sensitive="financial"),
        6,
        "退休金",
        now=NOW,
    )
    retriever = _retriever()

    # Normal recall keeps excluding financial rows...
    assert store.retrieve_active() == []
    # ...while relation matching can still see them, exactly as the bounded
    # window did, so a financial update is not stored twice.
    matches = _search(store, retriever, ["我的退休金"])
    assert [match.memory["sensitive"] for match in matches] == ["financial"]


def test_should_store_threshold_and_confidence_separation_are_untouched(tmp_path):
    store = _store(tmp_path)
    retriever = _retriever()
    weak = _candidate("使用者覺得今天天氣不錯")
    weak["personalization"]["score"] = 1
    weak["future_relevance"]["score"] = 1
    weak["persistence"]["score"] = 1
    weak["confidence"] = "high"

    summary, _ = _extract(store, retriever, ["今天天氣不錯"], lambda text, existing: [weak])

    assert (summary.stored_count, summary.rejected_count) == (0, 1)
    assert _embeddings(store) == {}


def test_first_source_text_survives_an_update_under_semantic_retrieval(tmp_path):
    store = _store(tmp_path)
    retriever = _retriever()

    def candidates(text, existing):
        if not existing:
            return [_candidate("使用者每天晚上會散步")]
        return [
            _candidate(
                "使用者每天晚上會散步半小時",
                relation="update",
                target_memory_id=existing[0]["id"],
            )
        ]

    _extract(store, retriever, ["我晚上會散步", "我晚上散步半小時"], candidates)

    row = store.all_memories()[0]
    assert row["first_source_text"] == "我晚上會散步"
    assert row["source_text"] == "我晚上散步半小時"
    assert row["frequency"] == 2
