"""Synthetic unit and storage integration tests; never call a real model."""
import json
import os
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event

import pytest

from app.health.storage import HealthObservationStore
from app.memory.context import build_memory_context, select_context_memories
from app.memory.scorer import calculate_memory_score, ground_candidate, memory_category
from app.memory.service import MemorySourceTurn, extract_pending_memories
from app.memory.storage import MemoryStore
from app.memory.transcript import format_conversation
from tests.test_memory import _candidate, _client

NOW = datetime(2026, 11, 17, 10, tzinfo=timezone(timedelta(hours=8)))


@pytest.fixture(params=["sqlite", "postgres"])
def stores(request, tmp_path):
    if request.param == "sqlite":
        store = MemoryStore(tmp_path / "memory.db")
        health = HealthObservationStore(store.db_path)
        store.initialize(now=NOW)
        yield store, health
        return
    dsn = os.getenv("VOCARE_INTEGRATION_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Disposable PostgreSQL integration database not configured")
    assert dsn.rsplit("/", 1)[-1].endswith("_test")
    import psycopg
    from app.integration.postgres import Database, PostgresMemoryStore, PostgresHealthStore
    with psycopg.connect(dsn) as connection:
        senior = connection.execute("INSERT INTO public.seniors(name) VALUES ('合成測試') RETURNING id").fetchone()[0]
    database = Database(dsn)
    store, health = PostgresMemoryStore(database, senior), PostgresHealthStore(database, senior)
    store.initialize(now=NOW)
    try:
        yield store, health
    finally:
        with psycopg.connect(dsn) as connection:
            connection.execute("DELETE FROM public.seniors WHERE id=%s", (senior,))


def extract(store, candidate, source="我喜歡茶", **kwargs):
    return extract_pending_memories([source], store=store, now=NOW,
        extractor=lambda *_args, **_kwargs: [candidate], **kwargs)


@pytest.mark.parametrize("candidate,source,accepted,category", [
    (_candidate(memory_type="preference", personalization=1, future_relevance=1, persistence=1), "請記住，我喜歡茶", True, "core"),
    (_candidate(personalization=1, future_relevance=0, persistence=2), "我每天早上散步", True, "core"),
    (_candidate(personalization=0, future_relevance=0, persistence=0), "今天天氣熱", False, "core"),
    (_candidate(memory_type="event", personalization=1, future_relevance=1, persistence=1,
                event_time="2026-11-18T14:00:00+08:00"), "明天家人來", True, "episodic"),
    (_candidate(memory_type="life_story", personalization=1, future_relevance=0, persistence=2), "童年種田的往事", True, "life_story"),
])
def test_type_specific_acceptance(candidate, source, accepted, category):
    decision = calculate_memory_score(candidate, source_text=source)
    assert decision.should_store is accepted and decision.category == category


@pytest.mark.parametrize("source", ["請記住但不要保存這件事", "別記住我的病情", "不用記錄", "Don't remember this", "忘掉剛剛的事"])
def test_refusal_overrides_high_score_and_explicit_request(stores, source):
    store, health = stores
    candidate = _candidate(personalization=2, future_relevance=2, persistence=2)
    assert not calculate_memory_score(candidate, source_text=source).should_store
    assert extract(store, candidate, source).stored_count == 0
    assert store.enqueue_turn(source, "知道了", turn_id="refused") is None
    assert store.count() == health.count() == 0


def test_health_request_has_no_score_or_permission_bypass(stores):
    store, health = stores
    candidate = _candidate(personalization=1, future_relevance=1, persistence=1)
    candidate["sensitive"] = "health"
    assert memory_category(candidate) == "health"
    assert extract(store, candidate, "請記住我最近睡不好").stored_count == 0
    store.set_memory_enabled(False)
    assert health.append_candidate(candidate, "最近睡不好", 1, now=NOW) is None
    with pytest.raises(ValueError):
        store.save_memory(candidate, 3, "請記住我最近睡不好", now=NOW)


def test_short_event_keeps_event_and_source_time_then_expires(stores):
    store, _ = stores
    event = _candidate(memory_type="event", personalization=1, future_relevance=1, persistence=1,
                       content="使用者明天下午兩點與朋友聚餐", event_time="2026-11-18T14:00:00+08:00")
    source = MemorySourceTurn("明天下午兩點與朋友聚餐", NOW)
    extract(store, event, source.source_text, source_turns=(source,))
    [row] = store.all_memories()
    assert row["event_time"] == event["event_time"]
    assert row["observed_at"] == NOW.astimezone(timezone.utc).isoformat()
    # 2026-11-30: two days after the dinner it is kept (outcome not yet known), then expires a week after.
    assert [row["id"] for row in store.retrieve_active(now=NOW + timedelta(days=3))] == [row["id"]]
    assert store.retrieve_active(now=NOW + timedelta(days=9)) == []
    assert store.expire_active(now=NOW + timedelta(days=9)) == 1


def test_literal_duplicate_is_one_row_even_when_model_says_new(stores):
    store, _ = stores
    candidate = _candidate(persistence=2)
    result = extract_pending_memories(["每天散步", "仍然每天散步"], store=store, now=NOW,
        extractor=lambda *_args, **_kwargs: [candidate])
    assert store.count() == 1 and result.new_count == 1 and result.update_count == 1
    # Also cover a duplicate outside the bounded relation shortlist.
    original = store.all_memories()[0]["id"]
    assert store.save_memory(candidate, 5, "再次說明", now=NOW) == original


def test_preference_block_rejects_paraphrases_until_owner_releases_it(stores):
    store, _ = stores
    original = _candidate(memory_type="preference", persistence=2, content="使用者喜歡喝豆漿")
    memory_id = store.save_memory(original, 6, "我喜歡喝豆漿", now=NOW)
    [row] = store.all_memories()
    store.manage_memory(memory_id, expected_updated_at=row["updated_at"], delete=True, block_resaving=True)

    assert store.memory_enabled() and store.count() == 0
    [rule] = store.management_page()["save_blocks"]
    assert set(rule) == {"id", "created_at"}
    with store.transaction() as connection:
        [stored] = connection.execute("SELECT fingerprint FROM memory_suppressions").fetchall()
        assert stored[0] == "preference-v1:" + rule["id"]
        assert "豆漿" not in stored[0]

    for text in ("使用者平常愛喝豆漿", "使用者最喜歡的飲料是豆漿", "使用者偏愛飲用豆漿"):
        changed = {**original, "content": text}
        assert extract(store, changed, "請記住，我平常愛喝豆漿").stored_count == 0
    opposite = {**original, "content": "使用者不喜歡喝豆漿"}
    unrelated = {**original, "content": "使用者喜歡喝烏龍茶"}
    assert extract(store, opposite, "我不喜歡喝豆漿").stored_count == 1
    assert extract(store, unrelated, "我喜歡喝烏龍茶").stored_count == 1

    store.release_save_block(rule["id"])
    assert store.count() == 2
    assert store.management_page()["save_blocks"] == []
    assert extract(store, {**original, "content": "使用者平常愛喝豆漿"}, "我平常愛喝豆漿").stored_count == 1


def test_unsupported_compound_preference_does_not_partially_commit_deletion(stores):
    store, _ = stores
    memory_id = store.save_memory(_candidate(memory_type="preference", content="使用者喜歡喝茶和咖啡"), 6, "我喜歡喝茶和咖啡", now=NOW)
    store.enqueue_turn("新的資料", "好的", turn_id="keep-pending")
    [row] = store.all_memories()
    with pytest.raises(ValueError, match="不支援"):
        store.manage_memory(memory_id, expected_updated_at=row["updated_at"], delete=True,
                            pause_after_delete=True, block_resaving=True)
    assert store.memory_enabled() and store.all_memories() == [row]
    assert [turn["turn_id"] for turn in store.pending_turns()] == ["keep-pending"]
    assert store.management_page()["save_blocks"] == []


def test_preference_correction_and_temporary_activity_keep_history(stores):
    store, _ = stores
    old = store.save_memory(_candidate(memory_type="preference", persistence=2, content="使用者喜歡豆漿"), 5, "我喜歡豆漿", now=NOW)
    new = _candidate(memory_type="preference", persistence=2, relation="conflict", target_memory_id=old, content="使用者現在不喜歡豆漿")
    extract(store, new, "我現在不喜歡豆漿了")
    habit = store.save_memory(_candidate(persistence=2), 5, "我每天散步", now=NOW)
    pause = _candidate(persistence=1, relation="conflict", target_memory_id=habit, content="使用者最近暫時沒有散步")
    extract(store, pause, "最近暫時沒有散步")
    assert store.all_memories()[0]["status"] == "superseded"
    assert old not in [row["id"] for row in store.retrieve_active(now=NOW)]
    store.expire_active(now=NOW + timedelta(days=31))
    assert not any(row["type"] == "routine" for row in store.retrieve_active(now=NOW + timedelta(days=31)))
    assert store.count() == 4  # Neither past preference nor habit was erased/revived.


def test_explicit_same_preference_reversal_preserves_history_when_model_proposes_update(stores):
    store, _ = stores
    old = store.save_memory(_candidate(memory_type="preference", persistence=2, content="使用者喜歡喝豆漿"),
                            6, "我喜歡喝豆漿", now=NOW)
    new = _candidate(memory_type="preference", persistence=2, relation="update", target_memory_id=old,
                     content="使用者現在不喜歡喝豆漿")
    result = extract(store, new, "我現在不喜歡喝豆漿了，以後不要推薦給我。")
    assert result.conflict_count == 1 and result.update_count == 0
    history, active = store.all_memories()
    assert history["id"] == old and history["status"] == "superseded"
    assert active["supersedes"] == old and active["status"] == "active"


def test_health_time_uncertainty_and_lifetime_follow_original_turn(stores):
    store, health = stores
    candidate = _candidate(memory_type="fact", persistence=1, content="使用者好像最近睡不好")
    candidate["sensitive"] = "health"
    said_at = NOW - timedelta(days=7)
    source = "我好像最近睡不好"
    extract(store, candidate, source, source_turns=(MemorySourceTurn(source, said_at),))
    [observation] = health.list_recent(now=NOW)
    assert observation.observed_at == said_at.astimezone(timezone.utc).isoformat()
    assert observation.state == "uncertain" and observation.confidence == "low"
    [row] = store.all_memories()
    # 2026-11-30: a recent symptom is current for 14 days from when it was said, then needs confirming again.
    assert row["expires_at"] == (said_at + timedelta(days=14)).astimezone(timezone.utc).isoformat()
    assert "尚未確認" in build_memory_context([row])


def test_symptoms_cannot_be_promoted_to_a_diagnosis(stores):
    store, _ = stores
    candidate = _candidate(memory_type="fact", content="使用者確診糖尿病")
    candidate["sensitive"] = "health"
    with pytest.raises(ValueError, match="diagnosis"):
        extract(store, candidate, "最近有點頭暈")
    assert store.count() == 0


@pytest.mark.parametrize("source,content", [
    ("我擔心是不是失智症", "使用者擔心自己可能罹患失智症"),
    ("會不會是糖尿病？", "使用者不確定是否患有糖尿病"),
])
def test_explicit_diagnostic_concerns_remain_uncertain_without_false_rejection(source, content):
    candidate = _candidate(memory_type="fact", content=content)
    candidate["sensitive"] = "health"
    result = ground_candidate(candidate, source)
    assert result["content"] == content and result["confidence"] == "low"
    assert candidate["confidence"] == "high"  # The model response is not mutated.


@pytest.mark.parametrize("source,content", [
    ("我擔心是不是失智症", "使用者患有失智症"),
    ("我擔心是不是失智症", "使用者擔心頭暈，已確診失智症"),
    ("醫師尚未確診失智症", "使用者已確診失智症"),
    ("我有點頭暈", "使用者可能罹患失智症"),
])
def test_an_uncertain_or_negative_source_cannot_certify_a_diagnosis(source, content):
    candidate = _candidate(memory_type="fact", content=content)
    candidate["sensitive"] = "health"
    with pytest.raises(ValueError):
        ground_candidate(candidate, source)


def test_explicit_reported_diagnosis_is_still_supported():
    candidate = _candidate(memory_type="fact", content="使用者經醫師確診糖尿病")
    candidate["sensitive"] = "health"
    assert ground_candidate(candidate, "醫師確診我是糖尿病")["confidence"] == "high"


@pytest.mark.parametrize("operation", ["edit", "delete", "pause"])
def test_management_invalidates_inflight_work_even_without_outbox(stores, operation):
    store, health = stores
    old = store.save_memory(_candidate(persistence=2), 5, "每天散步", now=NOW)
    row = store.all_memories()[0]
    entered, release = Event(), Event()
    def analyzer(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        value = _candidate(content="使用者最近睡不好")
        value["sensitive"] = "health"
        return [value]
    with ThreadPoolExecutor() as pool:
        job = pool.submit(extract_pending_memories, ["最近睡不好"], store=store, now=NOW, extractor=analyzer)
        assert entered.wait(5)
        try:
            if operation == "pause":
                store.set_memory_enabled(False)
            else:
                store.manage_memory(old, expected_updated_at=row["updated_at"], delete=operation == "delete", content="本人修正")
        finally:
            release.set()
        assert job.result(5).stored_count == 0
    assert health.count() == 0
    assert store.count() == (0 if operation == "delete" else 1)
    if operation == "edit":
        [row] = store.all_memories()
        assert row["content"] == "本人修正" and row["source_kind"] == "user_edit"
        assert row["confirmation_status"] == "user_confirmed"


def test_repeated_background_work_and_delete_do_not_recreate_a_turn(stores):
    store, _ = stores
    candidate = _candidate(persistence=2)
    store.enqueue_turn("每天散步", "知道了", turn_id="delivered", observed_at=NOW)
    assert extract(store, candidate, outbox_ids=("delivered",)).stored_count == 1
    assert extract(store, candidate, outbox_ids=("delivered",)).stored_count == 0
    [row] = store.all_memories()
    store.manage_memory(row["id"], expected_updated_at=row["updated_at"], delete=True)
    assert store.enqueue_turn("每天散步", "知道了", turn_id="delivered", observed_at=NOW) is None
    assert store.count() == 0 and store.pending_turns() == []


def test_deleted_content_is_suppressed_for_new_turn_ids_without_retaining_text(stores):
    store, _ = stores
    candidate = _candidate(persistence=2, content="使用者每天散步。")
    extract(store, candidate, "我每天散步")
    [row] = store.all_memories()
    store.manage_memory(row["id"], expected_updated_at=row["updated_at"], delete=True)
    repeated = dict(candidate, content="使用者 每天散步")
    assert extract(store, repeated, "我每天散步").stored_count == 0
    # A recollection question is not a new storage instruction.
    assert extract(store, repeated, "你還記住我每天散步嗎？").stored_count == 0
    with store.transaction() as db:
        [suppression] = db.execute("SELECT * FROM memory_suppressions").fetchall()
        assert len(suppression["fingerprint"]) == 64
        assert "使用者" not in str(dict(suppression))
    assert "suppression_key" not in json.dumps(store.management_page())
    assert extract(store, repeated, "請記住，我每天散步").stored_count == 1
    assert store.count() == 1


@pytest.mark.parametrize("pause", [True, False])
def test_delete_with_selected_pause_blocks_paraphrase_without_retaining_deleted_text(stores, pause):
    store, health = stores
    identifier = store.save_memory(_candidate(persistence=2, content="使用者喜歡喝豆漿"), 5, "我喜歡喝豆漿", now=NOW)
    store.enqueue_turn("待整理的合成文字", "好的", turn_id="before-deletion", observed_at=NOW)
    [row] = store.all_memories()
    store.manage_memory(identifier, expected_updated_at=row["updated_at"], delete=True, pause_after_delete=pause)
    assert store.memory_enabled() is not pause and store.pending_turns() == []
    assert store.count() == 0
    calls = []
    def analyze(*args, **kwargs):
        calls.append(True)
        return [_candidate(persistence=2, content="使用者平常愛喝豆漿")]
    result = extract_pending_memories(["平常愛喝的是豆漿"], store=store, now=NOW, extractor=analyze)
    assert result.stored_count == (0 if pause else 1)
    assert len(calls) == (0 if pause else 1)
    if pause:
        assert health.append_candidate({**_candidate(), "sensitive":"health"}, "最近睡不好", identifier, now=NOW) is None
        store.set_memory_enabled(True)
        assert store.pending_turns() == []
        assert store.enqueue_turn("待整理的合成文字", "好的", turn_id="before-deletion", observed_at=NOW) is None


def test_failed_delete_and_pause_roll_back_together(stores, monkeypatch):
    store, _ = stores
    identifier = store.save_memory(_candidate(persistence=2), 5, "我每天散步", now=NOW)
    before = store.all_memories()
    store.enqueue_turn("合成待整理", "好的", turn_id="keep-on-failure", observed_at=NOW)
    # Failure after pending invalidation, before the deletion can finish.
    monkeypatch.setattr(store, "_fingerprint", lambda *_: (_ for _ in ()).throw(RuntimeError("synthetic failure")))
    with pytest.raises(RuntimeError):
        store.manage_memory(identifier, expected_updated_at=before[0]["updated_at"], delete=True, pause_after_delete=True)
    assert store.memory_enabled() and store.all_memories() == before
    assert len(store.pending_turns()) == 1


def test_pause_write_failure_rolls_back_the_completed_delete(stores, monkeypatch):
    store, _ = stores
    identifier = store.save_memory(_candidate(persistence=2), 5, "我每天散步", now=NOW)
    before = store.all_memories()
    store.enqueue_turn("保留的待整理文字", "好的", turn_id="before-failed-pause", observed_at=NOW)
    transaction = store.transaction
    class FailingPauseConnection:
        def __init__(self, raw): self.raw = raw
        def __getattr__(self, name): return getattr(self.raw, name)
        def execute(self, statement, parameters=()):
            if statement == "UPDATE memory_settings SET enabled=0 WHERE id=1":
                raise RuntimeError("synthetic final pause failure")
            return self.raw.execute(statement, parameters)
    @contextmanager
    def fail_pause():
        with transaction() as connection:
            yield FailingPauseConnection(connection)
    monkeypatch.setattr(store, "transaction", fail_pause)
    with pytest.raises(RuntimeError, match="final pause failure"):
        store.manage_memory(identifier, expected_updated_at=before[0]["updated_at"], delete=True, pause_after_delete=True)
    assert store.all_memories() == before and store.memory_enabled()
    assert len(store.pending_turns()) == 1
    with store.transaction() as connection:
        assert connection.execute("SELECT * FROM memory_suppressions").fetchall() == []


@pytest.mark.parametrize("bad", [None, "true", 1, 0])
def test_delete_pause_option_must_be_a_literal_boolean(stores, bad):
    store, _ = stores
    identifier = store.save_memory(_candidate(persistence=2), 5, "我每天散步", now=NOW)
    before = store.all_memories()
    with pytest.raises(ValueError):
        store.manage_memory(identifier, expected_updated_at=before[0]["updated_at"], delete=True, pause_after_delete=bad)
    assert store.memory_enabled() and store.all_memories() == before


def test_edit_cannot_accidentally_pause_saving(stores):
    store, _ = stores
    identifier = store.save_memory(_candidate(persistence=2), 5, "我每天散步", now=NOW)
    before = store.all_memories()
    with pytest.raises(ValueError):
        store.manage_memory(identifier, expected_updated_at=before[0]["updated_at"], content="新內容", pause_after_delete=True)
    assert store.memory_enabled() and store.all_memories() == before


def test_deleted_fingerprint_boundary_does_not_claim_semantic_equivalence(tmp_path):
    """Document a limitation, not a guarantee that paraphrases are blocked."""
    store = MemoryStore(tmp_path / "fingerprint-boundary.db")
    store.initialize(now=NOW)
    identifier = store.save_memory(_candidate(persistence=2, content="使用者喜歡喝豆漿"), 5, "我喜歡喝豆漿", now=NOW)
    [row] = store.all_memories()
    store.manage_memory(identifier, expected_updated_at=row["updated_at"], delete=True)
    with store.transaction() as connection:
        assert store.is_suppressed("使用者 喜歡喝豆漿。", "一般重述", connection)
        assert not store.is_suppressed("使用者偏愛飲用豆漿", "一般重述", connection)
    assert store.all_memories() == []


def test_legacy_missing_event_and_observation_times_are_not_guessed(tmp_path):
    store = MemoryStore(tmp_path / "legacy-time-boundary.db")
    store.initialize(now=NOW)
    identifier = store.save_memory(_candidate(persistence=2), 5, "舊的合成習慣資料", now=NOW)
    with store.transaction() as connection:
        connection.execute("UPDATE memories SET observed_at=NULL,event_time=NULL,source_kind='legacy',confirmation_status='unconfirmed' WHERE id=?", (identifier,))
    before = store.all_memories()
    store.initialize(now=NOW + timedelta(days=10))
    assert store.all_memories() == before
    [entry] = store.management_page()["entries"]
    assert entry["observed_at"] is None and entry["event_time"] is None
    assert entry["source_kind"] == "legacy" and entry["confirmation_status"] == "unconfirmed"


def test_pause_then_resume_does_not_replay_discarded_work(stores):
    store, _ = stores
    store.enqueue_turn("我最近睡不好", "知道了", turn_id="queued", observed_at=NOW)
    store.set_memory_enabled(False)
    assert store.enqueue_turn("我頭暈", "知道了", turn_id="paused", observed_at=NOW) is None
    store.set_memory_enabled(True)
    for identifier in ("queued", "paused"):
        assert store.enqueue_turn("不應重建的對話", "知道了", turn_id=identifier) is None
    assert store.pending_turns() == []


def test_failed_atomic_batch_preserves_existing_data_and_pending_turn(stores, monkeypatch):
    store, health = stores
    original = store.save_memory(_candidate(persistence=2), 5, "原有習慣", now=NOW)
    before = store.all_memories()
    store.enqueue_turn("最近頭暈", "知道了", turn_id="retry", observed_at=NOW)
    def fail(*args, **kwargs):
        raise RuntimeError("synthetic health write failure")
    monkeypatch.setattr(HealthObservationStore, "append_candidate", fail)
    candidate = _candidate(content="最近頭暈", relation="conflict", target_memory_id=original)
    candidate["sensitive"] = "health"
    with pytest.raises(RuntimeError):
        extract(store, candidate, "最近頭暈", outbox_ids=("retry",))
    assert store.all_memories() == before and health.count() == 0
    assert len(store.pending_turns()) == 1


def test_retrieval_filters_sensitive_irrelevant_expired_and_untrusted_content():
    base = dict(status="active", confidence="high", type="fact", sensitive="none")
    rows = [dict(base, id=1, content="喜歡茶"),
        dict(base, id=2, sensitive="health", content="最近睡不好"),
        dict(base, id=3, content="舊偏好", status="superseded"),
        dict(base, id=4, content="過期行程", expires_at="2026-11-01T00:00:00+00:00"),
        dict(base, id=5, content="AI 猜的往事", source_kind="ai_generated"),
        dict(base, id=6, content="家屬照片背景", source_kind="family_note")]
    assert [row["id"] for row in select_context_memories(rows, "喝什麼茶", now=NOW)] == [1]
    assert 2 in [row["id"] for row in select_context_memories(rows, "最近睡眠如何", now=NOW)]
    assert select_context_memories([], "我的童年發生過什麼", now=NOW) == []


def test_ai_description_cannot_be_the_users_evidence_quote():
    from app.memory.extractor import MemoryExtractionError, extract_candidate_memories
    candidate = _candidate(memory_type="life_story", content="使用者童年在海邊玩")
    candidate["evidence_quote"] = "童年在海邊玩"
    text = format_conversation([("我不記得照片的事", "照片描述猜測你童年在海邊玩")])
    with pytest.raises(MemoryExtractionError, match="original user's words"):
        extract_candidate_memories(text, client=_client(json.dumps({"candidate_memories": [candidate]})), now=NOW)


def test_story_confirmation_is_distinct_from_a_generated_description(stores):
    store, _ = stores
    candidate = _candidate(memory_type="life_story", persistence=2, content="使用者小時候在嘉義跟阿公種田")
    turn = MemorySourceTurn("對，沒錯", NOW, photo_id="synthetic-photo",
        assistant_context="你剛剛說小時候在嘉義跟阿公種田，是這樣嗎？")
    extract(store, candidate, turn.source_text, source_turns=(turn,))
    [row] = store.all_memories()
    assert row["source_kind"] == "user_confirmation" and row["confirmation_status"] == "user_confirmed"
    assert json.loads(row["source_text"])["turns"][0]["user_text"] == "對，沒錯"
    assert store.photo_memory_ids("synthetic-photo") == {row["id"]}


@pytest.mark.parametrize("reply", ["嗯", "嗯嗯。", "好", "好的", "我不記得", "不確定", "我不知道"])
def test_ambiguous_acknowledgement_cannot_become_an_assistant_generated_story(tmp_path, reply):
    store = MemoryStore(tmp_path / "ambiguous-story.db"); store.initialize(now=NOW)
    candidate = _candidate(memory_type="life_story", persistence=2, content="使用者童年在海邊學游泳")
    turn = MemorySourceTurn(reply, NOW, assistant_context="AI 描述猜測你童年在海邊學游泳，對嗎？")
    result = extract(store, candidate, reply, source_turns=(turn,))
    assert result.stored_count == 0 and result.rejected_count == 1 and store.count() == 0


def test_embedding_completing_after_delete_does_not_retain_deleted_content(stores):
    import numpy as np
    from app.memory.semantic import MemorySemanticRetriever
    store, _ = stores
    identifier = store.save_memory(_candidate(persistence=2), 5, "我每天散步", now=NOW)
    [row] = store.all_memories()
    class Embedder:
        model_name = "synthetic-e5"
        def encode(self, texts, *, kind):
            store.manage_memory(identifier, expected_updated_at=row["updated_at"], delete=True)
            return np.array([[1., 0.]], dtype=np.float32)
    MemorySemanticRetriever(Embedder()).index_memory_store(store, identifier, row["content"], now=NOW)
    with store.transaction() as connection:
        assert connection.execute("SELECT * FROM memory_embeddings").fetchall() == []
    assert store.count() == 0


def test_an_automatic_concurrent_update_cannot_be_overwritten(stores):
    store, _ = stores
    identifier = store.save_memory(_candidate(persistence=2), 5, "每天散步", now=NOW)
    def analyzer(*args, **kwargs):
        newer = _candidate(relation="update", target_memory_id=identifier, content="最新版本")
        store.save_memory(newer, 4, "新的證據", now=NOW + timedelta(seconds=1))
        return [_candidate(relation="update", target_memory_id=identifier, content="舊背景工作的版本")]
    with pytest.raises(ValueError, match="changed during extraction"):
        extract_pending_memories(["舊證據"], store=store, now=NOW, extractor=analyzer)
    assert store.all_memories()[0]["content"] == "最新版本"


def test_background_batches_expose_each_original_turn_time(stores):
    store, _ = stores
    turns = (MemorySourceTurn("明天朋友來", NOW - timedelta(days=2)), MemorySourceTurn("明天女兒來", NOW))
    seen = []
    def analyzer(source, **kwargs):
        seen.extend(json.loads(source)["turns"])
        return []
    extract_pending_memories([format_conversation((turn.source_text, "知道了") for turn in turns)],
        source_turns=turns, store=store, now=NOW, extractor=analyzer)
    assert [turn["observed_at"] for turn in seen] == [turn.observed_at.isoformat() for turn in turns]


def test_ranking_uses_relevance_then_current_certainty_and_time():
    common = dict(type="preference", sensitive="none", status="active", content="喜歡的活動")
    rows = [dict(common, id=1, confidence="low", observed_at=(NOW-timedelta(days=20)).isoformat()),
            dict(common, id=2, confidence="high", observed_at=NOW.isoformat()),
            dict(common, id=3, confidence="high", observed_at=NOW.isoformat())]
    selected = select_context_memories(rows, "活動", now=NOW, semantic_scores={1:0.95, 2:0.95, 3:0.5})
    assert [row["id"] for row in selected] == [2, 1, 3]


def test_no_related_story_provides_no_invented_personal_background(tmp_path):
    import asyncio
    from app.agent.executor import AgentExecutor
    from tests.test_memory_semantic import FakeEmbedder
    from app.memory.semantic import MemorySemanticRetriever
    store = MemoryStore(tmp_path / "memory.db"); store.initialize()
    store.save_memory(_candidate(memory_type="life_story", persistence=2, content="使用者童年學過音樂"), 5, "童年學過音樂")
    retriever = MemorySemanticRetriever(FakeEmbedder()); retriever.backfill_store(store)
    _, context = asyncio.run(AgentExecutor(llm=None, memory_store=store, life_story_retriever=retriever)._load_memory("我以前養過什麼動物"))
    assert context == "目前沒有可用的長期記憶。"


@pytest.mark.skipif(not os.getenv("VOCARE_INTEGRATION_TEST_DATABASE_URL"), reason="Disposable PostgreSQL database required")
def test_postgres_same_turn_ids_and_processed_receipts_are_owner_scoped():
    from tests.test_vocare_integration import DSN
    import psycopg
    from app.integration.postgres import Database, PostgresMemoryStore
    assert DSN.rsplit("/", 1)[-1].endswith("_test")
    with psycopg.connect(DSN) as db:
        ids = [db.execute("INSERT INTO public.seniors(name) VALUES ('合成隔離測試') RETURNING id").fetchone()[0] for _ in range(2)]
    try:
        one, two = [PostgresMemoryStore(Database(DSN), senior) for senior in ids]
        one.initialize(); two.initialize()
        one.enqueue_turn("第一位的偏好", "好的", turn_id="same-client-id", observed_at=NOW)
        two.enqueue_turn("第二位的偏好", "好的", turn_id="same-client-id", observed_at=NOW)
        assert one.pending_turns()[0]["user_text"] == "第一位的偏好"
        assert two.pending_turns()[0]["user_text"] == "第二位的偏好"
        with one.transaction() as db:
            one.acknowledge_turns(("same-client-id",), db)
        with two.transaction() as db:
            assert db.execute("SELECT * FROM memory_processed_turns").fetchall() == []
            assert db.raw.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()["rolsuper"] is False
        assert len(two.pending_turns()) == 1
        identifier = one.save_memory(_candidate(persistence=2), 5, "我每天散步", now=NOW)
        [row] = one.all_memories()
        one.manage_memory(identifier, expected_updated_at=row["updated_at"], delete=True)
        with two.transaction() as db:
            assert db.execute("SELECT * FROM memory_suppressions").fetchall() == []
            assert not two.is_suppressed(row["content"], "一般重述", db)
    finally:
        with psycopg.connect(DSN) as db:
            db.execute("DELETE FROM public.seniors WHERE id=ANY(%s)", (ids,))
