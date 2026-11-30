"""Integration tests for final STT -> full Agent -> spoken TTS."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.agent.executor import AgentExecutor, REPLY_CHECK_UNAVAILABLE_REPLY
import app.conversation.agent_voice_cli as agent_voice_cli
from app.conversation.agent_voice_cli import build_parser, cleanup_turn_audio
from app.conversation.agent_voice_pipeline import AgentVoicePipeline
from app.conversation.hybrid_listener import FastPathUtterance
from app.decision_trace import DecisionTraceRecorder, DecisionTraceStore
from app.llm.provider import (
    ConversationHistory,
    LLMChunk,
    LLMProvider,
    LLMReply,
    LLMRequestError,
    StreamingLLMProvider,
)
from app.stt.schemas import HybridSTTResult
from app.tts.schemas import RenderedAudio
from app.tools.schemas import ToolResult


class FakeRecognizer:
    def __init__(self, final_text: str, events: list[str]) -> None:
        self.final_text = final_text
        self.events = events
        self.closed = False

    async def verify(self, audio, *, partial_text, sample_rate):
        self.events.append("final-stt")
        return HybridSTTResult(
            text=self.final_text,
            partial_text=partial_text,
            source="mlx_whisper",
            language="zh",
            model="fake-whisper",
            device="Device(gpu, 0)",
            audio_duration_ms=len(audio) / sample_rate * 1000,
            processing_ms=10.0,
        )

    async def close(self):
        self.closed = True


class FakeListener:
    def __init__(self, utterance, recognizer, events):
        self.utterance = utterance
        self.recognizer = recognizer
        self.events = events
        self.closed = False

    async def listen(self, stop_event, **callbacks):
        self.events.append("listen")
        return self.utterance

    def stop(self):
        self.events.append("mic-stop")

    async def close(self):
        self.closed = True
        await self.recognizer.close()


class FakeLLM(LLMProvider):
    def __init__(self, events, text="今天辛苦了，先休息一下吧。") -> None:
        self.events = events
        self.text = text
        self.messages = []

    async def generate(self, messages):
        self.events.append("final-llm")
        self.messages.append([dict(item) for item in messages])
        return LLMReply(self.text, "fake-groq", 12.0)


class FakeStreamingLLM(StreamingLLMProvider):
    def __init__(self, events) -> None:
        self.events = events

    async def generate(self, messages):
        raise AssertionError("streaming test must not call generate()")

    def stream_generate(self, messages):
        async def chunks():
            self.events.append("stream-start")
            yield LLMChunk(
                text="第一句。",
                model="fake-stream",
                sequence=0,
                is_final=False,
                processing_ms=5.0,
                time_to_first_token_ms=5.0,
            )
            await asyncio.sleep(0.01)
            self.events.append("stream-second")
            yield LLMChunk(
                text="第二句。",
                model="fake-stream",
                sequence=1,
                is_final=False,
                processing_ms=15.0,
                time_to_first_token_ms=5.0,
            )
            yield LLMChunk(
                text="",
                model="fake-stream",
                sequence=2,
                is_final=True,
                processing_ms=16.0,
                time_to_first_token_ms=5.0,
                completion_tokens=8,
                finish_reason="stop",
            )
            self.events.append("stream-finished")

        return chunks()


class FakeTTS:
    device = "mlx:gpu"

    def __init__(self, events):
        self.events = events
        self.spoken = []
        self.closed = False

    async def render_audio(self, text):
        self.events.append("tts")
        self.spoken.append(text)
        return RenderedAudio(
            samples=np.full(2_400, 0.1, dtype=np.float32),
            sample_rate=24_000,
            processing_ms=3.0,
            peak_memory_mb=20.0,
        )

    def close(self):
        self.closed = True


class FakePlayer:
    def __init__(self, sample_rate, prebuffer_ms=0.0):
        self.first_output_at = None
        self.started = False
        self.underrun_count = 0
        self.underrun_ms = 0.0

    def write(self, samples):
        pass

    def start(self):
        self.started = True
        self.first_output_at = time.perf_counter()

    def mark_source_finished(self):
        pass

    def wait_until_drained(self):
        return True

    def stop(self):
        pass


class TrackingPlayer(FakePlayer):
    instances = []

    def __init__(self, sample_rate, prebuffer_ms=0.0):
        super().__init__(sample_rate, prebuffer_ms)
        self.parts = []
        self.stop_count = 0
        type(self).instances.append(self)

    def write(self, samples):
        self.parts.append(np.asarray(samples).copy())

    def stop(self):
        self.stop_count += 1
        self.parts.clear()


class FakeMemoryRuntime:
    def __init__(self):
        self.turns = []
        self.shutdown_called = False

    async def add_turn(self, user_text, assistant_text):
        self.turns.append((user_text, assistant_text))

    async def shutdown(self):
        self.shutdown_called = True


def _utterance(text="我今天有點累"):
    return FastPathUtterance(
        samples=np.ones(16_000, dtype=np.float32),
        sample_rate=16_000,
        speech_end_at=time.perf_counter(),
        fast_text=text,
        fast_commit_ms=20.0,
        funasr_processing_ms=30.0,
    )


def _chat_plan(_text: str):
    return {
        "status": "ready",
        "safety": {"triggered": False},
        "route": "chat",
        "router_reason": "test",
        "decision": {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": False,
            "tool": None,
            "reason": "test",
        },
    }


def _action_plan(_text: str):
    plan = _chat_plan(_text)
    plan["route"] = "action"
    plan["decision"]["tool"] = "set_reminder"
    return plan


def test_final_whisper_text_runs_through_agent_then_tts(tmp_path, monkeypatch):
    monkeypatch.setattr("app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer)
    events: list[str] = []
    recognizer = FakeRecognizer("我今天有一點累。", events)
    listener = FakeListener(_utterance(), recognizer, events)
    llm = FakeLLM(events)
    tts = FakeTTS(events)
    history = ConversationHistory(system_prompt="sys")
    memory = FakeMemoryRuntime()
    planner_inputs = []

    def planner(text):
        events.append("safety-router-decision")
        planner_inputs.append(text)
        return _chat_plan(text)

    pipeline = AgentVoicePipeline(
        listener=listener,
        executor=AgentExecutor(llm=llm, conversation_history=history),
        tts=tts,
        history=history,
        memory=memory,
        planner=planner,
        output_dir=tmp_path,
        playback_cooldown_ms=0,
    )

    result = asyncio.run(pipeline.run_turn(asyncio.Event()))

    assert result is not None
    assert planner_inputs == ["我今天有一點累。"]
    assert result.fast_text == "我今天有點累"
    assert result.final_text == "我今天有一點累。"
    assert result.stt_source == "mlx_whisper"
    assert result.agent.route == "chat"
    assert llm.messages[0][-1] == {"role": "user", "content": "我今天有一點累。"}
    assert "Unified Context" in llm.messages[0][0]["content"]
    assert tts.spoken == ["今天辛苦了，先休息一下吧。"]
    assert memory.turns == [("我今天有一點累。", result.agent.text)]
    assert history.turns[-2:] == [
        {"role": "user", "content": "我今天有一點累。"},
        {"role": "assistant", "content": result.agent.text},
    ]
    assert result.audio_path.is_file()
    assert events.index("mic-stop") < events.index("final-stt")
    assert events.index("final-stt") < events.index("safety-router-decision")
    assert events.index("safety-router-decision") < events.index("final-llm")
    assert events.index("final-llm") < events.index("tts")


def test_failed_voice_reply_check_speaks_only_the_fallback_and_does_not_queue_memory(tmp_path, monkeypatch):
    monkeypatch.setattr("app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer)
    events = []
    history = ConversationHistory(system_prompt="sys")
    memory = FakeMemoryRuntime()
    tts = FakeTTS(events)

    def unavailable_check(*_args):
        raise TimeoutError("synthetic check outage")

    pipeline = AgentVoicePipeline(
        listener=FakeListener(_utterance(), FakeRecognizer("合成測試問題", events), events),
        executor=AgentExecutor(llm=FakeLLM(events, "不應輸出或記住的草稿。"), conversation_history=history,
                               chat_advice_check=unavailable_check),
        tts=tts, history=history, memory=memory, planner=_chat_plan,
        output_dir=tmp_path, playback_cooldown_ms=0,
    )
    result = asyncio.run(pipeline.run_turn(asyncio.Event()))
    assert result.agent.status == "capability_unavailable"
    assert "".join(tts.spoken) == REPLY_CHECK_UNAVAILABLE_REPLY and not memory.turns
    assert history.turns[-1]["content"] == REPLY_CHECK_UNAVAILABLE_REPLY


@pytest.mark.parametrize("finish_reason", ["length", None])
def test_incomplete_native_reply_never_reaches_speech_history_or_memory(tmp_path, monkeypatch, finish_reason):
    from app.llm.groq_provider import GroqLLMProvider

    monkeypatch.setattr("app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer)
    events = []
    history = ConversationHistory(system_prompt="sys")
    memory = FakeMemoryRuntime()
    tts = FakeTTS(events)
    response = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content="不完整的合成草稿"), finish_reason=finish_reason)])
    llm = GroqLLMProvider(
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs: response))),
        require_explicit_finish_reason=True,
    )
    pipeline = AgentVoicePipeline(
        listener=FakeListener(_utterance(), FakeRecognizer("合成測試問題", events), events),
        executor=AgentExecutor(llm=llm, conversation_history=history, chat_advice_check=lambda *args: []),
        tts=tts, history=history, memory=memory, planner=_chat_plan,
        output_dir=tmp_path, playback_cooldown_ms=0,
    )
    with pytest.raises(LLMRequestError):
        asyncio.run(pipeline.run_turn(asyncio.Event()))
    assert not tts.spoken and not history.turns and not memory.turns


def test_decision_trace_storage_failure_does_not_fail_voice_turn(
    tmp_path,
    monkeypatch,
):
    class BrokenTraceStore:
        def insert(self, _trace):
            raise OSError("trace disk unavailable")

        def update(self, _trace):
            raise OSError("trace disk unavailable")

    monkeypatch.setattr("app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer)
    events: list[str] = []
    recognizer = FakeRecognizer("今天想聊聊天。", events)
    listener = FakeListener(_utterance("今天想聊聊天"), recognizer, events)
    recorder = DecisionTraceRecorder(BrokenTraceStore())
    pipeline = AgentVoicePipeline(
        listener=listener,
        executor=AgentExecutor(llm=FakeLLM(events)),
        tts=FakeTTS(events),
        history=ConversationHistory(system_prompt="sys"),
        planner=_chat_plan,
        output_dir=tmp_path,
        playback_cooldown_ms=0,
        trace_recorder=recorder,
    )

    result = asyncio.run(pipeline.run_turn(asyncio.Event()))

    assert result is not None
    assert result.agent.status == "completed"
    assert [failure.operation for failure in recorder.failures] == [
        "start",
        "finalize",
    ]


def test_streaming_agent_chat_starts_tts_before_llm_finishes(tmp_path, monkeypatch):
    monkeypatch.setattr("app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer)
    events: list[str] = []
    recognizer = FakeRecognizer("你好。", events)
    listener = FakeListener(_utterance("你好"), recognizer, events)
    tts = FakeTTS(events)
    history = ConversationHistory(system_prompt="sys")
    pipeline = AgentVoicePipeline(
        listener=listener,
        executor=AgentExecutor(
            llm=FakeStreamingLLM(events),
            conversation_history=history,
        ),
        tts=tts,
        history=history,
        planner=_chat_plan,
        output_dir=tmp_path,
        playback_cooldown_ms=0,
        stream_agent_response=True,
    )

    result = asyncio.run(pipeline.run_turn(asyncio.Event()))

    assert result is not None
    assert result.agent.text == "第一句。第二句。"
    assert tts.spoken == ["第一句。", "第二句。"]
    assert events.index("tts") < events.index("stream-second")
    assert result.audio_path.is_file()


def test_streaming_agent_response_can_now_be_combined_with_barge_in(tmp_path):
    """Replaces the old guard test: the two modes are no longer exclusive.

    The previous expectation (`ValueError: cannot yet be combined`) encoded a
    real limitation — the LLM stream was consumed to completion inside
    `execute()` before barge-in monitoring could start. Generation now runs as a
    concurrent task under a turn cancellation context, so the guard is gone and
    the inverse is asserted here.
    """
    events: list[str] = []
    pipeline = AgentVoicePipeline(
        listener=FakeListener(None, FakeRecognizer("", events), events),
        executor=AgentExecutor(llm=FakeStreamingLLM(events)),
        tts=FakeTTS(events),
        history=ConversationHistory(system_prompt="sys"),
        output_dir=tmp_path,
        stream_agent_response=True,
        barge_in_enabled=True,
    )

    assert pipeline.stream_agent_response is True
    assert pipeline.barge_in_enabled is True


def test_safety_stop_is_spoken_without_calling_final_llm(tmp_path, monkeypatch):
    monkeypatch.setattr("app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer)
    events: list[str] = []
    recognizer = FakeRecognizer("我現在胸口很悶", events)
    listener = FakeListener(_utterance("我現在胸口很悶"), recognizer, events)
    llm = FakeLLM(events)
    tts = FakeTTS(events)
    history = ConversationHistory(system_prompt="sys")

    def blocked_plan(_text):
        return {
            "status": "blocked_by_safety",
            "safety": {
                "triggered": True,
                "user_message": "請立即撥打 119，並請身邊的人協助。",
            },
            "route": None,
            "decision": None,
        }

    pipeline = AgentVoicePipeline(
        listener=listener,
        executor=AgentExecutor(llm=llm, conversation_history=history),
        tts=tts,
        history=history,
        planner=blocked_plan,
        output_dir=tmp_path,
        playback_cooldown_ms=0,
    )

    result = asyncio.run(pipeline.run_turn(asyncio.Event()))

    assert result is not None
    assert result.agent.status == "blocked_by_safety"
    assert result.agent.route is None
    assert llm.messages == []
    assert "".join(tts.spoken) == "請立即撥打 119，並請身邊的人協助。"


@pytest.mark.parametrize("existing_context", [False, True])
def test_a_local_safety_stop_does_not_enter_the_next_voice_turns_cloud_context(tmp_path, monkeypatch, existing_context):
    from app.agent.test_unified_planner import FakeClient, response_json
    from app.agent.unified_planner import make_unified_agent_planner

    monkeypatch.setattr("app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer)
    events = []
    blocked_text = "我現在胸痛"
    next_text = "今天想聊聊種花。"
    recognizer = FakeRecognizer(blocked_text, events)
    listener = FakeListener(_utterance(blocked_text), recognizer, events)
    llm, tts = FakeLLM(events), FakeTTS(events)
    history, memory = ConversationHistory(system_prompt="sys"), FakeMemoryRuntime()
    if existing_context:
        history.add_user("剛才想聊聊園藝。")
        history.add_assistant("想從種花聊起嗎？")
    before = [dict(turn) for turn in history.turns]
    client = FakeClient(response_json())
    pipeline = AgentVoicePipeline(
        listener=listener, executor=AgentExecutor(llm=llm, conversation_history=history),
        tts=tts, history=history, memory=memory,
        planner=make_unified_agent_planner(client=client, conversation_history=history),
        output_dir=tmp_path, playback_cooldown_ms=0,
    )

    async def scenario():
        stopped = await pipeline.run_turn(asyncio.Event())
        assert stopped.agent.status == "blocked_by_safety" and not client.completions.calls
        assert history.turns == before and not memory.turns
        recognizer.final_text = next_text
        listener.utterance = _utterance(next_text)
        completed = await pipeline.run_turn(asyncio.Event())
        assert completed.agent.status == "completed"
        assert [row for row in client.completions.calls[0]["messages"] if row["role"] != "system"] == [*before,
            {"role": "user", "content": next_text}]
        assert [row for row in llm.messages[0] if row["role"] != "system"] == [*before,
            {"role": "user", "content": next_text}]
        assert memory.turns == [(next_text, completed.agent.text)]

    asyncio.run(scenario())


def test_agent_executor_uses_prior_delivered_voice_history():
    events = []
    history = ConversationHistory(system_prompt="sys")
    history.add_user("我剛才說今天很累。")
    history.add_assistant("那先休息一下。")
    llm = FakeLLM(events)
    executor = AgentExecutor(llm=llm, conversation_history=history)

    asyncio.run(executor.execute("你還記得嗎？", _chat_plan("x")))

    assert llm.messages[0][1:3] == history.turns
    assert llm.messages[0][-1] == {"role": "user", "content": "你還記得嗎？"}


def test_pipeline_close_releases_voice_resources(tmp_path):
    events = []
    recognizer = FakeRecognizer("你好", events)
    listener = FakeListener(None, recognizer, events)
    tts = FakeTTS(events)
    memory = FakeMemoryRuntime()
    pipeline = AgentVoicePipeline(
        listener=listener,
        executor=AgentExecutor(llm=FakeLLM(events)),
        tts=tts,
        history=ConversationHistory(system_prompt="sys"),
        memory=memory,
        planner=_chat_plan,
        output_dir=tmp_path,
    )

    asyncio.run(pipeline.close())

    assert listener.closed is True
    assert recognizer.closed is True
    assert tts.closed is True
    assert memory.shutdown_called is True


def test_agent_voice_cli_defaults_to_complete_local_stack():
    args = build_parser().parse_args([])

    assert args.rag_device == "mps"
    assert args.memory_db == Path("data/memory/memories.db")
    assert args.personalization_db == Path(
        "data/personalization/personalization.db"
    )
    assert args.reminder_db == Path("data/reminders/reminders.db")
    assert args.playback_cooldown_ms == 750.0
    assert args.barge_in is False
    assert args.speaker_barge_in is False
    assert args.barge_in_confirm_ms == 180.0
    assert args.preload_only is False
    assert args.keep_audio is False


def test_agent_voice_cli_has_an_explicit_speaker_aec_mode():
    parser = build_parser()

    args = parser.parse_args(["--speaker-barge-in"])

    assert args.speaker_barge_in is True
    assert args.barge_in is False
    with pytest.raises(SystemExit):
        parser.parse_args(["--speaker-barge-in", "--barge-in"])


def test_agent_voice_cli_cleans_reply_audio_unless_explicitly_retained(tmp_path):
    temporary = tmp_path / "temporary.wav"
    temporary.write_bytes(b"RIFF")
    assert cleanup_turn_audio(temporary, keep_audio=False) is True
    assert temporary.exists() is False

    retained = tmp_path / "retained.wav"
    retained.write_bytes(b"RIFF")
    assert cleanup_turn_audio(retained, keep_audio=True) is False
    assert retained.read_bytes() == b"RIFF"


def test_agent_voice_cli_preload_uses_the_resources_carried_by_voice_stack(
    monkeypatch,
):
    class FakePipeline:
        def __init__(self):
            self.tts = SimpleNamespace(device="mlx")
            self.turns = []
            self.closed = False

        async def preload(self):
            return {
                "recognizer_ms": 1.0,
                "vad_ms": 2.0,
                "whisper_warmup_ms": 3.0,
                "tts_load_ms": 4.0,
                "tts_warmup_ms": 5.0,
            }

        async def close(self):
            self.closed = True

    class FakeScheduler:
        def __init__(self):
            self.stopped = False

        def stop(self):
            self.stopped = True

    class FakeEmbedder:
        device = "mps"

        def __init__(self):
            self.loaded = False

        def load(self):
            self.loaded = True

    class FakeMemory:
        def __init__(self):
            self.resumed = False

        def resume_pending(self):
            self.resumed = True

    pipeline = FakePipeline()
    scheduler = FakeScheduler()
    embedder = FakeEmbedder()
    memory = FakeMemory()
    stack = SimpleNamespace(
        pipeline=pipeline,
        history=SimpleNamespace(),
        memory=memory,
        reminder_store=SimpleNamespace(),
        reminder_scheduler=scheduler,
        embedder=embedder,
        recognizer=SimpleNamespace(
            streaming_device="cpu",
            final_device="Device(gpu, 0)",
        ),
        groq=SimpleNamespace(model="fake-groq"),
        expired_at_startup=0,
        recalled_count=0,
    )
    monkeypatch.setattr(agent_voice_cli, "build_voice_stack", lambda _args: stack)
    args = build_parser().parse_args(["--preload-only"])

    result = asyncio.run(agent_voice_cli.run(args))

    assert result == 0
    assert embedder.loaded is True
    assert memory.resumed is True
    assert scheduler.stopped is True
    assert pipeline.closed is True


def test_barge_in_stops_playback_preserves_committed_tool_and_reenters_listening(
    tmp_path,
    monkeypatch,
):
    class MappingRecognizer(FakeRecognizer):
        async def verify(self, audio, *, partial_text, sample_rate):
            self.final_text = {
                "提醒預覽": "明天早上八點提醒我吃藥",
                "插話預覽": "等等，我想改一下",
            }[partial_text]
            return await super().verify(
                audio,
                partial_text=partial_text,
                sample_rate=sample_rate,
            )

    class ScriptedBargeListener(FakeListener):
        def __init__(self, initial, interruption, recognizer, events, audio_ready):
            super().__init__(initial, recognizer, events)
            self.interruption = interruption
            self.audio_ready = audio_ready
            self.listen_count = 0

        async def listen(self, stop_event, **callbacks):
            self.listen_count += 1
            self.events.append(f"listen-{self.listen_count}")
            if self.listen_count == 1:
                return self.utterance
            if self.listen_count == 2:
                await self.audio_ready.wait()
                callbacks["on_speech_start"]()
                callbacks["on_partial"]("等等")
                await asyncio.sleep(0.01)
                callbacks["on_speech_end"]()
                return self.interruption
            await stop_event.wait()
            return None

    class SequentialLLM(FakeLLM):
        async def generate(self, messages):
            self.events.append("final-llm")
            self.messages.append([dict(item) for item in messages])
            text = (
                "第一句。這一段不應該播完。"
                if len(self.messages) == 1
                else "我在聽，你接著說。"
            )
            return LLMReply(text, "fake-groq", 12.0)

    class InterruptibleTTS(FakeTTS):
        def __init__(self, events, audio_ready):
            super().__init__(events)
            self.audio_ready = audio_ready
            self.cancelled = False

        async def render_audio(self, text):
            self.events.append(f"tts:{text}")
            self.spoken.append(text)
            if text == "第一句。":
                self.audio_ready.set()
            if text == "這一段不應該播完。":
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    self.cancelled = True
                    raise
            return RenderedAudio(
                samples=np.full(2_400, 0.1, dtype=np.float32),
                sample_rate=24_000,
                processing_ms=3.0,
                peak_memory_mb=20.0,
            )

    async def scenario():
        TrackingPlayer.instances = []
        monkeypatch.setattr(
            "app.tts.kokoro_streaming.AudioStreamPlayer",
            TrackingPlayer,
        )
        events = []
        audio_ready = asyncio.Event()
        recognizer = MappingRecognizer("", events)
        listener = ScriptedBargeListener(
            _utterance("提醒預覽"),
            _utterance("插話預覽"),
            recognizer,
            events,
            audio_ready,
        )
        llm = SequentialLLM(events)
        tts = InterruptibleTTS(events, audio_ready)
        history = ConversationHistory(system_prompt="sys")
        memory = FakeMemoryRuntime()
        tool_calls = []
        interrupted_agents = []
        trace_store = DecisionTraceStore(tmp_path / "decision_traces.db")
        trace_recorder = DecisionTraceRecorder(trace_store)

        async def set_reminder(text):
            tool_calls.append(text)
            return ToolResult(
                tool="set_reminder",
                success=True,
                message="提醒已建立",
                data={"reminder_id": 9},
            )

        def planner(text):
            return _action_plan(text) if "提醒" in text else _chat_plan(text)

        pipeline = AgentVoicePipeline(
            listener=listener,
            executor=AgentExecutor(
                llm=llm,
                tools={"set_reminder": set_reminder},
                conversation_history=history,
            ),
            tts=tts,
            history=history,
            memory=memory,
            planner=planner,
            output_dir=tmp_path,
            playback_cooldown_ms=0,
            barge_in_enabled=True,
            barge_in_confirm_ms=0,
            trace_recorder=trace_recorder,
            conversation_id="barge-in-conversation",
        )
        result = await pipeline.run_turn(
            asyncio.Event(),
            on_barge_partial=lambda text: events.append(f"barge:{text}"),
            on_barge_in=lambda agent, utterance: interrupted_agents.append(agent),
        )
        return (
            result,
            listener,
            tts,
            history,
            memory,
            tool_calls,
            interrupted_agents,
            trace_store,
        )

    (
        result,
        listener,
        tts,
        history,
        memory,
        tool_calls,
        interrupted_agents,
        trace_store,
    ) = asyncio.run(scenario())

    assert result is not None
    assert result.final_text == "等等，我想改一下"
    assert result.barge_in_count == 1
    assert listener.listen_count == 3
    assert tts.cancelled is True
    assert len(TrackingPlayer.instances) == 2
    assert TrackingPlayer.instances[0].stop_count >= 1
    assert TrackingPlayer.instances[0].parts == []
    assert not (tmp_path / ".turn_01.wav.partial").exists()
    assert result.audio_path.is_file()
    assert tool_calls == ["明天早上八點提醒我吃藥"]
    assert interrupted_agents[0].tool_result is not None
    assert interrupted_agents[0].tool_result.success is True
    assert history.turns == [
        {"role": "user", "content": "等等，我想改一下"},
        {"role": "assistant", "content": result.agent.text},
    ]
    assert memory.turns == [("等等，我想改一下", result.agent.text)]
    traces = trace_store.list_by_conversation("barge-in-conversation")
    assert len(traces) == 2
    interrupted_trace, delivered_trace = traces
    assert interrupted_trace.tool_success is True
    assert interrupted_trace.reminder_id == 9
    assert interrupted_trace.barge_in_occurred is True
    assert interrupted_trace.assistant_turn_cancelled is True
    assert interrupted_trace.turn_status == "cancelled_by_barge_in"
    assert delivered_trace.trace_id != interrupted_trace.trace_id
    assert delivered_trace.turn_id != interrupted_trace.turn_id
    assert delivered_trace.assistant_turn_delivered is True
    assert delivered_trace.turn_status == "completed"
