"""Memory lifetime, mixed-input and task-path regressions; no external calls."""

from datetime import datetime, time, timedelta, timezone

import pytest

from app.memory.semantic import is_code_only_request, relation_query_texts
from app.memory.prompts import MEMORY_EXTRACTION_PROMPT
from app.memory.service import extract_pending_memories
from tests.test_memory_semantic import NOW, _candidate, _retriever, _store


@pytest.mark.parametrize("query", [
    "可以幫我把這段程式碼的變數改成駝峰命名嗎？",
    "請問能不能幫我重構這段程式碼？",
    "麻煩請幫我修改這段程式碼。",
    "Could you please refactor my code?",
    "Can you rename these variables to camelCase?",
])
def test_polite_code_tasks_do_not_retrieve_personal_memories(query):
    assert is_code_only_request(query)
    assert relation_query_texts(query) == []


@pytest.mark.parametrize("query", [
    "幫我修改程式碼。以前當過國小老師，後來退休了。",
    "幫我修改程式碼，以前當過國小老師。",
    "幫我修改程式碼。最近晚上較少外出走路。",
    "Please refactor this code. Retired after teaching for thirty years.",
    "幫我修改程式碼\n以前當過國小老師，退休了。",
    "寫程式已經四十年了。",
    "把程式當作退休後的興趣。",
])
def test_elided_subjects_in_mixed_input_are_not_classified_as_pure_tasks(query):
    assert not is_code_only_request(query)
    assert relation_query_texts(query) == [query]


@pytest.mark.parametrize("source", [
    "待分析的對話紀錄：\nAI：我每天喝咖啡。",
    "使用者：\nAI：我以前是老師。",
    "[第1輪]\n使用者： \nAI：我以前是老師。",
    "待分析的對話紀錄：",
])
def test_empty_user_transcript_never_falls_back_to_ai_or_scaffolding(source):
    assert relation_query_texts(source) == []


def test_user_multiline_continuations_survive_without_ai_lines_or_turn_headers():
    source = (
        "待分析的對話紀錄：\n[第1輪]\n使用者：我以前是國小老師。\n"
        "退休後每天散步。\nAI：我喜歡喝咖啡。\n[第2輪]\n"
        "使用者：最近膝蓋不舒服。\n所以晚上比較少出去走。\nAI：請多休息。"
    )
    assert relation_query_texts(source) == [
        "我以前是國小老師。\n退休後每天散步。",
        "最近膝蓋不舒服。\n所以晚上比較少出去走。",
    ]


def test_mixed_multiline_user_input_does_not_lose_personal_continuation():
    source = "使用者：幫我修改程式碼。\n以前當過國小老師。\nAI：我也寫程式。"
    assert relation_query_texts(source) == ["幫我修改程式碼。\n以前當過國小老師。"]


@pytest.mark.parametrize("source", [
    "我退休以前是國小老師。\n這張紙上寫著：\nAI：你好",
    "我喜歡寫程式。\n[第1輪]\n只是筆記中的標題。",
    "我收集老信。\n使用者：謝謝你",
])
def test_role_labels_inside_plain_user_notes_do_not_discard_personal_prefix(source):
    assert relation_query_texts(source) == [source]


def test_code_only_extraction_skips_unused_embedding_backfill_but_still_analyzes(tmp_path, monkeypatch):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者每天晚上會散步"), 6, "散步", now=NOW)
    retriever = _retriever()
    backfills = []
    monkeypatch.setattr(retriever, "backfill_store", lambda *args, **kwargs: backfills.append(1))
    seen = []

    def extractor(text, *, existing_memories, **kwargs):
        seen.append(existing_memories)
        return []

    summary = extract_pending_memories(
        ["幫我把這段程式碼的變數改成駝峰命名。"],
        store=store, retriever=retriever, extractor=extractor, now=NOW,
    )
    assert backfills == []
    assert seen == [[]]
    assert retriever.embedder.calls == []
    assert summary.stored_count == summary.relation_candidate_count == 0


@pytest.mark.parametrize("memory_type", ["fact", "routine", "goal", "relationship", "preference", "event"])
@pytest.mark.parametrize("latest_persistence", [0, 1, 2])
@pytest.mark.parametrize("via_service", [False, True])
def test_update_lifetime_follows_current_content_not_historical_peak(tmp_path, memory_type, latest_persistence, via_service):
    store = _store(tmp_path)
    original_persistence = 1 if latest_persistence == 2 else 2
    original = _candidate("使用者原本的資訊", memory_type=memory_type, persistence=original_persistence)
    if memory_type == "event" and original_persistence == 2:
        original["event_time"] = (NOW + timedelta(days=60)).isoformat()
    original_score = 4 + original_persistence
    row_id = store.save_memory(original, original_score, "原本資訊", now=NOW)
    latest = _candidate("使用者最新的資訊", memory_type=memory_type,
                        persistence=latest_persistence, relation="update", target_memory_id=row_id)
    latest["future_relevance"]["score"] = 1 if latest_persistence == 2 else 2
    if memory_type == "event" and latest_persistence == 2:
        latest["event_time"] = (NOW + timedelta(days=60)).isoformat()
    latest_score = 2 + latest["future_relevance"]["score"] + latest_persistence
    mentioned = NOW + timedelta(days=1)
    assert latest_score <= original_score
    if via_service:
        extract_pending_memories(["最新資訊"], store=store, now=mentioned,
                                 extractor=lambda *args, **kwargs: [latest])
    else:
        store.save_memory(latest, latest_score, "最新資訊", now=mentioned)
    [row] = store.all_memories()
    assert row["id"] == row_id and row["first_source_text"] == "原本資訊"
    assert row["frequency"] == 2 and row["total_score"] == original_score
    assert row["persistence"] == latest_persistence
    if latest_persistence == 0:
        # 2026-11-30: current until the end of the day it was said (Taipei), not expired the moment it was saved.
        end_of_day = datetime.combine(mentioned.date() + timedelta(days=1), time.min, tzinfo=mentioned.tzinfo)
        assert row["expires_at"] == end_of_day.astimezone(timezone.utc).isoformat()
    elif latest_persistence == 1:
        assert row["expires_at"] is not None
        assert store.expire_active(now=mentioned + timedelta(days=46)) == 1
    elif memory_type != "event":
        assert row["expires_at"] is None


def test_lifetime_seen_by_later_batch_sources_matches_committed_lifetime(tmp_path):
    store = _store(tmp_path)
    original = _candidate("使用者有膝蓋不適", memory_type="fact", persistence=2)
    row_id = store.save_memory(original, 6, "原本資訊", now=NOW)
    latest = _candidate("使用者最近有膝蓋不適", memory_type="fact", persistence=1,
                        relation="update", target_memory_id=row_id)
    seen_persistence = []

    def extractor(text, *, existing_memories, **kwargs):
        if text == "更新資訊":
            return [latest]
        seen_persistence.append(existing_memories[0]["persistence"])
        return []

    extract_pending_memories(["更新資訊", "下一輪"], store=store, now=NOW, extractor=extractor)
    assert seen_persistence == [1]
    assert store.all_memories()[0]["persistence"] == 1


@pytest.mark.parametrize("min_score", [float("nan"), float("inf"), float("-inf"), -1.1, 1.1])
def test_per_search_threshold_rejects_invalid_values_before_reading_or_encoding(tmp_path, min_score):
    store = _store(tmp_path)
    retriever = _retriever()
    with store.transaction() as connection:
        with pytest.raises(ValueError):
            retriever.search(["我喜歡散步"], connection=connection, min_score=min_score)


def test_family_relation_prompt_checks_identity_before_new_details():
    assert "relationship 必須先核對人物身分" in MEMORY_EXTRACTION_PROMPT
    assert "不可只因新增一個細節就標為 new" in MEMORY_EXTRACTION_PROMPT
    assert "不同的人必須分開" in MEMORY_EXTRACTION_PROMPT
    assert "身分不明時不可猜測是哪一位" in MEMORY_EXTRACTION_PROMPT
