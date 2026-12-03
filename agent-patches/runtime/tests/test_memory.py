import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import Event
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.memory.extractor import MemoryExtractionError, extract_candidate_memories
from app.memory.context import (
    MEMORY_USAGE_INSTRUCTIONS,
    build_memory_context,
    build_memory_system_prompt,
)
from app.memory.scorer import calculate_memory_score
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore
from app.memory.test_memory_pipeline import EVALUATION_VERSION, TEST_CASES, run_baseline


def _candidate(
    *,
    personalization=2,
    future_relevance=1,
    persistence=1,
    relation="new",
    target_memory_id=None,
    memory_type="routine",
    content="使用者會散步",
    event_time=None,
):
    return {
        "type": memory_type,
        "content": content,
        "personalization": {"score": personalization, "reason": "r"},
        "future_relevance": {"score": future_relevance, "reason": "r"},
        "persistence": {"score": persistence, "reason": "r"},
        "confidence": "high",
        "sensitive": "none",
        "event_time": event_time,
        "relation": relation,
        "target_memory_id": target_memory_id,
    }


def _financial_candidate():
    candidate = _candidate(personalization=2, future_relevance=2, persistence=2)
    candidate.update(
        {
            "type": "fact",
            "content": "使用者每月退休金約三萬元",
            "sensitive": "financial",
        }
    )
    return candidate


class FakeCompletions:
    def __init__(self, content):
        self.content = content
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.content), finish_reason="stop")]
        )


class FakeRateLimitError(Exception):
    status_code = 429


@pytest.mark.parametrize("response", [
    SimpleNamespace(choices=[]), SimpleNamespace(choices=None), SimpleNamespace(),
    SimpleNamespace(choices=[SimpleNamespace(message=None)]),
    SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content={}))]),
])
def test_malformed_memory_completion_raises_controlled_error(response):
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs: response)))
    with pytest.raises(MemoryExtractionError):
        extract_candidate_memories("我最近沒睡好", client=client)


class FlakyCompletions(FakeCompletions):
    def __init__(self, content):
        super().__init__(content)
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        if self.calls < 3:
            raise FakeRateLimitError("slow down")
        return super().create(**kwargs)


def _client(content):
    completions = FakeCompletions(content)
    return SimpleNamespace(
        chat=SimpleNamespace(completions=completions), completions=completions
    )


def test_memory_score_stores_at_threshold_four():
    decision = calculate_memory_score(_candidate())
    assert decision.total_score == 4
    assert decision.should_store is True


def test_confidence_does_not_change_the_score():
    candidate = _candidate(personalization=1, future_relevance=1, persistence=1)
    candidate["confidence"] = "low"
    assert calculate_memory_score(candidate).total_score == 3
    assert calculate_memory_score(candidate).should_store is False


@pytest.mark.parametrize("bad_score", [-1, 3, 1.5, "2", True])
def test_memory_score_rejects_invalid_dimension_scores(bad_score):
    with pytest.raises(ValueError):
        calculate_memory_score(_candidate(personalization=bad_score))


def test_extractor_uses_strict_schema_and_returns_multiple_candidates():
    content = json.dumps({"candidate_memories": [_candidate(), _candidate()]})
    client = _client(content)
    actual = extract_candidate_memories("我散步，也有一個約。", client=client)
    assert len(actual) == 2
    kwargs = client.completions.kwargs
    assert kwargs["model"] == "openai/gpt-oss-120b"
    assert kwargs["temperature"] == 0
    assert kwargs["response_format"]["type"] == "json_schema"
    assert kwargs["response_format"]["json_schema"]["strict"] is True
    item_schema = kwargs["response_format"]["json_schema"]["schema"]["properties"][
        "candidate_memories"
    ]["items"]
    assert "relation" in item_schema["required"]
    assert "target_memory_id" in item_schema["required"]
    assert "event_time" in item_schema["required"]


def test_extractor_uses_injected_today_and_accepts_timezone_aware_event_time():
    event_time = "2026-09-09T14:00:00+08:00"
    candidate = _candidate(
        memory_type="event",
        persistence=2,
        content="使用者下週三下午兩點看醫生",
        event_time=event_time,
    )
    client = _client(json.dumps({"candidate_memories": [candidate]}))
    now = datetime(2026, 9, 6, 10, tzinfo=timezone(timedelta(hours=8)))

    actual = extract_candidate_memories("下週三下午兩點看醫生", client=client, now=now)

    assert actual[0]["event_time"] == event_time
    system_prompt = client.completions.kwargs["messages"][0]["content"]
    assert "今天是 2026-09-06" in system_prompt


def test_extractor_sends_existing_memories_and_accepts_a_valid_update():
    candidate = _candidate(relation="update", target_memory_id=12)
    client = _client(json.dumps({"candidate_memories": [candidate]}))
    existing = [
        {
            "id": 12,
            "type": "routine",
            "content": "使用者每天晚上散步",
            "confidence": "high",
        }
    ]
    actual = extract_candidate_memories(
        "我平常晚上都會散步", client=client, existing_memories=existing
    )
    assert actual[0]["relation"] == "update"
    prompt = client.completions.kwargs["messages"][-1]["content"]
    assert '"id": 12' in prompt
    assert "我平常晚上都會散步" in prompt


@pytest.mark.parametrize(
    "candidate",
    [
        _candidate(relation="new", target_memory_id=12),
        _candidate(relation="update", target_memory_id=999),
        _candidate(
            relation="conflict",
            target_memory_id=12,
            memory_type="preference",
        ),
    ],
)
def test_extractor_rejects_invalid_relation_targets(candidate):
    client = _client(json.dumps({"candidate_memories": [candidate]}))
    existing = [
        {
            "id": 12,
            "type": "routine",
            "content": "使用者每天晚上散步",
            "confidence": "high",
        }
    ]
    with pytest.raises(MemoryExtractionError):
        extract_candidate_memories("新訊息", client=client, existing_memories=existing)


def test_extractor_keeps_json_object_mode_for_the_requested_llama_model():
    client = _client(json.dumps({"candidate_memories": []}))
    extract_candidate_memories(
        "今天很熱", client=client, model="llama-3.3-70b-versatile"
    )
    assert client.completions.kwargs["response_format"] == {"type": "json_object"}


def test_extractor_returns_empty_for_blank_text_without_api_call():
    assert extract_candidate_memories("  ", client=object()) == []


def test_extractor_retries_rate_limits_with_bounded_exponential_backoff(
    monkeypatch,
):
    completions = FlakyCompletions(json.dumps({"candidate_memories": []}))
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    sleeps = []
    monkeypatch.setattr("app.memory.extractor.time.sleep", sleeps.append)
    assert extract_candidate_memories("你好", client=client) == []
    assert completions.calls == 3
    assert sleeps == [1.0, 2.0]


def test_extractor_stops_retrying_after_the_configured_limit(monkeypatch):
    class AlwaysLimited:
        def create(self, **_kwargs):
            raise FakeRateLimitError("still limited")

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=AlwaysLimited())
    )
    monkeypatch.setattr("app.memory.extractor.time.sleep", lambda _: None)
    with pytest.raises(MemoryExtractionError, match="still limited"):
        extract_candidate_memories("你好", client=client, max_attempts=2)


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", '{"candidate_memories": {}}'],
)
def test_extractor_rejects_unusable_json(content):
    with pytest.raises(MemoryExtractionError):
        extract_candidate_memories("有內容", client=_client(content))


def test_baseline_saves_decisions_without_calling_a_real_model(tmp_path):
    results, output = run_baseline(
        test_cases=["我每天散步"],
        extractor=lambda _: [_candidate()],
        output_dir=tmp_path,
    )
    assert results[0]["memories"][0]["total_score"] == 4
    assert results[0]["memories"][0]["should_store"] is True
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["evaluation_version"] == "v2"
    assert payload["threshold"] == 4
    assert payload["results"] == results


def test_memory_v2_evaluation_set_has_twenty_fixed_cases():
    assert EVALUATION_VERSION == "v2"
    assert len(TEST_CASES) == 20
    assert "下個月左右可能會去台中看朋友。" in TEST_CASES
    assert "這家餐廳的菜我覺得還可以。" in TEST_CASES


def test_empty_memory_context_is_explicit():
    assert build_memory_context([]) == "目前沒有可用的長期記憶。"


def test_low_confidence_memory_is_marked_unconfirmed_in_system_context():
    memories = [
        {
            "content": "使用者最近有時候會忘記吃藥",
            "confidence": "low",
        },
        {"content": "使用者每天晚上散步", "confidence": "high"},
    ]
    context = build_memory_context(memories)
    assert "忘記吃藥（尚未確認）" in context
    assert "每天晚上散步（尚未確認）" not in context

    prompt = build_memory_system_prompt("請使用繁體中文", memories)
    assert MEMORY_USAGE_INSTRUCTIONS in prompt
    assert "不要把它當作已確認的事實" in prompt
    assert context in prompt


def test_sqlite_store_saves_source_scores_frequency_and_timestamps(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize()
    row_id = store.save_memory(
        _candidate(), total_score=4, source_text="我平常會出去散步。"
    )

    rows = store.retrieve_recent(excluded_sensitive=())
    assert len(rows) == 1
    row = rows[0]
    assert row["id"] == row_id
    assert row["source_text"] == "我平常會出去散步。"
    assert row["personalization"] == 2
    assert row["future_relevance"] == 1
    assert row["persistence"] == 1
    assert row["total_score"] == 4
    assert row["frequency"] == 1
    assert row["created_at"]
    assert row["updated_at"]


def test_recent_retrieval_excludes_financial_by_default(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize()
    store.save_memory(_candidate(), 4, "我會散步")
    store.save_memory(_financial_candidate(), 6, "我退休金三萬")

    assert [row["sensitive"] for row in store.retrieve_recent()] == ["none"]
    assert {row["sensitive"] for row in store.retrieve_recent(excluded_sensitive=())} == {
        "none",
        "financial",
    }


def test_pending_extraction_stores_only_threshold_candidates_with_source(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize()
    accepted = _candidate(personalization=2, future_relevance=1, persistence=1)
    rejected = _candidate(personalization=1, future_relevance=1, persistence=1)

    summary = extract_pending_memories(
        ["我會散步", "今天好熱"],
        store=store,
        extractor=lambda text, **_: [accepted] if "散步" in text else [rejected],
    )
    assert summary.source_count == 2
    assert summary.candidate_count == 2
    assert summary.stored_count == 1
    assert summary.rejected_count == 1
    assert store.retrieve_recent()[0]["source_text"] == "我會散步"


def test_extraction_error_does_not_commit_a_partial_batch(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize()

    def extractor(text, **_):
        if text == "second":
            raise MemoryExtractionError("failed")
        return [_candidate()]

    with pytest.raises(MemoryExtractionError):
        extract_pending_memories(
            ["first", "second"], store=store, extractor=extractor
        )
    assert store.count() == 0


def test_slow_extractor_does_not_hold_the_sqlite_write_lock(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize()
    entered = Event()
    release = Event()

    def slow_extractor(_text, **_):
        entered.set()
        assert release.wait(timeout=2.0)
        return []

    with ThreadPoolExecutor(max_workers=2) as pool:
        extraction = pool.submit(
            extract_pending_memories,
            ["slow"],
            store=store,
            extractor=slow_extractor,
        )
        assert entered.wait(timeout=1.0)
        concurrent_db_use = pool.submit(store.initialize)
        try:
            assert concurrent_db_use.result(timeout=0.5) == 0
        except FutureTimeout:
            pytest.fail("Memory extraction held the SQLite lock during the LLM call")
        finally:
            release.set()
        assert extraction.result(timeout=2.0).stored_count == 0


def test_initialize_migrates_an_existing_database_without_losing_rows(tmp_path):
    db_path = tmp_path / "legacy.db"
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL, content TEXT NOT NULL, source_text TEXT NOT NULL,
            personalization INTEGER NOT NULL, future_relevance INTEGER NOT NULL,
            persistence INTEGER NOT NULL, total_score INTEGER NOT NULL,
            confidence TEXT NOT NULL, sensitive TEXT NOT NULL,
            frequency INTEGER DEFAULT 1, created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        INSERT INTO memories (
            type, content, source_text, personalization, future_relevance,
            persistence, total_score, confidence, sensitive, created_at, updated_at
        ) VALUES ('preference', '使用者喜歡散步', '我喜歡散步', 2, 1, 2, 5,
                  'high', 'none', '2026-01-01', '2026-01-01')
        """
    )
    connection.commit()
    connection.close()

    store = MemoryStore(db_path)
    store.initialize()
    row = store.all_memories()[0]
    assert row["content"] == "使用者喜歡散步"
    assert row["status"] == "active"
    assert row["relation"] == "new"
    assert row["supersedes"] is None
    assert row["first_source_text"] == "我喜歡散步"
    assert row["expires_at"] is None


def test_update_reuses_the_row_and_increments_frequency(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize()
    unconfirmed = _candidate()
    unconfirmed["confidence"] = "low"
    row_id = store.save_memory(unconfirmed, 4, "我好像會散步")
    updated = _candidate(
        personalization=2,
        future_relevance=2,
        persistence=2,
        relation="update",
        target_memory_id=row_id,
        content="使用者每天晚上散步",
    )
    assert store.save_memory(updated, 6, "我每天晚上都會散步") == row_id

    rows = store.all_memories()
    assert len(rows) == 1
    assert rows[0]["frequency"] == 2
    assert rows[0]["relation"] == "update"
    assert rows[0]["first_source_text"] == "我好像會散步"
    assert rows[0]["source_text"] == "我每天晚上都會散步"
    assert rows[0]["total_score"] == 6
    assert rows[0]["confidence"] == "high"


def test_conflict_keeps_history_and_retrieves_only_the_new_active_row(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize()
    old_id = store.save_memory(
        _candidate(content="使用者每天晚上散步"),
        6,
        "我每天晚上都散步",
    )
    conflict = _candidate(
        relation="conflict",
        target_memory_id=old_id,
        content="使用者最近因膝蓋不適減少晚上散步",
    )
    new_id = store.save_memory(
        conflict, 5, "我最近膝蓋不好，晚上比較少出去走了"
    )

    rows = store.all_memories()
    assert [(row["id"], row["status"]) for row in rows] == [
        (old_id, "superseded"),
        (new_id, "active"),
    ]
    assert rows[1]["relation"] == "conflict"
    assert rows[1]["supersedes"] == old_id
    assert [row["id"] for row in store.retrieve_recent()] == [new_id]


def test_pending_batch_can_update_a_memory_created_earlier_in_the_same_batch(
    tmp_path,
):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize()

    def extractor(text, *, existing_memories, now):
        if not existing_memories:
            return [_candidate()]
        return [
            _candidate(
                relation="update",
                target_memory_id=existing_memories[0]["id"],
                content="使用者每天晚上散步",
            )
        ]

    summary = extract_pending_memories(
        ["我喜歡散步", "我每天晚上散步"],
        store=store,
        extractor=extractor,
    )
    assert summary.new_count == 1
    assert summary.update_count == 1
    assert summary.conflict_count == 0
    assert store.count() == 1
    assert store.retrieve_recent()[0]["frequency"] == 2


def test_stable_routine_never_expires(tmp_path):
    now = datetime(2026, 9, 6, 10, tzinfo=timezone(timedelta(hours=8)))
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=now)

    store.save_memory(
        _candidate(
            personalization=2,
            future_relevance=2,
            persistence=2,
            content="使用者每天晚上散步",
        ),
        6,
        "每天晚上散步",
        now=now,
    )

    row = store.all_memories()[0]
    assert row["expires_at"] is None
    assert row["first_source_text"] == "每天晚上散步"


def test_explicit_event_is_kept_a_week_after_event_time(tmp_path):
    # 2026-11-30: past its time an event is not done; it stays a week so how it went can be asked.
    tz = timezone(timedelta(hours=8))
    now = datetime(2026, 9, 6, 10, tzinfo=tz)
    event_time = "2026-09-09T14:00:00+08:00"
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=now)
    row_id = store.save_memory(
        _candidate(
            memory_type="event",
            personalization=2,
            future_relevance=2,
            persistence=2,
            content="使用者下週三下午兩點看醫生",
            event_time=event_time,
        ),
        6,
        "下週三下午兩點看醫生",
        now=now,
    )

    assert store.all_memories()[0]["expires_at"] == "2026-09-16T06:00:00+00:00"
    assert store.expire_active(now=datetime(2026, 9, 10, 14, 1, tzinfo=tz)) == 0
    assert store.expire_active(now=datetime(2026, 9, 16, 14, 1, tzinfo=tz)) == 1
    assert store.all_memories()[0]["id"] == row_id
    assert store.all_memories()[0]["status"] == "expired"
    assert store.retrieve_recent() == []


def test_initialize_expires_stale_active_memories(tmp_path):
    now = datetime(2026, 9, 6, 10, tzinfo=timezone.utc)
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=now)
    store.save_memory(_candidate(persistence=1), 4, "我最近會散步", now=now)

    assert store.initialize(now=now + timedelta(days=31)) == 1
    assert store.all_memories()[0]["status"] == "expired"


def test_extract_expires_stale_memories_before_relation_matching(tmp_path):
    now = datetime(2026, 9, 6, 10, tzinfo=timezone.utc)
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=now)
    store.save_memory(_candidate(persistence=1), 4, "我最近會散步", now=now)

    def extractor(_text, *, existing_memories, now):
        assert existing_memories == []
        return []

    summary = extract_pending_memories(
        ["今天很好"],
        store=store,
        extractor=extractor,
        now=now + timedelta(days=31),
    )

    assert summary.expired_count == 1
    assert store.all_memories()[0]["status"] == "expired"


def test_temporary_conflict_expires_without_reviving_superseded_memory(tmp_path):
    tz = timezone(timedelta(hours=8))
    now = datetime(2026, 9, 6, 10, tzinfo=tz)
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=now)
    old_id = store.save_memory(
        _candidate(
            personalization=2,
            future_relevance=2,
            persistence=2,
            content="使用者每天晚上散步",
        ),
        6,
        "我每天晚上散步",
        now=now,
    )
    conflict = _candidate(
        personalization=2,
        future_relevance=2,
        persistence=1,
        relation="conflict",
        target_memory_id=old_id,
        content="使用者最近因膝蓋不適減少晚上散步",
    )
    new_id = store.save_memory(
        conflict,
        5,
        "我最近膝蓋不好，晚上比較少出去走了",
        now=now,
    )

    rows = store.all_memories()
    assert rows[1]["expires_at"] == "2026-10-06T02:00:00+00:00"
    assert store.expire_active(now=now + timedelta(days=31)) == 1
    rows = store.all_memories()
    assert [(row["id"], row["status"]) for row in rows] == [
        (old_id, "superseded"),
        (new_id, "expired"),
    ]
    assert store.retrieve_recent() == []


def test_update_renews_a_temporary_memory_expiration(tmp_path):
    tz = timezone(timedelta(hours=8))
    first_seen = datetime(2026, 9, 6, 10, tzinfo=tz)
    mentioned_again = first_seen + timedelta(days=20)
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=first_seen)
    row_id = store.save_memory(
        _candidate(
            memory_type="fact",
            personalization=2,
            future_relevance=2,
            persistence=1,
            content="使用者最近膝蓋不適",
        ),
        5,
        "我最近膝蓋不太好",
        now=first_seen,
    )
    original_expiration = store.all_memories()[0]["expires_at"]
    update = _candidate(
        memory_type="fact",
        personalization=2,
        future_relevance=2,
        persistence=1,
        relation="update",
        target_memory_id=row_id,
        content="使用者膝蓋仍然不適",
    )

    store.save_memory(update, 5, "膝蓋還是不太行", now=mentioned_again)

    row = store.all_memories()[0]
    assert row["expires_at"] == "2026-10-26T02:00:00+00:00"
    assert row["expires_at"] > original_expiration
    assert row["frequency"] == 2


def test_lower_quality_update_keeps_historical_peak_but_uses_current_lifetime(tmp_path):
    now = datetime(2026, 9, 6, 10, tzinfo=timezone(timedelta(hours=8)))
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=now)
    original = _candidate(
        memory_type="fact",
        personalization=2,
        future_relevance=2,
        persistence=2,
        content="使用者常常忘記吃藥",
    )
    original["sensitive"] = "health"
    row_id = store.save_memory(
        original,
        6,
        "我真的常常忘記吃藥",
        now=now,
    )
    uncertain = _candidate(
        memory_type="fact",
        personalization=2,
        future_relevance=2,
        persistence=1,
        relation="update",
        target_memory_id=row_id,
        content="使用者好像偶爾會忘記吃藥",
    )
    uncertain["confidence"] = "low"
    uncertain["sensitive"] = "health"

    store.save_memory(
        uncertain,
        5,
        "我好像偶爾會忘記吃藥吧",
        now=now + timedelta(days=1),
    )

    row = store.all_memories()[0]
    assert row["confidence"] == "high"
    assert row["total_score"] == 6
    assert (
        row["personalization"], row["future_relevance"], row["persistence"]
    ) == (2, 2, 1)
    assert row["frequency"] == 2
    assert row["first_source_text"] == "我真的常常忘記吃藥"
    assert row["source_text"] == "我好像偶爾會忘記吃藥吧"
    assert row["expires_at"] == (now + timedelta(days=31)).astimezone(timezone.utc).isoformat()
