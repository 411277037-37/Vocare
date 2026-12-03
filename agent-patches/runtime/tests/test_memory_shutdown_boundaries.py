"""Fresh shutdown/commit boundary checks using isolated stores and fake models."""

import asyncio
import threading

import pytest

from app.agent import cli
from app.agent.test_unified_planner import response_json
from app.llm.provider import ConversationHistory
from app.memory.runtime import ConversationMemoryRuntime
from app.memory.storage import MemoryStore
from tests.test_memory_runtime import _candidate
from tests.test_text_agent_cli import _patch_run, _session


def _runtime(tmp_path, *, extractor=None, status=None, idle=600):
    value = ConversationMemoryRuntime(
        store=MemoryStore(tmp_path / "memory.db"), history=ConversationHistory("base"),
        base_system_prompt="base", idle_seconds=idle,
        extractor=extractor or (lambda *args, **kwargs: [_candidate("使用者喜歡種花")]),
        on_status=status,
    )
    value.initialize()
    return value


@pytest.mark.parametrize("reason", ["manual", "shutdown"])
def test_context_refresh_failure_after_commit_is_not_an_extraction_failure(tmp_path, monkeypatch, reason):
    messages = []
    runtime = _runtime(tmp_path, status=messages.append)
    initial_prompt = runtime.history.system_prompt

    def broken_refresh():
        raise RuntimeError("injected context refresh failure")

    monkeypatch.setattr(runtime, "refresh_context", broken_refresh)

    async def scenario():
        await runtime.add_turn("我喜歡種花", "可以聊聊你的花。")
        error = None
        summary = None
        try:
            summary = await (runtime.shutdown() if reason == "shutdown" else runtime.extract_now())
        except Exception as exc:
            error = exc
        finally:
            await runtime.shutdown()
        assert error is None, f"SQLite committed, but extraction reported failure: {error}"
        assert summary is not None and summary.stored_count == 1
        assert runtime.pending_count == 0 and len(runtime.store.all_memories()) == 1
        assert runtime.history.system_prompt == initial_prompt  # No partial replacement.
        assert any("context refresh" in message.lower() for message in messages)

    asyncio.run(scenario())


@pytest.mark.parametrize("route,tool", [("chat", None), ("action", "set_reminder"), ("health_state", None)])
def test_closed_text_runtime_rejects_turn_before_planning_or_tools(tmp_path, route, tool):
    session, llm, client, reminders, traces = _session(tmp_path, response_json(route=route, tool=tool))
    displayed = []

    async def scenario():
        await session.memory.shutdown()
        with pytest.raises(RuntimeError, match="closed"):
            await session.respond("明天早上八點提醒我澆花" if tool else "想聊木工", deliver=displayed.append)

    asyncio.run(scenario())
    assert not client.completions.calls and not llm.calls
    assert reminders.list() == [] and displayed == [] and not session.history.turns
    assert traces.list_by_conversation(session.conversation_id) == []


def test_add_turn_waiting_on_pending_lock_cannot_append_after_shutdown_starts(tmp_path):
    runtime = _runtime(tmp_path)

    async def scenario():
        await runtime._pending_lock.acquire()
        adding = asyncio.create_task(runtime.add_turn("我喜歡種花", "聊聊花。"))
        await asyncio.sleep(0)
        ending = asyncio.create_task(runtime.shutdown())
        await asyncio.sleep(0)
        runtime._pending_lock.release()
        results = await asyncio.gather(adding, ending, return_exceptions=True)
        assert isinstance(results[0], RuntimeError), "A waiting producer entered a closed runtime"
        assert runtime.pending_count == 0 and not runtime.store.all_memories()

    asyncio.run(scenario())


@pytest.mark.parametrize("inflight", [False, True])
def test_cancelled_shutdown_finishes_owned_worker_before_returning(tmp_path, inflight):
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def slow_extract(text, **kwargs):
        calls.append(text)
        entered.set()
        if not release.wait(3):
            raise TimeoutError("test worker was not released")
        return [_candidate("使用者喜歡種花")]

    runtime = _runtime(tmp_path, extractor=slow_extract)

    async def scenario():
        await runtime.add_turn("我喜歡種花", "聊聊花。")
        manual = asyncio.create_task(runtime.extract_now()) if inflight else None
        if manual:
            assert await asyncio.to_thread(entered.wait, 1)
        ending = asyncio.create_task(runtime.shutdown())
        assert await asyncio.to_thread(entered.wait, 1)
        await asyncio.sleep(0.01)  # Ensure shutdown has reached its join/flush wait.
        ending.cancel()
        await asyncio.sleep(0.01)
        returned_early = ending.done()
        restored_uncommitted_snapshot = runtime.pending_count
        release.set()
        outcome = await asyncio.gather(ending, *([manual] if manual else []), return_exceptions=True)
        await runtime.shutdown()
        assert not returned_early, "Shutdown returned while the SQLite worker was still alive"
        assert restored_uncommitted_snapshot == 0, "Cancellation restored a still-committing snapshot"
        assert isinstance(outcome[0], asyncio.CancelledError)
        if manual:
            assert not isinstance(outcome[1], BaseException), "Owned extraction was cancelled by shutdown's waiter"
        assert len(calls) == 1 and runtime.pending_count == 0
        assert len(runtime.store.all_memories()) == 1

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_concurrent_shutdown_callers_wait_for_the_same_flush(tmp_path):
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def slow_extract(text, **kwargs):
        calls.append(text)
        entered.set()
        if not release.wait(3):
            raise TimeoutError("test worker was not released")
        return [_candidate("使用者喜歡種花")]

    runtime = _runtime(tmp_path, extractor=slow_extract)

    async def scenario():
        await runtime.add_turn("我喜歡種花", "聊聊花。")
        first = asyncio.create_task(runtime.shutdown())
        assert await asyncio.to_thread(entered.wait, 1)
        second = asyncio.create_task(runtime.shutdown())
        await asyncio.sleep(0.01)
        second_returned_early = second.done()
        release.set()
        results = await asyncio.gather(first, second)
        assert not second_returned_early, "Second shutdown pretended cleanup had finished"
        assert all(result is not None and result.stored_count == 1 for result in results)
        assert len(calls) == 1 and len(runtime.store.all_memories()) == 1
        assert await runtime.shutdown() is None  # Existing repeated-close contract.

    try:
        asyncio.run(scenario())
    finally:
        release.set()


@pytest.mark.parametrize("idle", [float("nan"), float("inf"), -float("inf")])
def test_runtime_rejects_nonfinite_idle_configuration_before_database_access(tmp_path, idle):
    with pytest.raises(ValueError, match="idle_seconds"):
        _runtime(tmp_path, idle=idle)
    assert not (tmp_path / "memory.db").exists()


@pytest.mark.parametrize("idle", ["nan", "inf", "-inf"])
def test_voice_cli_rejects_nonfinite_idle_before_building_stack(idle):
    from app.conversation.agent_voice_cli import _validate_args, build_parser

    parser = build_parser()
    args = parser.parse_args([f"--memory-idle-seconds={idle}"])
    with pytest.raises(SystemExit) as error:
        _validate_args(parser, args)
    assert error.value.code == 2


def test_runtime_exposes_closed_state_and_preserves_repeated_shutdown_contract(tmp_path):
    runtime = _runtime(tmp_path)
    assert runtime.is_closed is False

    async def scenario():
        assert await runtime.shutdown() is None
        assert runtime.is_closed is True
        assert await runtime.shutdown() is None
        with pytest.raises(RuntimeError, match="closed"):
            await runtime.add_turn("想聊天", "好。")

    asyncio.run(scenario())


def test_repeated_cancellation_still_drains_one_shutdown_job(tmp_path):
    entered, release = threading.Event(), threading.Event()
    calls = []

    def slow_extract(text, **kwargs):
        calls.append(text)
        entered.set()
        assert release.wait(3)
        return [_candidate("使用者喜歡種花")]

    runtime = _runtime(tmp_path, extractor=slow_extract)

    async def scenario():
        await runtime.add_turn("我喜歡種花", "聊聊花。")
        ending = asyncio.create_task(runtime.shutdown())
        assert await asyncio.to_thread(entered.wait, 1)
        try:
            for message in ("first cancellation", "second cancellation"):
                ending.cancel(message)
                await asyncio.sleep(0.01)
                assert not ending.done() and runtime.pending_count == 0
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError, match="first cancellation"):
            await ending
        assert runtime._shutdown_task.done() and not runtime._background_tasks
        assert len(calls) == 1 and len(runtime.store.all_memories()) == 1
        assert runtime._idle_task is None

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_cancelling_one_shutdown_waiter_does_not_cancel_another(tmp_path):
    entered, release = threading.Event(), threading.Event()

    def slow_extract(text, **kwargs):
        entered.set()
        assert release.wait(3)
        return [_candidate("使用者喜歡種花")]

    runtime = _runtime(tmp_path, extractor=slow_extract)

    async def scenario():
        await runtime.add_turn("我喜歡種花", "聊聊花。")
        first = asyncio.create_task(runtime.shutdown())
        assert await asyncio.to_thread(entered.wait, 1)
        second = asyncio.create_task(runtime.shutdown())
        first.cancel()
        await asyncio.sleep(0.01)
        pending_before_release = not first.done() and not second.done()
        release.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        assert pending_before_release
        assert isinstance(results[0], asyncio.CancelledError)
        assert results[1].stored_count == 1 and runtime.pending_count == 0

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_cancelled_failed_shutdown_retains_unsaved_evidence_without_hiding_cancel(tmp_path):
    entered, release = threading.Event(), threading.Event()
    messages = []

    def broken_extract(text, **kwargs):
        entered.set()
        assert release.wait(3)
        raise RuntimeError("injected permanent extraction failure")

    runtime = _runtime(tmp_path, extractor=broken_extract, status=messages.append)

    async def scenario():
        await runtime.add_turn("我喜歡種花", "聊聊花。")
        ending = asyncio.create_task(runtime.shutdown())
        assert await asyncio.to_thread(entered.wait, 1)
        ending.cancel()
        await asyncio.sleep(0.01)
        pending_before_release = not ending.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await ending
        assert pending_before_release and runtime.pending_count == 1
        assert runtime.store.all_memories() == []
        assert any("failed during shutdown" in message for message in messages)
        assert not runtime._background_tasks

    try:
        asyncio.run(scenario())
    finally:
        release.set()


@pytest.mark.parametrize("tool", [None, "set_reminder"])
def test_queued_text_turn_rechecks_closed_state_after_acquiring_turn_lock(tmp_path, tool):
    session, llm, client, reminders, traces = _session(tmp_path, response_json(route="action" if tool else "chat", tool=tool))

    async def scenario():
        await session._turn_lock.acquire()
        waiting = asyncio.create_task(session.respond("明天早上八點提醒我澆花" if tool else "聊木工", deliver=lambda result: pytest.fail("closed")))
        await asyncio.sleep(0)
        await session.memory.shutdown()
        session._turn_lock.release()
        with pytest.raises(RuntimeError, match="closed"):
            await waiting

    asyncio.run(scenario())
    assert not client.completions.calls and not llm.calls and reminders.list() == []
    assert traces.list_by_conversation(session.conversation_id) == []


def test_text_cli_does_not_close_client_while_cancelled_shutdown_worker_is_alive(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def slow_extract(text, **kwargs):
        entered.set()
        assert release.wait(3)
        return [_candidate("使用者喜歡種花")]

    session, client_closed = _patch_run(tmp_path, monkeypatch, extractor=slow_extract)

    async def scenario():
        task = asyncio.create_task(cli.run(cli.build_parser().parse_args(["--text", "我喜歡種花"])))
        assert await asyncio.to_thread(entered.wait, 1)
        task.cancel()
        await asyncio.sleep(0.01)
        closed_early = bool(client_closed)
        returned_early = task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not closed_early and not returned_early
        assert client_closed == [True] and session.memory.pending_count == 0
        [row] = session.memory.store.all_memories()
        assert "我喜歡種花" in row["source_text"]

    try:
        asyncio.run(scenario())
    finally:
        release.set()


def test_text_cli_reports_successful_commit_despite_context_refresh_failure(tmp_path, monkeypatch):
    session, closed = _patch_run(tmp_path, monkeypatch, extractor=lambda *args, **kwargs: [_candidate("使用者喜歡種花")])
    messages = []
    session.memory.on_status = messages.append

    def broken_refresh():
        raise RuntimeError("injected context refresh failure")

    monkeypatch.setattr(session.memory, "refresh_context", broken_refresh)
    code = asyncio.run(cli.run(cli.build_parser().parse_args(["--text", "我喜歡種花"])))
    assert code == 0 and closed == [True] and session.memory.pending_count == 0
    assert len(session.memory.store.all_memories()) == 1
    assert any("context refresh failed" in message for message in messages)
    assert not any("extraction failed" in message.lower() for message in messages)


@pytest.mark.parametrize("tool", [None, "set_reminder"])
def test_runtime_closed_during_planning_stops_execution_and_delivery(tmp_path, tool):
    session, llm, client, reminders, traces = _session(tmp_path, response_json(route="action" if tool else "chat", tool=tool))
    entered, release = threading.Event(), threading.Event()
    planner = session.planner
    displayed = []

    def slow_plan(text):
        entered.set()
        assert release.wait(3)
        return planner(text)

    session.planner = slow_plan

    async def scenario():
        task = asyncio.create_task(session.respond("明天早上八點提醒我澆花" if tool else "聊木工", deliver=displayed.append))
        assert await asyncio.to_thread(entered.wait, 1)
        await session.memory.shutdown()
        release.set()
        with pytest.raises(RuntimeError, match="closed"):
            await task
        assert not displayed and reminders.list() == [] and not llm.calls
        assert not session.history.turns
        [trace] = traces.list_by_conversation(session.conversation_id)
        assert not trace.executor_started and not trace.assistant_turn_delivered

    try:
        asyncio.run(scenario())
    finally:
        release.set()


@pytest.mark.parametrize("planner_fails", [False, True])
def test_text_cli_drains_cancelled_planner_thread_before_closing_client(tmp_path, monkeypatch, planner_fails):
    session, closed = _patch_run(tmp_path, monkeypatch)
    entered, release = threading.Event(), threading.Event()
    planner = session.planner

    def slow_plan(text):
        entered.set()
        assert release.wait(3)
        if planner_fails:
            raise RuntimeError("injected planner failure after cancellation")
        return planner(text)

    session.planner = slow_plan

    async def scenario():
        task = asyncio.create_task(cli.run(cli.build_parser().parse_args(["--text", "聊木工"])))
        assert await asyncio.to_thread(entered.wait, 1)
        task.cancel()
        await asyncio.sleep(0.01)
        returned_early, closed_early = task.done(), bool(closed)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not returned_early and not closed_early, "Planner's HTTP client was closed while its thread still ran"
        assert closed == [True] and not session.executor.llm.calls
        assert session.memory.pending_count == 0 and not session.history.turns
        [trace] = session.trace_recorder.store.list_by_conversation(session.conversation_id)
        assert not trace.executor_started and trace.assistant_turn_cancelled

    try:
        asyncio.run(scenario())
    finally:
        release.set()
