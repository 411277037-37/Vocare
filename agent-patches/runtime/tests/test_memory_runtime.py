import asyncio
import threading
from datetime import datetime, timedelta, timezone

from app.llm.provider import ConversationHistory
from app.memory.context import (
    build_memory_context,
    estimate_context_tokens,
)
from app.memory.runtime import ConversationMemoryRuntime
from app.memory.storage import MemoryStore


NOW = datetime(2026, 9, 6, 10, tzinfo=timezone.utc)


def _candidate(
    content: str,
    *,
    score: int = 6,
    sensitive: str = "none",
):
    dimensions = {
        4: (2, 1, 1),
        5: (2, 2, 1),
        6: (2, 2, 2),
    }[score]
    return {
        "type": "fact",
        "content": content,
        "personalization": {"score": dimensions[0], "reason": "r"},
        "future_relevance": {"score": dimensions[1], "reason": "r"},
        "persistence": {"score": dimensions[2], "reason": "r"},
        "confidence": "high",
        "sensitive": sensitive,
        "event_time": None,
        "relation": "new",
        "target_memory_id": None,
    }


def test_active_retrieval_has_no_row_limit_sorts_by_score_and_excludes_financial(
    tmp_path,
):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    for index in range(7):
        score = 6 if index % 2 else 4
        store.save_memory(
            _candidate(f"記憶 {index}", score=score),
            score,
            f"來源 {index}",
            now=NOW + timedelta(seconds=index),
        )
    store.save_memory(
        _candidate("財務記憶", sensitive="financial"),
        6,
        "財務來源",
        now=NOW + timedelta(seconds=8),
    )

    rows = store.retrieve_active(now=NOW + timedelta(seconds=8))

    assert len(rows) == 7
    assert all(row["sensitive"] != "financial" for row in rows)
    assert [row["total_score"] for row in rows] == sorted(
        (row["total_score"] for row in rows), reverse=True
    )


def test_memory_context_stops_at_whole_memory_token_boundary():
    memories = [
        {"content": "第一筆高分記憶", "confidence": "high"},
        {"content": "第二筆記憶", "confidence": "high"},
    ]
    first_only = build_memory_context(memories[:1])
    budget = estimate_context_tokens(first_only)

    context = build_memory_context(memories, token_budget=budget)

    assert "第一筆高分記憶" in context
    assert "第二筆記憶" not in context
    assert estimate_context_tokens(context) <= budget


def test_idle_extraction_runs_off_loop_and_refreshes_context(tmp_path):
    calls = []
    main_thread = threading.current_thread()

    def extractor(text, **_kwargs):
        calls.append((text, threading.current_thread()))
        return [_candidate("使用者偶爾會忘記吃藥", score=5)]

    async def scenario():
        history = ConversationHistory(system_prompt="base")
        runtime = ConversationMemoryRuntime(
            store=MemoryStore(tmp_path / "memory.db"),
            history=history,
            base_system_prompt="base",
            idle_seconds=0.01,
            extractor=extractor,
        )
        runtime.initialize()
        await runtime.add_turn(
            "我最近好像偶爾會忘記吃藥",
            "最近還有這個情況嗎？",
        )
        await asyncio.sleep(0.08)
        await runtime.shutdown()
        return history

    history = asyncio.run(scenario())

    assert len(calls) == 1
    assert calls[0][1] is not main_thread
    from app.memory.transcript import parse_conversation
    [turn] = parse_conversation(calls[0][0])
    assert turn["user_text"] == "我最近好像偶爾會忘記吃藥"
    assert turn["assistant_context"] == "最近還有這個情況嗎？"
    assert "使用者偶爾會忘記吃藥" in history.system_prompt


def test_snapshot_is_cleared_before_slow_extraction_and_shutdown_flushes_new_turn(
    tmp_path,
):
    calls = []
    started = threading.Event()
    release = threading.Event()

    def extractor(text, **_kwargs):
        calls.append(text)
        if len(calls) == 1:
            started.set()
            assert release.wait(timeout=1)
        return []

    async def scenario():
        runtime = ConversationMemoryRuntime(
            store=MemoryStore(tmp_path / "memory.db"),
            history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base",
            idle_seconds=0.01,
            extractor=extractor,
        )
        runtime.initialize()
        await runtime.add_turn("第一句", "第一個回答")
        assert await asyncio.to_thread(started.wait, 0.5)
        await runtime.add_turn("第二句", "第二個回答")
        assert runtime.pending_count == 1
        release.set()
        await runtime.shutdown()

    asyncio.run(scenario())

    assert len(calls) == 2
    assert "第一句" in calls[0] and "第二句" not in calls[0]
    assert "第二句" in calls[1] and "第一句" not in calls[1]


def test_shutdown_flushes_pending_turn_without_waiting_for_idle_timeout(tmp_path):
    calls = []

    def extractor(text, **_kwargs):
        calls.append(text)
        return []

    async def scenario():
        runtime = ConversationMemoryRuntime(
            store=MemoryStore(tmp_path / "memory.db"),
            history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base",
            idle_seconds=120,
            extractor=extractor,
        )
        runtime.initialize()
        await runtime.add_turn("關機前的話", "關機前的回答")
        await runtime.shutdown()

    asyncio.run(scenario())

    assert len(calls) == 1
    assert "關機前的話" in calls[0]
