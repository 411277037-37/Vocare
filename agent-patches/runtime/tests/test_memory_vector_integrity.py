"""Invalid vectors must cause a visible recency fallback, not an empty match."""

import numpy as np
import pytest

from app.memory.semantic import MemorySemanticError
from app.memory.service import extract_pending_memories
from tests.test_memory_semantic import NOW, _candidate, _retriever, _store


@pytest.mark.parametrize("invalid_value", [float("nan"), float("inf"), 0.0, 2.0])
def test_invalid_query_vector_uses_bounded_memory_fallback(tmp_path, invalid_value):
    store = _store(tmp_path)
    row_id = store.save_memory(_candidate("使用者每天晚上會散步"), 6, "source", now=NOW)
    retriever = _retriever()
    retriever.backfill_store(store, now=NOW)

    def invalid_encode(texts, *, kind):
        vectors = np.zeros((len(texts), 6), dtype=np.float32)
        vectors[:, 0] = invalid_value
        return vectors

    retriever.embedder.encode = invalid_encode
    seen = []

    def extract(_text, *, existing_memories, now):
        seen.extend(existing_memories)
        return []

    summary = extract_pending_memories(
        ["我現在不再散步"], store=store, retriever=retriever, extractor=extract, now=NOW,
    )
    assert summary.semantic_fallback_count == 1
    assert [memory["id"] for memory in seen] == [row_id]
    assert summary.stored_count == 0
    assert store.count() == 1


@pytest.mark.parametrize("corruption", ["nan", "inf", "zero", "scaled", "extra", "truncated"])
def test_corrupt_stored_vector_cannot_silently_hide_a_memory(tmp_path, corruption):
    store = _store(tmp_path)
    row_id = store.save_memory(_candidate("使用者每天晚上會散步"), 6, "source", now=NOW)
    retriever = _retriever()
    retriever.backfill_store(store, now=NOW)
    vector = np.array([1, 0, 0, 0, 0, 0], dtype="<f4")
    if corruption in {"nan", "inf", "zero", "scaled"}:
        vector[0] = {"nan": np.nan, "inf": np.inf, "zero": 0, "scaled": 2}[corruption]
    blob = vector.tobytes()
    if corruption == "extra":
        blob += np.array([1], dtype="<f4").tobytes()
    elif corruption == "truncated":
        blob = blob[:-4]
    with store.transaction() as connection:
        connection.execute(
            "UPDATE memory_embeddings SET embedding = ? WHERE memory_id = ?",
            (blob, row_id),
        )
    with store.transaction() as connection:
        with pytest.raises(MemorySemanticError):
            retriever.search(["我不再散步"], connection=connection)
