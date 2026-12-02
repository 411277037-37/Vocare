"""Isolated text-Agent integration checks; no cloud, microphone or notifications."""

import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.agent import cli
from app.agent.executor import AgentExecutor
from app.agent.safety import SafetyCheckError
from app.agent.text_session import AgentTextSession
from app.agent.unified_planner import make_unified_agent_planner
from app.agent.test_unified_planner import FakeClient, response_json
from app.decision_trace import DecisionTraceRecorder, DecisionTraceStore
from app.health.storage import HealthObservationStore
from app.llm.provider import ConversationHistory, LLMChunk, LLMRequestError
from app.llm.groq_provider import GroqLLMProvider
from app.memory.runtime import ConversationMemoryRuntime
from app.memory.semantic import MemorySemanticRetriever
from app.memory.storage import MemoryStore
from app.personalization.schemas import PersonalizationContext, PersonalizationSelection
from app.rag.schemas import RAGChunk, SearchResult
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools
from tests.test_life_story import NOW, RecordingLLM, TopicEmbedder, _candidate


class FakeTextStream:
    def __init__(self, finish_reason):
        self.finish_reason = finish_reason
        self.closed = False

    async def stream_generate(self, messages):
        try:
            yield LLMChunk("完整的測試回答。", "test", 0, False, 1.0)
            if self.finish_reason is not None:
                yield LLMChunk("", "test", 1, True, 2.0, finish_reason=self.finish_reason)
        finally:
            self.closed = True


@pytest.mark.parametrize("finish_reason", ["length", "content_filter", "tool_calls", None])
def test_incomplete_text_reply_is_not_displayed_or_memorized(tmp_path, finish_reason):
    provider_type = getattr(cli, "CompleteTextReplyProvider", None)
    assert provider_type is not None, "text reply completion guard is missing"
    stream = FakeTextStream(finish_reason)
    session, _, _, _, traces = _session(tmp_path, response_json(), llm=provider_type(stream))

    async def scenario():
        with pytest.raises(LLMRequestError):
            await session.respond("聊聊木工", deliver=lambda result: pytest.fail("incomplete reply"))
        assert not session.history.turns and session.memory.pending_count == 0
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert stream.closed
    [trace] = traces.list_by_conversation(session.conversation_id)
    assert not trace.assistant_turn_delivered


def test_complete_text_reply_uses_stream_metrics_and_closes_provider():
    provider_type = getattr(cli, "CompleteTextReplyProvider", None)
    assert provider_type is not None, "text reply completion guard is missing"
    stream = FakeTextStream("stop")
    reply = asyncio.run(provider_type(stream).generate([{"role": "user", "content": "聊聊木工"}]))
    assert stream.closed and reply.text == "完整的測試回答。" and reply.processing_ms == 2.0


class BreakingTextStream(FakeTextStream):
    """Fails the first `breaks` streams the way GroqLLMProvider maps an error raised inside the stream."""

    def __init__(self, breaks, cause):
        super().__init__("stop")
        self.breaks, self.cause, self.calls = breaks, cause, 0

    async def stream_generate(self, messages):
        self.calls += 1
        if self.calls <= self.breaks:
            yield LLMChunk("半句", "test", 0, False, 1.0)
            raise LLMRequestError("Groq request failed: ") from self.cause
        async for chunk in super().stream_generate(messages):
            yield chunk


def test_text_reply_retries_once_when_the_connection_breaks_mid_stream():
    import httpx

    stream = BreakingTextStream(1, httpx.ReadError(""))
    reply = asyncio.run(cli.CompleteTextReplyProvider(stream).generate([{"role": "user", "content": "聊聊木工"}]))
    assert stream.calls == 2 and reply.text == "完整的測試回答。"  # the broken half sentence is not kept


@pytest.mark.parametrize("cause", ["twice", "sdk_gave_up", "not_a_connection"])
def test_text_reply_does_not_retry_other_failures_or_more_than_once(cause):
    import groq
    import httpx

    request = httpx.Request("POST", "https://api.groq.com")
    breaks, error = {"twice": (2, httpx.ReadError("")),
                     # Raised when the request is first sent, after the SDK's own retries.
                     "sdk_gave_up": (1, groq.APIConnectionError(request=request)),
                     "not_a_connection": (1, ValueError("bad chunk"))}[cause]
    stream = BreakingTextStream(breaks, error)
    with pytest.raises(LLMRequestError):
        asyncio.run(cli.CompleteTextReplyProvider(stream).generate([{"role": "user", "content": "聊聊木工"}]))
    assert stream.calls == (2 if cause == "twice" else 1)


def test_default_text_reply_budget_does_not_change_voice_budget():
    from app.llm.groq_provider import DEFAULT_MAX_TOKENS

    assert cli.build_parser().parse_args([]).max_tokens == 384
    assert DEFAULT_MAX_TOKENS == 160


@pytest.mark.parametrize("strict", [True, False])
def test_real_groq_adapter_preserves_missing_finish_reason_only_in_strict_text_mode(strict):
    class FakeSDKStream:
        closed = False

        async def __aiter__(self):
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="一段回答"), finish_reason=None)])

        async def close(self):
            self.closed = True

    stream = FakeSDKStream()

    async def create(**kwargs):
        assert kwargs["stream"] is True
        return stream

    provider = GroqLLMProvider(
        async_client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
        require_explicit_finish_reason=strict,
    )

    async def scenario():
        adapter = cli.CompleteTextReplyProvider(provider)
        if strict:
            with pytest.raises(LLMRequestError):
                await adapter.generate([{"role": "user", "content": "聊木工"}])
        else:
            assert (await adapter.generate([{"role": "user", "content": "聊木工"}])).text == "一段回答"

    asyncio.run(scenario())
    assert stream.closed


def _session(tmp_path, *outputs, llm=None, extractor=None, personalization=None, rag=None):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    history = ConversationHistory(system_prompt="base")
    memory = ConversationMemoryRuntime(
        store=store, history=history, base_system_prompt="base", idle_seconds=600,
        extractor=extractor or (lambda *args, **kwargs: []),
    )
    reminders = ReminderStore(tmp_path / "reminders.db")
    reminders.initialize()
    tools = ReminderTools(reminders, now_provider=lambda: NOW)
    client = FakeClient(*outputs)
    trace_store = DecisionTraceStore(tmp_path / "traces.db")
    llm = llm or RecordingLLM()
    executor = AgentExecutor(
        llm=llm, memory_store=store, conversation_history=history,
        personalization_provider=personalization, rag_retriever=rag,
        tools=tools.handlers(), life_story_retriever=MemorySemanticRetriever(TopicEmbedder()),
    )
    session = AgentTextSession(
        executor=executor, history=history, memory=memory,
        planner=make_unified_agent_planner(client=client, reminder_update_route_guard=tools.should_guard_update_route,
                                           conversation_history=history),
        trace_recorder=DecisionTraceRecorder(trace_store),
    )
    return session, llm, client, reminders, trace_store


@pytest.mark.parametrize("raw", [None, response_json(urgent=True, severity="urgent", route=None)])
def test_safety_block_stops_reply_tools_and_memory(tmp_path, raw):
    session, llm, client, reminders, traces = _session(tmp_path, *([raw] if raw else []))

    async def scenario():
        result = await session.respond("我現在胸痛" if raw is None else "我有需要安全處理的狀況", deliver=lambda result: None)
        assert result.status == "blocked_by_safety"
        assert not session.history.turns and session.memory.pending_count == 0
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert llm.calls == [] and reminders.list() == []
    assert len(client.completions.calls) == (0 if raw is None else 1)
    [trace] = traces.list_by_conversation(session.conversation_id)
    assert trace.turn_status == "blocked_by_safety" and trace.assistant_turn_delivered


def test_symptoms_after_a_stopped_medication_turn_are_still_an_emergency(tmp_path):
    # 2026-12-02 live check: the first turn is stopped and kept out of history, yet the second must be read with it.
    session, llm, client, reminders, traces = _session(tmp_path)

    async def scenario():
        first = await session.respond("降血糖藥吃了兩倍", deliver=lambda result: None)
        second = await session.respond("現在手一直抖", deliver=lambda result: None)
        assert first.status == second.status == "blocked_by_safety"
        assert "119" in second.text and "藥袋" in second.text
        assert not session.history.turns and session.memory.pending_count == 0
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert llm.calls == [] and client.completions.calls == []


@pytest.mark.parametrize("raw", ["[]", "not JSON", response_json(route="unsupported"),
                                 response_json(route="chat", tool="set_reminder")])
def test_bad_planner_never_falls_back_to_plain_llm(tmp_path, raw):
    session, llm, client, reminders, traces = _session(tmp_path, raw)

    async def scenario():
        with pytest.raises(SafetyCheckError):
            await session.respond("今天想聊木工", deliver=lambda result: pytest.fail("must not display"))
        assert session.memory.pending_count == 0 and not session.history.turns
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert llm.calls == [] and reminders.list() == []
    [trace] = traces.list_by_conversation(session.conversation_id)
    assert trace.turn_status == "validation_failed"


def test_chat_recall_reaches_final_llm_and_commits_paired_history(tmp_path):
    session, llm, _, _, traces = _session(tmp_path, response_json(memory=True), response_json(memory=True))
    store = session.memory.store
    store.save_memory(_candidate(content="使用者在金門當兵時喜歡看星星"), 6, "synthetic", now=NOW)
    session.executor.life_story_retriever.backfill_store(store, now=NOW)

    async def scenario():
        for text in ("想聊以前金門當兵", "金門那次後來呢"):
            await session.respond(text, deliver=lambda result: None)
        assert len(session.history.turns) == 4 and session.memory.pending_count == 2
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert "喜歡看星星" in llm.calls[0][0]["content"]
    assert llm.calls[1][-3]["content"] == "想聊以前金門當兵"
    saved = traces.list_by_conversation(session.conversation_id)
    assert len(saved) == 2 and all(item.assistant_turn_delivered for item in saved)
    trace_json = json.dumps([item.to_dict() for item in saved], ensure_ascii=False)
    assert "喜歡看星星" not in trace_json and "想聊以前" not in trace_json


def test_reminder_set_contextual_update_and_list_use_real_tools(tmp_path):
    session, llm, _, reminders, traces = _session(
        tmp_path, response_json(route="action", tool="set_reminder"),
        response_json(route="chat"), response_json(route="action", tool="list_reminders"),
    )

    async def scenario():
        created = await session.respond("明天早上八點提醒我澆花", deliver=lambda result: None)
        updated = await session.respond("等等，改成九點", deliver=lambda result: None)
        listed = await session.respond("查一下目前的提醒", deliver=lambda result: None)
        assert created.tool_result.success and updated.tool_result.success and listed.tool_result.success
        assert updated.route == "action" and updated.decision["tool"] == "update_reminder"
        await session.memory.shutdown()

    asyncio.run(scenario())
    [reminder] = reminders.list()
    assert datetime.fromisoformat(reminder.remind_at).astimezone(timezone.utc).hour == 1
    # Create, update and list all answer with the tool's own words; stored times
    # are never restated by the final LLM.
    assert not llm.calls
    saved = traces.list_by_conversation(session.conversation_id)
    assert len(saved) == 3 and all(item.tool_success for item in saved)
    assert any(item.route_guard_applied for item in saved)


def test_a_cancel_request_without_reminders_changes_nothing(tmp_path):
    session, llm, _, reminders, _ = _session(tmp_path, response_json(route="action"))

    async def scenario():
        result = await session.respond("取消明天澆花的提醒", deliver=lambda result: None)
        assert result.status == "tool_failed" and result.tool_result.tool == "cancel_reminder"
        assert result.text.startswith("目前沒有可以取消的提醒")
        assert session.memory.pending_count == 0
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert llm.calls == [] and reminders.list() == []


def test_health_state_uses_persisted_observations(tmp_path):
    from app.health.provider import HealthTrendProvider

    session, llm, _, _, _ = _session(tmp_path, response_json(route="health_state", memory=True, health=True))
    health = HealthObservationStore(session.memory.store.db_path)
    health.append_candidate(_candidate(memory_type="fact", sensitive="health", content="使用者最近睡不好"),
                            "我最近睡不好", 1, now=NOW)
    session.executor.health_state_provider = HealthTrendProvider(health, now_provider=lambda: NOW)

    async def scenario():
        result = await session.respond("我最近睡眠的紀錄如何", deliver=lambda result: None)
        assert result.health_state_context and "睡" in result.health_state_context
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert "睡眠" in llm.calls[0][0]["content"]
    assert '"event_count": 1' in llm.calls[0][0]["content"]


def test_rag_insufficient_evidence_never_generates_an_ungrounded_answer(tmp_path):
    class EmptyRAG:
        def search(self, *args, **kwargs):
            return [], 1.0

    session, llm, _, _, _ = _session(tmp_path, response_json(route="health_education", rag=True), rag=EmptyRAG())

    async def scenario():
        result = await session.respond("如何查一般衛教資料", deliver=lambda result: None)
        assert result.status == "no_evidence" and session.memory.pending_count == 0
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert llm.calls == []


def test_rag_evidence_and_source_reach_text_display(tmp_path, capsys):
    source = SearchResult(RAGChunk(
        "test_chunk", "test_source", "合成衛教測試", "test", "測試章節", "合成資料用於測試，不作醫療建議。",
        "https://example.invalid/test", "test", None, 0,
    ), 0.9)

    class FakeRAG:
        def search(self, question, **kwargs):
            assert kwargs["min_cosine_similarity"] == 0.85
            return [source, source], 2.0

    session, llm, _, _, _ = _session(tmp_path, response_json(route="health_education", rag=True), rag=FakeRAG())

    async def scenario():
        result = await session.respond("查一般衛教資料", deliver=cli.print_result)
        assert result.status == "completed" and result.sources == (source, source)
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert "合成資料用於測試" in llm.calls[0][0]["content"]
    output = capsys.readouterr().out
    assert output.count("Source:") == 1 and "https://example.invalid/test" in output


class RecordingPersonalization:
    def __init__(self):
        self.events = []

    async def observe_feedback(self, text, *, decision_id=None):
        return None

    async def select(self, text):
        return PersonalizationSelection(1, "test", "conversation", 1.0,
                                       PersonalizationContext(0.25, 0.5, 0, 0.5, 0.5, 0.5), NOW.isoformat())

    async def mark_delivered(self, selection):
        self.events.append("delivered")

    async def abandon(self, selection):
        self.events.append("abandoned")


@pytest.mark.parametrize("display_succeeds", [False, True])
def test_personalization_is_credited_only_after_display(tmp_path, display_succeeds):
    personalization = RecordingPersonalization()
    session, _, _, _, traces = _session(tmp_path, response_json(), personalization=personalization)

    def deliver(result):
        assert personalization.events == []
        if not display_succeeds:
            raise BrokenPipeError("test display failure")

    async def scenario():
        if display_succeeds:
            await session.respond("想聊木工", deliver=deliver)
        else:
            with pytest.raises(BrokenPipeError):
                await session.respond("想聊木工", deliver=deliver)
        assert session.memory.pending_count == int(display_succeeds)
        assert len(session.history.turns) == 2 * int(display_succeeds)
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert personalization.events == (["delivered"] if display_succeeds else ["abandoned"])
    [trace] = traces.list_by_conversation(session.conversation_id)
    assert trace.assistant_turn_delivered == display_succeeds


def test_committed_reminder_survives_display_failure(tmp_path):
    session, _, _, reminders, traces = _session(tmp_path, response_json(route="action", tool="set_reminder"))

    async def scenario():
        with pytest.raises(BrokenPipeError):
            await session.respond("明天早上八點提醒我澆花", deliver=lambda result: (_ for _ in ()).throw(BrokenPipeError()))
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert len(reminders.list()) == 1
    [trace] = traces.list_by_conversation(session.conversation_id)
    assert trace.tool_success and not trace.assistant_turn_delivered


def test_delivery_tracking_failure_is_visible_without_losing_delivered_turn(tmp_path, caplog):
    class FailingPersonalization(RecordingPersonalization):
        async def mark_delivered(self, selection_id):
            raise RuntimeError("injected tracking failure")

    session, _, _, _, traces = _session(tmp_path, response_json(), personalization=FailingPersonalization())

    async def scenario():
        result = await session.respond("想聊木工", deliver=lambda result: None)
        assert result.status == "completed" and result.personalization_error
        assert session.memory.pending_count == 1 and len(session.history.turns) == 2
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert "tracking failed" in caplog.text
    [trace] = traces.list_by_conversation(session.conversation_id)
    assert trace.assistant_turn_delivered and "text_personalization_delivery_tracking_failed" in trace.validation_reason_codes


def test_concurrent_requests_are_serialized_with_complete_history(tmp_path):
    class YieldingLLM(RecordingLLM):
        async def generate(self, messages):
            await asyncio.sleep(0.01)
            return await super().generate(messages)

    session, llm, _, _, _ = _session(tmp_path, response_json(), response_json(), llm=YieldingLLM())

    async def scenario():
        await asyncio.gather(*(session.respond(text, deliver=lambda result: None) for text in ("第一輪木工", "第二輪木工")))
        assert len(session.history.turns) == 4 and session.memory.pending_count == 2
        await session.memory.shutdown()

    asyncio.run(scenario())
    assert llm.calls[1][-3]["content"] == "第一輪木工"
    assert llm.calls[1][-2]["role"] == "assistant"
    assert llm.calls[1][-1]["content"] == "第二輪木工"


def test_cancelled_generation_abandons_strategy_and_does_not_save_history(tmp_path):
    personalization = RecordingPersonalization()

    class SlowLLM:
        async def generate(self, messages):
            started.set()
            await asyncio.Event().wait()

    async def scenario():
        nonlocal started
        started = asyncio.Event()
        session, _, _, _, _ = _session(tmp_path, response_json(), llm=SlowLLM(), personalization=personalization)
        task = asyncio.create_task(session.respond("想聊木工", deliver=lambda result: pytest.fail("cancelled")))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not session.history.turns and session.memory.pending_count == 0
        await session.memory.shutdown()

    started = None
    asyncio.run(scenario())
    assert "delivered" not in personalization.events and "abandoned" in personalization.events


def _patch_stack_builder(tmp_path, monkeypatch, *, outputs=None):
    class FakeGroq(RecordingLLM):
        def __init__(self, **kwargs):
            super().__init__()
            self.client = FakeClient(*(outputs or []))
            self.closed = False
            self.configuration = kwargs

        def validate_configuration(self):
            pass

        def sync_client(self):
            return self.client

        async def close(self):
            self.closed = True

    providers = []

    def provider(**kwargs):
        value = FakeGroq(**kwargs)
        providers.append(value)
        return value

    args = cli.build_parser().parse_args([
        "--data-dir", str(tmp_path / "text_data"), "--rag-index", str(tmp_path / "rag.db"),
        "--memory-token-budget", "300", "--no-rag-reranker",
    ])
    args.rag_index.touch()
    monkeypatch.setattr(cli, "GroqLLMProvider", provider)
    monkeypatch.setattr(cli, "load_groq_env", lambda: None)
    monkeypatch.setattr(cli, "MultilingualE5Embedder", lambda *args, **kwargs: TopicEmbedder())
    monkeypatch.setattr(cli, "RAGStore", lambda *store_args: SimpleNamespace(metadata=lambda: {"embedding_model": args.embedding_model}))
    monkeypatch.setattr(cli, "build_health_rag_retriever", lambda *args, **kwargs: SimpleNamespace(search=lambda *args, **kwargs: ([], 0)))
    return args, providers


def test_builder_uses_isolated_paths_budget_and_production_planner(tmp_path, monkeypatch):
    args, providers = _patch_stack_builder(tmp_path, monkeypatch)

    async def scenario():
        stack = await cli.build_text_stack(args)
        session = stack.session
        assert session.memory.token_budget == session.executor.memory_token_budget == 300
        assert session.memory.store.db_path == args.data_dir / "memory.db"
        assert stack.reminder_db == args.data_dir / "reminders.db"
        assert session.executor.personalization_provider.store.db_path == args.data_dir / "personalization.db"
        assert session.trace_recorder.store.db_path == args.data_dir / "decision_traces.db"
        blocked = await session.respond("我現在胸痛", deliver=lambda result: None)
        assert blocked.status == "blocked_by_safety" and providers[0].client.completions.calls == []
        await session.memory.shutdown()
        await stack.groq.close()

    asyncio.run(scenario())
    assert providers[0].closed
    assert providers[0].configuration["require_explicit_finish_reason"] is True


def test_builder_respects_explicit_database_overrides(tmp_path, monkeypatch):
    args, providers = _patch_stack_builder(tmp_path, monkeypatch)
    for name in ("memory", "reminder", "personalization", "decision_trace"):
        setattr(args, f"{name}_db", tmp_path / "explicit" / f"{name}.db")

    async def scenario():
        stack = await cli.build_text_stack(args)
        assert stack.session.memory.store.db_path == args.memory_db
        assert stack.reminder_db == args.reminder_db
        assert stack.session.executor.personalization_provider.store.db_path == args.personalization_db
        assert stack.session.trace_recorder.store.db_path == args.decision_trace_db
        await stack.session.memory.shutdown()
        await stack.groq.close()

    asyncio.run(scenario())
    assert not args.data_dir.exists() and providers[0].closed


@pytest.mark.parametrize("attribute,value", [("memory_token_budget", 0), ("memory_idle_seconds", -1),
                                            ("memory_idle_seconds", float("nan")), ("memory_idle_seconds", float("inf")),
                                            ("max_tokens", 0), ("text", " ")])
def test_invalid_cli_configuration_has_no_database_side_effects(tmp_path, monkeypatch, attribute, value):
    args, providers = _patch_stack_builder(tmp_path, monkeypatch)
    setattr(args, attribute, value)
    with pytest.raises(ValueError):
        asyncio.run(cli.build_text_stack(args))
    assert providers == [] and not args.data_dir.exists()


def test_bad_rag_index_closes_client_before_any_text_database_created(tmp_path, monkeypatch):
    args, providers = _patch_stack_builder(tmp_path, monkeypatch)
    args.rag_index = tmp_path / "missing.db"
    with pytest.raises(cli.RAGIndexError):
        asyncio.run(cli.build_text_stack(args))
    assert providers[0].closed and not args.data_dir.exists()


def _patch_run(tmp_path, monkeypatch, *, extractor=None):
    session, llm, _, reminders, traces = _session(tmp_path, response_json(memory=True), extractor=extractor)
    closed = []

    async def close():
        closed.append(True)

    async def build(args):
        return cli.TextStack(session, SimpleNamespace(close=close), reminders.db_path)

    monkeypatch.setattr(cli, "build_text_stack", build)
    return session, closed


def test_single_turn_flushes_original_evidence_and_closes_client(tmp_path, monkeypatch):
    session, closed = _patch_run(tmp_path, monkeypatch, extractor=lambda *args, **kwargs: [
        _candidate(content="使用者在屏東學過木工")
    ])
    code = asyncio.run(cli.run(cli.build_parser().parse_args(["--text", "我在屏東學過木工"])))
    assert code == 0 and closed == [True] and session.memory.pending_count == 0
    [row] = session.memory.store.all_memories()
    assert "我在屏東學過木工" in row["source_text"]


def test_shutdown_failure_is_reported_as_unsaved_not_success(tmp_path, monkeypatch, capsys):
    def broken(*args, **kwargs):
        raise RuntimeError("injected extraction failure")

    session, closed = _patch_run(tmp_path, monkeypatch, extractor=broken)
    code = asyncio.run(cli.run(cli.build_parser().parse_args(["--text", "聊聊木工"])))
    assert code == 1 and closed == [True] and session.memory.pending_count == 1
    assert "not saved" in capsys.readouterr().err


@pytest.mark.parametrize("end", ["/quit", "EOF"])
def test_interactive_commands_do_not_enter_planner_and_exit_cleanly(tmp_path, monkeypatch, end):
    session, closed = _patch_run(tmp_path, monkeypatch)
    commands = iter(["", "/unknown", "/extract", "聊聊木工", "/extract", end])

    async def read():
        command = next(commands)
        if command == "EOF":
            raise EOFError
        return command

    monkeypatch.setattr(cli, "read_line", read)
    code = asyncio.run(cli.run(cli.build_parser().parse_args([])))
    assert code == 0 and closed == [True] and len(session.history.turns) == 2
    assert session.memory.pending_count == 0


def test_native_stdin_reader_accepts_pipe_and_removes_reader_on_cancellation(monkeypatch):
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "r") as reader, os.fdopen(write_fd, "w") as writer:
        monkeypatch.setattr(sys, "stdin", reader)

        async def scenario():
            writer.write("hello\n")
            writer.flush()
            assert await asyncio.wait_for(cli.read_line(), 1) == "hello"
            task = asyncio.create_task(cli.read_line())
            await asyncio.sleep(0)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert asyncio.get_running_loop().remove_reader(reader.fileno()) is False

        asyncio.run(scenario())


def test_native_stdin_reader_handles_multiple_buffered_unicode_lines(monkeypatch):
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "r") as reader, os.fdopen(write_fd, "w") as writer:
        monkeypatch.setattr(sys, "stdin", reader)

        async def scenario():
            writer.write("第一句\n第二句\n")
            writer.flush()
            assert await asyncio.wait_for(cli.read_line(), 1) == "第一句"
            # Keep the writer open: users should not have to signal EOF first.
            assert await asyncio.wait_for(cli.read_line(), 1) == "第二句"

        asyncio.run(scenario())


def test_native_stdin_reader_does_not_block_loop_on_partial_pipe_line(monkeypatch):
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "r") as reader:
        monkeypatch.setattr(sys, "stdin", reader)

        async def scenario():
            # Multi-byte UTF-8 may arrive across separate writes.
            encoded = "一行測試".encode("utf-8")
            task = asyncio.create_task(cli.read_line())
            os.write(write_fd, encoded[:1])

            async def finish():
                await asyncio.sleep(0.01)
                os.write(write_fd, encoded[1:] + b"\n")

            await asyncio.wait_for(asyncio.gather(task, finish()), 1)
            assert task.result() == "一行測試"

        try:
            asyncio.run(scenario())
        finally:
            os.close(write_fd)


def test_native_stdin_reader_accepts_regular_file_and_final_line(tmp_path, monkeypatch):
    path = tmp_path / "commands.txt"
    path.write_text("聊木工\n/quit", encoding="utf-8")
    with path.open(encoding="utf-8") as reader:
        monkeypatch.setattr(sys, "stdin", reader)

        async def scenario():
            assert await cli.read_line() == "聊木工"
            assert await cli.read_line() == "/quit"
            with pytest.raises(EOFError):
                await cli.read_line()

        asyncio.run(scenario())


def test_text_entrypoint_help_imports_no_audio_stack():
    result = subprocess.run([
        sys.executable, "-c", "import sys; from app.agent.cli import build_parser; "
        "assert not any(n.startswith(('app.audio', 'app.stt', 'app.tts')) for n in sys.modules); "
        "build_parser().print_help()",
    ], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0 and "--data-dir" in result.stdout
