"""Routine lifecycle/retention regressions without external model requests."""

from datetime import datetime, timedelta, timezone

import pytest

from app.memory.context import build_memory_context
from app.memory.prompts import MEMORY_EXTRACTION_PROMPT
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore
from eval.memory_routine_dev import CASES, run_case, seed_candidate


NOW = datetime(2026, 10, 4, 12, tzinfo=timezone.utc)


def test_routine_relation_contract_is_distinct_from_nonroutine_updates():
    assert "同一件事的頻率、程度、細節或確定度改變，原則上是 update" not in MEMORY_EXTRACTION_PROMPT
    assert "現行作息沒有改變" in MEMORY_EXTRACTION_PROMPT
    assert "新作息取代了舊作息 → conflict" in MEMORY_EXTRACTION_PROMPT
    assert "不可取代原本的 routine" in MEMORY_EXTRACTION_PROMPT


def test_temporary_symptom_consequences_keep_their_temporal_scope_in_prompt():
    assert "暫時狀態造成的行為／作息改變" in MEMORY_EXTRACTION_PROMPT
    assert "兩筆的 Persistence 都是 1" in MEMORY_EXTRACTION_PROMPT
    assert "頻率不代表持續多久" in MEMORY_EXTRACTION_PROMPT
    assert "使用者最近因膝蓋不舒服，晚上較少外出走路" in MEMORY_EXTRACTION_PROMPT
    assert "長期音樂偏好仍為 2" in MEMORY_EXTRACTION_PROMPT
    assert "必須輸出三筆獨立候選" in MEMORY_EXTRACTION_PROMPT
    assert "即使沒有既有作息可比對" in MEMORY_EXTRACTION_PROMPT


def test_multiday_symptoms_are_distinct_from_instantaneous_health_updates():
    assert "描述仍持續的多日狀態" in MEMORY_EXTRACTION_PROMPT
    assert "即使症狀輕微或預期會恢復" in MEMORY_EXTRACTION_PROMPT
    assert "我這幾天有點感冒" in MEMORY_EXTRACTION_PROMPT
    assert "否認／改善不因此升為多日症狀" in MEMORY_EXTRACTION_PROMPT


@pytest.mark.parametrize("with_existing_routine", [False, True])
def test_temporary_knee_consequence_expires_but_independent_preference_survives(tmp_path, with_existing_routine):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    original_id = None
    if with_existing_routine:
        original = seed_candidate("使用者每天晚上外出走路")
        original_id = store.save_memory(original, 6, original["content"], now=NOW)

    symptom = seed_candidate("使用者最近膝蓋不舒服")
    symptom.update(type="fact", sensitive="health", persistence={"score": 1, "reason": "近期症狀"})
    changed = seed_candidate("使用者最近因膝蓋不舒服，晚上較少外出走路")
    changed.update(persistence={"score": 1, "reason": "因近期症狀暫時調整作息"})
    if original_id is not None:
        changed.update(relation="conflict", target_memory_id=original_id)
    preference = seed_candidate("使用者一直都喜歡聽鄧麗君")
    preference.update(type="preference")
    summary = extract_pending_memories(
        ["我最近膝蓋不舒服，所以晚上比較少出去走，但我一直都喜歡聽鄧麗君。"],
        store=store, now=NOW, extractor=lambda *args, **kwargs: [symptom, changed, preference],
    )
    active = store.retrieve_active(excluded_sensitive=(), now=NOW)
    assert len(active) == summary.stored_count == 3
    assert all(row["expires_at"] is not None for row in active if row["persistence"] == 1)
    assert store.expire_active(now=NOW + timedelta(days=31)) == 2
    assert [row["content"] for row in store.retrieve_active(excluded_sensitive=(), now=NOW + timedelta(days=31))] == [preference["content"]]
    if original_id is not None:
        assert store.all_memories()[0]["status"] == "superseded"


def test_development_cases_are_balanced_and_keep_the_same_fixture():
    assert len({case[0] for case in CASES}) == 16
    assert sum(case[3] == "change" for case in CASES) == 8
    assert sum(case[3] == "keep" for case in CASES) == 8


@pytest.mark.parametrize("case", CASES[:8], ids=[case[0] for case in CASES[:8]])
def test_changed_routine_preserves_history_and_excludes_old_schedule(case):
    def extractor(text, *, existing_memories, **kwargs):
        candidate = seed_candidate(text)
        candidate.update(relation="conflict", target_memory_id=existing_memories[0]["id"])
        return [candidate]

    result = run_case(case, 1, extractor=extractor)
    assert result["passed"]
    assert result["conflict_count"] == 1
    assert [row["status"] for row in result["rows"]] == ["superseded", "active"]
    assert result["rows"][0]["content"] == case[1]
    context = build_memory_context([row for row in result["rows"] if row["status"] == "active"])
    assert case[1] not in context


def test_new_misclassification_is_detected_as_stale_routine_in_development_probe():
    result = run_case(CASES[0], 1, extractor=lambda text, **kwargs: [seed_candidate(text)])
    assert not result["passed"]
    assert all(row["status"] == "active" for row in result["rows"])


def test_update_misclassification_is_detected_as_missing_history_in_development_probe():
    def extractor(text, *, existing_memories, **kwargs):
        candidate = seed_candidate(text)
        candidate.update(relation="update", target_memory_id=existing_memories[0]["id"])
        return [candidate]

    result = run_case(CASES[0], 1, extractor=extractor)
    assert not result["passed"]
    assert result["update_count"] == 1
    assert len(result["rows"]) == 1


def test_temporary_changed_routine_expires_without_reviving_the_old_one(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    old = seed_candidate("使用者每天中午午睡半小時")
    old_id = store.save_memory(old, 6, old["content"], now=NOW)
    changed = seed_candidate("使用者這陣子停止午睡")
    changed.update(relation="conflict", target_memory_id=old_id, persistence={"score": 1, "reason": "temporary"})
    summary = extract_pending_memories(
        ["我這陣子停止午睡"], store=store, now=NOW,
        extractor=lambda *args, **kwargs: [changed],
    )
    assert summary.conflict_count == 1
    assert store.expire_active(now=NOW + timedelta(days=31)) == 1
    assert [row["status"] for row in store.all_memories()] == ["superseded", "expired"]
    assert store.retrieve_active() == []


def test_unchanged_routine_keeps_its_id_and_repetition_count(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    old = seed_candidate("使用者每週二和週六做伸展")
    old_id = store.save_memory(old, 6, old["content"], now=NOW)
    restated = seed_candidate("使用者一直在每週二和週六做伸展")
    restated.update(relation="update", target_memory_id=old_id)
    extract_pending_memories(
        ["週二和週六仍然是伸展日"], store=store, now=NOW,
        extractor=lambda *args, **kwargs: [restated],
    )
    [row] = store.all_memories()
    assert row["id"] == old_id and row["status"] == "active"
    assert row["frequency"] == 2
