"""Health observations, trend analysis, and Memory/Agent integration tests."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.agent.service import build_agent_executor
from app.health.analyzer import HealthTrendAnalyzer
from app.health.provider import HealthTrendProvider
from app.health.storage import HealthObservationStore
from app.llm.provider import LLMReply
from app.memory.extractor import MemoryExtractionError
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore
from app.personalization.storage import PersonalizationStore


TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 9, 8, 12, tzinfo=TZ)


def _candidate(
    content: str,
    *,
    confidence: str = "high",
    sensitive: str = "health",
    relation: str = "new",
    target_memory_id: int | None = None,
    memory_type: str = "fact",
    event_time: str | None = None,
) -> dict:
    return {
        "type": memory_type,
        "content": content,
        "personalization": {"score": 2, "reason": "test"},
        "future_relevance": {"score": 2, "reason": "test"},
        "persistence": {"score": 2, "reason": "test"},
        "confidence": confidence,
        "sensitive": sensitive,
        "event_time": event_time,
        "relation": relation,
        "target_memory_id": target_memory_id,
    }


def _append(
    store: HealthObservationStore,
    content: str,
    *,
    days_ago: int,
    confidence: str = "high",
    memory_id: int = 1,
) -> None:
    observation_id = store.append_candidate(
        _candidate(content, confidence=confidence),
        content,
        memory_id,
        now=NOW - timedelta(days=days_ago),
    )
    assert observation_id is not None


def _window(topic, days: int):
    return next(window for window in topic.windows if window.days == days)


def test_sleep_report_counts_mentions_in_7_14_and_30_day_windows(tmp_path) -> None:
    store = HealthObservationStore(tmp_path / "memory.db")
    _append(store, "使用者最近睡不好", days_ago=1)
    _append(store, "使用者最近好像有時候失眠", days_ago=4, confidence="low")
    _append(store, "使用者半夜常醒來", days_ago=10)
    _append(store, "使用者難入睡", days_ago=20)

    report = HealthTrendAnalyzer(store).analyze(
        "我最近睡眠狀況怎麼樣？",
        now=NOW,
    )

    assert report.status == "ok"
    assert report.requested_category == "sleep"
    assert len(report.topics) == 1
    topic = report.topics[0]
    assert topic.trend == "persistent"
    assert _window(topic, 7).event_count == 2
    assert _window(topic, 7).uncertain_count == 1
    assert _window(topic, 14).event_count == 3
    assert _window(topic, 30).event_count == 4
    assert "2 次提到睡眠" in report.summary
    assert "1 次仍屬尚未確認" in report.summary


def test_latest_resolved_observation_closes_the_current_trend(tmp_path) -> None:
    store = HealthObservationStore(tmp_path / "memory.db")
    _append(store, "使用者最近睡不好", days_ago=5)
    _append(store, "使用者的睡眠已經改善", days_ago=1)

    report = HealthTrendAnalyzer(store).analyze("我最近睡眠如何？", now=NOW)

    assert report.topics[0].trend == "resolved_or_denied"
    assert report.topics[0].latest_state == "resolved"
    assert _window(report.topics[0], 7).event_count == 1
    assert _window(report.topics[0], 7).resolved_or_absent_count == 1
    assert "已改善或已否認" in report.summary


def test_no_data_does_not_claim_the_user_has_no_symptoms(tmp_path) -> None:
    report = HealthTrendAnalyzer(
        HealthObservationStore(tmp_path / "memory.db")
    ).analyze("我最近睡眠狀況怎麼樣？", now=NOW)

    assert report.status == "no_data"
    assert report.topics == ()
    assert "沒有可供分析" in report.summary
    assert "不代表沒有相關狀況" in report.summary


def test_general_health_question_returns_multiple_recorded_topics(tmp_path) -> None:
    store = HealthObservationStore(tmp_path / "memory.db")
    _append(store, "使用者最近睡不好", days_ago=2, memory_id=1)
    _append(store, "使用者最近食慾不佳", days_ago=3, memory_id=2)

    report = HealthTrendAnalyzer(store).analyze(
        "最近我的健康狀態有什麼變化？",
        now=NOW,
    )

    assert report.requested_category is None
    assert {topic.category for topic in report.topics} == {"sleep", "appetite"}


def test_future_appointment_is_not_counted_as_a_health_state(tmp_path) -> None:
    store = HealthObservationStore(tmp_path / "memory.db")
    event_time = (NOW + timedelta(days=1)).isoformat()
    candidate = _candidate(
        "使用者明天要回診",
        memory_type="event",
        event_time=event_time,
    )
    store.append_candidate(candidate, "我明天要回診", 1, now=NOW)

    report = HealthTrendAnalyzer(store).analyze("我最近健康狀況怎麼樣？", now=NOW)

    assert report.status == "no_data"


def test_provider_returns_structured_json_for_agent_context(tmp_path) -> None:
    store = HealthObservationStore(tmp_path / "memory.db")
    _append(store, "使用者最近睡不好", days_ago=1)
    provider = HealthTrendProvider(store, now_provider=lambda: NOW)

    payload = json.loads(asyncio.run(provider.summarize("我最近睡眠怎麼樣？")))

    assert payload["status"] == "ok"
    assert payload["topics"][0]["windows"]["7"]["event_count"] == 1
    assert "不是醫療事件或診斷次數" in payload["measurement_note"]


def test_provider_gives_the_model_a_local_mention_date_not_a_utc_time(tmp_path) -> None:
    # 10:00 Taipei is 02:00 UTC; the model read the UTC clock time as when the symptom happened.
    taipei = timezone(timedelta(hours=8))
    said_at = datetime(2026, 10, 26, 10, 0, tzinfo=taipei)
    store = HealthObservationStore(tmp_path / "memory.db")
    store.append_candidate(_candidate("使用者這幾天晚上都睡不好"), "這幾天晚上都睡不好", 1, now=said_at)
    provider = HealthTrendProvider(store, now_provider=lambda: datetime(2026, 10, 29, 17, 0, tzinfo=taipei))

    text = asyncio.run(provider.summarize("請幫我回顧最近七天的睡眠"))
    payload = json.loads(text)

    topic = payload["topics"][0]
    assert topic["latest_mentioned_on"] == "2026-10-26"
    assert "latest_observed_at" not in topic and "02:00" not in text
    assert "不是症狀發生" in payload["date_note"]


def test_memory_extraction_appends_each_accepted_health_mention(tmp_path) -> None:
    memory_store = MemoryStore(tmp_path / "memory.db")
    memory_store.initialize(now=NOW)

    def extractor(text, *, existing_memories, **_):
        if not existing_memories:
            return [_candidate("使用者最近常常睡不好")]
        return [
            _candidate(
                "使用者最近仍經常睡不好",
                relation="update",
                target_memory_id=existing_memories[0]["id"],
            )
        ]

    summary = extract_pending_memories(
        ["我這週常常睡不好", "這兩天還是睡不好"],
        store=memory_store,
        extractor=extractor,
        now=NOW,
    )

    observations = HealthObservationStore(memory_store.db_path).list_recent(now=NOW)
    assert summary.health_observation_count == 2
    assert len(observations) == 2
    assert {item.memory_id for item in observations} == {summary.stored_row_ids[0]}
    assert memory_store.count() == 1
    assert memory_store.all_memories()[0]["frequency"] == 2


def test_non_health_memory_does_not_create_an_observation(tmp_path) -> None:
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    summary = extract_pending_memories(
        ["我喜歡晚上散步"],
        store=store,
        extractor=lambda *_args, **_kwargs: [
            _candidate("使用者喜歡晚上散步", sensitive="none")
        ],
        now=NOW,
    )

    assert summary.health_observation_count == 0
    assert HealthObservationStore(store.db_path).count() == 0


def test_extraction_failure_rolls_back_memory_and_health_observation(tmp_path) -> None:
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)

    def extractor(text, **_):
        if text == "second":
            raise MemoryExtractionError("failed")
        return [_candidate("使用者最近睡不好")]

    with pytest.raises(MemoryExtractionError):
        extract_pending_memories(
            ["first", "second"],
            store=store,
            extractor=extractor,
            now=NOW,
        )

    assert store.count() == 0
    assert HealthObservationStore(store.db_path).count() == 0


def test_agent_factory_wires_health_provider_to_the_memory_database(tmp_path) -> None:
    class UnusedLLM:
        async def generate(self, _messages):  # pragma: no cover - not invoked
            raise AssertionError("LLM should not be called")

    memory_store = MemoryStore(tmp_path / "memory.db")
    executor = build_agent_executor(llm=UnusedLLM(), memory_store=memory_store)

    assert isinstance(executor.health_state_provider, HealthTrendProvider)
    assert executor.health_state_provider.store.db_path == memory_store.db_path


def test_real_health_provider_reaches_agent_unified_context(tmp_path, monkeypatch) -> None:
    class CapturingLLM:
        def __init__(self) -> None:
            self.messages = []

        async def generate(self, messages):
            self.messages = messages
            return LLMReply(
                text="你最近一週有兩次提到睡不好，這是對話紀錄的整理。",
                model="fake-llm",
                processing_ms=1.0,
            )

    memory_store = MemoryStore(tmp_path / "memory.db")
    memory_store.initialize(now=NOW)
    health_store = HealthObservationStore(memory_store.db_path)
    _append(health_store, "使用者最近睡不好", days_ago=1)
    _append(health_store, "使用者最近又提到失眠", days_ago=3)
    llm = CapturingLLM()
    executor = build_agent_executor(
        llm=llm,
        memory_store=memory_store,
        personalization_store=PersonalizationStore(tmp_path / "personalization.db"),
    )
    # The fixture observations are relative to NOW, not to the day pytest runs.
    # Keep the real factory-wired provider, but pin its already-supported clock.
    monkeypatch.setattr(executor.health_state_provider, "now_provider", lambda: NOW)
    plan = {
        "status": "ready",
        "safety": {"triggered": False},
        "route": "health_state",
        "router_reason": "使用者詢問個人健康趨勢",
        "decision": {
            "use_memory": False,
            "use_health_state": True,
            "use_rag": False,
            "tool": None,
            "reason": "需要健康趨勢摘要",
        },
    }

    result = asyncio.run(executor.execute("我最近睡眠狀況怎麼樣？", plan))

    assert result.status == "completed"
    assert result.health_state_context is not None
    assert '"event_count": 2' in result.health_state_context
    report = json.loads(result.health_state_context)
    assert report["as_of"] == NOW.isoformat()
    seven_days = report["topics"][0]["windows"]["7"]
    assert seven_days["event_count"] == 2
    assert "Health State:" in llm.messages[0]["content"]
    assert "不是症狀真實發生次數" in llm.messages[0]["content"]
