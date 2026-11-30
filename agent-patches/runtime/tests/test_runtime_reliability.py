"""Offline cancellation/race regressions; isolated stores, no model or API."""

import asyncio
import threading

import pytest

from app.conversation.turn_cancellation import VoiceTurnCancellation, REASON_BARGE_IN
from app.llm.provider import ConversationHistory
from app.memory.extractor import MemoryExtractionError
from app.memory.runtime import ConversationMemoryRuntime
from app.memory.storage import MemoryStore
from tests.test_memory_runtime import _candidate


def test_cancelled_extraction_waiter_does_not_restore_committing_snapshot(tmp_path):
    started, release = threading.Event(), threading.Event()
    calls = []

    def extractor(text, **_):
        calls.append(text)
        started.set()
        assert release.wait(2)
        return [_candidate("使用者習慣上午聽廣播")]

    async def scenario():
        store = MemoryStore(tmp_path / "memory.db")
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base", idle_seconds=120, extractor=extractor,
        )
        runtime.initialize()
        await runtime.add_turn("上午喜歡聽廣播", "聽起來很愜意")
        waiter = asyncio.create_task(runtime.extract_now())
        try:
            assert await asyncio.to_thread(started.wait, 1)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(waiter, 0.5)
            assert runtime.pending_count == 0
        finally:
            release.set()
            await runtime.shutdown()
        assert len(calls) == 1
        assert store.count() == 1
        assert "上午聽廣播" in runtime.history.system_prompt

    asyncio.run(scenario())


def test_cancelled_waiter_failure_restores_turn_for_shutdown_retry(tmp_path):
    started, release = threading.Event(), threading.Event()
    calls = []

    def extractor(text, **_):
        calls.append(text)
        if len(calls) == 1:
            started.set()
            assert release.wait(2)
            raise MemoryExtractionError("controlled worker failure")
        return [_candidate("使用者喜歡編織")]

    async def scenario():
        store = MemoryStore(tmp_path / "memory.db")
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base", idle_seconds=120, extractor=extractor,
        )
        runtime.initialize()
        await runtime.add_turn("喜歡編織", "很有趣呢")
        waiter = asyncio.create_task(runtime.extract_now())
        try:
            assert await asyncio.to_thread(started.wait, 1)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
        finally:
            release.set()
            await runtime.shutdown()
        assert len(calls) == 2
        assert calls[0] == calls[1]
        assert store.count() == 1
        assert runtime.pending_count == 0

    asyncio.run(scenario())


def test_broken_status_callback_cannot_lose_pending_memory(tmp_path):
    def broken_status(_message):
        raise BrokenPipeError("closed terminal")

    async def scenario():
        store = MemoryStore(tmp_path / "memory.db")
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base", idle_seconds=120,
            extractor=lambda *_args, **_kwargs: [_candidate("使用者喜歡園藝")],
            on_status=broken_status,
        )
        runtime.initialize()
        await runtime.add_turn("我喜歡園藝", "你種了什麼呢")
        try:
            result = await runtime.extract_now()
            assert result.stored_count == 1
            assert store.count() == 1
            assert runtime.pending_count == 0
        finally:
            await runtime.shutdown()

    asyncio.run(scenario())


def test_broken_voice_log_cannot_interrupt_playback_teardown():
    stopped = []

    def broken_log(_message):
        raise BrokenPipeError("closed terminal")

    async def scenario():
        turn = VoiceTurnCancellation(1, on_event=broken_log)
        turn.register_closer("playback", lambda: stopped.append(True))
        assert await turn.cancel(REASON_BARGE_IN) is True
        assert stopped == [True]
        assert await asyncio.wait_for(turn.cancel(REASON_BARGE_IN), 0.5) is False

    asyncio.run(scenario())
