"""Turn-level cancellation: streaming + barge-in, races, and commit boundaries.

Every test here is event-driven. Nothing synchronises with `sleep()` on a
duration that could make the suite flaky on a loaded machine.
"""

from __future__ import annotations

import asyncio
import gc
import time
import warnings

import numpy as np
import pytest

from app.agent.executor import AgentExecutor
from app.conversation.agent_voice_pipeline import AgentVoicePipeline
from app.conversation.hybrid_listener import FastPathUtterance
from app.conversation.turn_cancellation import (
    CANCELLED,
    COMPLETED,
    PLAYING,
    REASON_BARGE_IN,
    REASON_ERROR,
    REASON_SHUTDOWN,
    VoiceTurnCancellation,
    latency_summary,
)
from app.llm.provider import (
    ConversationHistory,
    LLMChunk,
    LLMProvider,
    LLMReply,
    StreamingLLMProvider,
)
from app.personalization.schemas import (
    PersonalizationContext,
    PersonalizationSelection,
)
from app.stt.schemas import HybridSTTResult
from app.tts.kokoro_streaming import KokoroSentenceStream
from app.tts.schemas import RenderedAudio
from app.tools.schemas import ToolResult


# --------------------------------------------------------------------------
# Test doubles
# --------------------------------------------------------------------------


def _audio(value: float = 0.1) -> RenderedAudio:
    return RenderedAudio(
        samples=np.full(2_400, value, dtype=np.float32),
        sample_rate=24_000,
        processing_ms=3.0,
        peak_memory_mb=20.0,
    )


def _utterance(text: str) -> FastPathUtterance:
    return FastPathUtterance(
        samples=np.ones(16_000, dtype=np.float32),
        sample_rate=16_000,
        speech_end_at=time.perf_counter(),
        fast_text=text,
        fast_commit_ms=20.0,
        funasr_processing_ms=30.0,
    )


def _chat_plan(_text: str) -> dict:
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


def _action_plan(text: str) -> dict:
    plan = _chat_plan(text)
    plan["route"] = "action"
    plan["decision"]["tool"] = "set_reminder"
    return plan


class ScriptedRecognizer:
    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = mapping
        self.closed = False

    async def verify(self, audio, *, partial_text, sample_rate):
        return HybridSTTResult(
            text=self.mapping[partial_text],
            partial_text=partial_text,
            source="mlx_whisper",
            language="zh",
            model="fake-whisper",
            device="cpu",
            audio_duration_ms=1000.0,
            processing_ms=10.0,
        )

    async def close(self):
        self.closed = True


class ScriptedListener:
    """First call yields the user turn, second waits for a cue then interrupts."""

    def __init__(self, recognizer, first, interruption, *, cue=None, speech_ms=5.0):
        self.recognizer = recognizer
        self.first = first
        self.interruption = interruption
        self.cue = cue
        self.speech_ms = speech_ms
        self.listen_count = 0
        self.stop_count = 0
        self.closed = False

    async def listen(self, stop_event, **callbacks):
        self.listen_count += 1
        if self.listen_count == 1:
            return self.first
        if self.listen_count == 2 and self.interruption is not None:
            if self.cue is not None:
                await self.cue.wait()
            if callbacks.get("on_speech_start"):
                callbacks["on_speech_start"]()
            # Real speech occupies time; without it the confirmation timer
            # would be cancelled in the same scheduler pass it was created.
            await asyncio.sleep(self.speech_ms / 1000)
            if callbacks.get("on_speech_end"):
                callbacks["on_speech_end"]()
            return self.interruption
        await stop_event.wait()
        return None

    def stop(self):
        self.stop_count += 1

    async def close(self):
        self.closed = True
        await self.recognizer.close()


class ChunkedStreamingLLM(StreamingLLMProvider):
    """Emits scripted clauses, optionally pausing on a cue between them."""

    def __init__(
        self,
        chunks,
        *,
        gate_after=None,
        gate=None,
        released=None,
        later_chunks=None,
    ):
        self.chunks = chunks
        # A follow-up turn reuses the same provider; giving it distinct text
        # makes "the interrupted reply was not committed" actually falsifiable.
        self.later_chunks = later_chunks or chunks
        self.gate_after = gate_after
        self.gate = gate
        self.released = released
        self.emitted: list[str] = []
        self.streams: list[list[str]] = []
        self.closed = False
        self.cancelled = False
        self.stream_count = 0

    async def generate(self, messages):
        raise AssertionError("streaming test must not call generate()")

    def stream_generate(self, messages):
        self.stream_count += 1
        gated = self.stream_count == 1
        script = self.chunks if gated else self.later_chunks
        emitted: list[str] = []
        self.streams.append(emitted)

        async def chunks():
            try:
                for index, text in enumerate(script):
                    if gated and self.gate_after is not None and index == self.gate_after:
                        if self.released is not None:
                            self.released.set()
                        if self.gate is not None:
                            await self.gate.wait()
                    emitted.append(text)
                    self.emitted.append(text)
                    yield LLMChunk(
                        text=text,
                        model="fake-stream",
                        sequence=index,
                        is_final=False,
                        processing_ms=5.0 * (index + 1),
                        time_to_first_token_ms=5.0,
                    )
                yield LLMChunk(
                    text="",
                    model="fake-stream",
                    sequence=len(script),
                    is_final=True,
                    processing_ms=50.0,
                    time_to_first_token_ms=5.0,
                    completion_tokens=8,
                    finish_reason="stop",
                )
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            finally:
                # Mirrors the provider's own resource release.
                self.closed = True

        return chunks()


class CountingTTS:
    device = "mlx:gpu"

    def __init__(self, *, ready=None, ready_on=None, block_on=None, gate=None):
        self.spoken: list[str] = []
        self.completed: list[str] = []
        self.ready = ready
        self.ready_on = ready_on
        self.block_on = block_on
        self.gate = gate
        self.closed = False

    async def render_audio(self, text):
        self.spoken.append(text)
        if self.ready is not None and (self.ready_on is None or text == self.ready_on):
            self.ready.set()
        if self.block_on is not None and text == self.block_on and self.gate is not None:
            await self.gate.wait()
        self.completed.append(text)
        return _audio()

    def close(self):
        self.closed = True


class TrackingPlayer:
    instances: list["TrackingPlayer"] = []

    def __init__(self, sample_rate, prebuffer_ms=0.0):
        self.sample_rate = sample_rate
        self.parts: list[np.ndarray] = []
        self.started = False
        self.stop_count = 0
        self.first_output_at = None
        self.underrun_count = 0
        self.underrun_ms = 0.0
        type(self).instances.append(self)

    def write(self, samples):
        self.parts.append(np.asarray(samples).copy())

    def start(self):
        self.started = True
        self.first_output_at = time.perf_counter()

    def mark_source_finished(self):
        pass

    def wait_until_drained(self):
        return True

    def stop(self):
        self.stop_count += 1
        self.parts.clear()


class RecordingPersonalization:
    def __init__(self):
        self.delivered: list[int] = []
        self.abandoned: list[int] = []
        self._next = 0

    async def observe_feedback(self, user_text, *, decision_id=None):
        return None

    async def select(self, user_text):
        self._next += 1
        return PersonalizationSelection(
            selection_id=self._next,
            user_id="default",
            # "conversation" counts as delivered whenever the reply is
            # non-empty, which keeps these tests about cancellation rather
            # than about the delivery-wording matcher.
            action="conversation",
            score=1.0,
            context=PersonalizationContext(
                time_of_day=0.5,
                fatigue=0.5,
                recent_health_flag=0.0,
                walking_preference=0.5,
                recent_activity=0.5,
                previous_acceptance_rate=0.5,
            ),
            created_at="2026-09-24T10:00:00+08:00",
        )

    async def mark_delivered(self, selection_id):
        self.delivered.append(selection_id)

    async def abandon(self, selection_id):
        # Mirrors `PersonalizationStore.abandon`, whose UPDATE is scoped to
        # `delivery_status = 'selected'`: a repeat call changes nothing.
        if selection_id in self.delivered or selection_id in self.abandoned:
            return
        self.abandoned.append(selection_id)


class FakeMemoryRuntime:
    def __init__(self):
        self.turns = []
        self.shutdown_called = False

    async def add_turn(self, user_text, assistant_text):
        self.turns.append((user_text, assistant_text))

    async def shutdown(self):
        self.shutdown_called = True


def _pipeline(tmp_path, *, llm, tts, listener, history, monkeypatch, **kwargs):
    monkeypatch.setattr(
        "app.tts.kokoro_streaming.AudioStreamPlayer", TrackingPlayer
    )
    TrackingPlayer.instances = []
    executor_kwargs = kwargs.pop("executor_kwargs", {})
    return AgentVoicePipeline(
        listener=listener,
        executor=AgentExecutor(
            llm=llm,
            conversation_history=history,
            **executor_kwargs,
        ),
        tts=tts,
        history=history,
        planner=kwargs.pop("planner", _chat_plan),
        output_dir=tmp_path,
        playback_cooldown_ms=0,
        **kwargs,
    )


# ==========================================================================
# A. Normal streaming
# ==========================================================================


def test_streaming_turn_chunks_tts_and_completes_with_barge_in_armed(
    tmp_path, monkeypatch
):
    """1-2: tokens become clauses, the final partial clause is flushed."""
    history = ConversationHistory(system_prompt="sys")
    llm = ChunkedStreamingLLM(["好的，", "我可以幫你", "處理這件事情"])
    tts = CountingTTS()
    listener = ScriptedListener(
        ScriptedRecognizer({"你好": "你好"}), _utterance("你好"), None
    )
    pipeline = _pipeline(
        tmp_path,
        llm=llm,
        tts=tts,
        listener=listener,
        history=history,
        monkeypatch=monkeypatch,
        stream_agent_response=True,
        barge_in_enabled=True,
        barge_in_confirm_ms=0,
    )

    result = asyncio.run(pipeline.run_turn(asyncio.Event()))

    assert result is not None
    assert result.agent.text == "好的，我可以幫你處理這件事情"
    # "好的，" is a soft boundary below the split threshold, so the first
    # spoken clause only closes once enough text has arrived.
    assert "".join(tts.spoken) == "好的，我可以幫你處理這件事情"
    assert result.barge_in_count == 0
    assert pipeline.last_turn.state == COMPLETED
    assert pipeline.last_turn.cancelled is False


def test_completed_streaming_turn_commits_history_memory_and_delivery(
    tmp_path, monkeypatch
):
    """3-5: a delivered turn writes history, memory pending, and delivery."""
    history = ConversationHistory(system_prompt="sys")
    memory = FakeMemoryRuntime()
    personalization = RecordingPersonalization()
    llm = ChunkedStreamingLLM(["我知道你的感受。", "先慢慢休息一下吧。"])
    listener = ScriptedListener(
        ScriptedRecognizer({"我好累": "我好累"}), _utterance("我好累"), None
    )
    pipeline = _pipeline(
        tmp_path,
        llm=llm,
        tts=CountingTTS(),
        listener=listener,
        history=history,
        monkeypatch=monkeypatch,
        memory=memory,
        stream_agent_response=True,
        barge_in_enabled=True,
        barge_in_confirm_ms=0,
        executor_kwargs={"personalization_provider": personalization},
    )

    result = asyncio.run(pipeline.run_turn(asyncio.Event()))

    assert result is not None
    assert history.turns == [
        {"role": "user", "content": "我好累"},
        {"role": "assistant", "content": result.agent.text},
    ]
    assert memory.turns == [("我好累", result.agent.text)]
    assert personalization.delivered == [1]
    assert personalization.abandoned == []


# ==========================================================================
# B. Barge-in during streaming
# ==========================================================================


def _barge_in_scenario(tmp_path, monkeypatch, **overrides):
    """Three scripted clauses; barge-in fires while the second is pending."""
    gate = asyncio.Event()
    released = asyncio.Event()
    audio_ready = asyncio.Event()
    llm = ChunkedStreamingLLM(
        ["好的，我知道了。", "我可以幫你。", "處理這件事情。"],
        gate_after=1,
        gate=gate,
        released=released,
        later_chunks=["我在聽，你接著說。"],
    )
    tts = CountingTTS(ready=audio_ready, ready_on="好的，我知道了。")
    recognizer = ScriptedRecognizer(
        {"原句": "明天早上八點提醒我吃藥", "插話": "等等，我想改一下"}
    )
    listener = ScriptedListener(
        recognizer, _utterance("原句"), _utterance("插話"), cue=audio_ready
    )
    history = ConversationHistory(system_prompt="sys")
    memory = FakeMemoryRuntime()
    personalization = RecordingPersonalization()
    pipeline = _pipeline(
        tmp_path,
        llm=llm,
        tts=tts,
        listener=listener,
        history=history,
        monkeypatch=monkeypatch,
        memory=memory,
        stream_agent_response=True,
        barge_in_enabled=True,
        barge_in_confirm_ms=0,
        executor_kwargs={"personalization_provider": personalization},
        **overrides,
    )
    return pipeline, llm, tts, listener, history, memory, personalization, gate


def test_barge_in_during_streaming_cancels_generation_and_playback(
    tmp_path, monkeypatch
):
    """6-11: stream stops, queue drains, playback stops, nothing new plays."""

    async def scenario():
        (
            pipeline,
            llm,
            tts,
            listener,
            history,
            memory,
            personalization,
            gate,
        ) = _barge_in_scenario(tmp_path, monkeypatch)
        result = await pipeline.run_turn(asyncio.Event())
        # Releasing the gate afterwards proves the generator is already gone:
        # no further clause may be emitted or spoken.
        gate.set()
        await asyncio.sleep(0)
        return result, pipeline, llm, tts, history, memory, personalization

    (
        result,
        pipeline,
        llm,
        tts,
        history,
        memory,
        personalization,
    ) = asyncio.run(scenario())

    assert result is not None
    assert result.final_text == "等等，我想改一下"
    assert result.barge_in_count == 1
    # 6: generation was cancelled, not merely ignored.
    assert llm.cancelled is True
    assert llm.closed is True
    # The third clause never left the model on the interrupted turn.
    assert llm.streams[0] == ["好的，我知道了。"]
    assert "處理這件事情。" not in llm.streams[0]
    # 8-9: the clause that was gated never reached TTS.
    assert "我可以幫你。" not in tts.spoken
    # 10-11: the interrupted turn's player was stopped and its queue cleared.
    interrupted_player = TrackingPlayer.instances[0]
    assert interrupted_player.stop_count >= 1
    assert interrupted_player.parts == []


def test_interrupted_streaming_turn_never_commits_history_memory_or_delivery(
    tmp_path, monkeypatch
):
    """12-14: only the delivered follow-up turn is committed."""

    async def scenario():
        (
            pipeline,
            llm,
            tts,
            listener,
            history,
            memory,
            personalization,
            gate,
        ) = _barge_in_scenario(tmp_path, monkeypatch)
        result = await pipeline.run_turn(asyncio.Event())
        gate.set()
        return result, history, memory, personalization

    result, history, memory, personalization = asyncio.run(scenario())

    assert result is not None
    # 15: the interruption became the next user turn.
    assert result.final_text == "等等，我想改一下"
    # 12-13: the abandoned reply is absent from both commit paths; only the
    # delivered second turn is present.
    assert [turn["content"] for turn in history.turns if turn["role"] == "user"] == [
        "等等，我想改一下"
    ]
    # Nothing from the interrupted reply reached history; only the follow-up
    # turn's own wording is there.
    assert all("處理這件事情" not in turn["content"] for turn in history.turns)
    assert history.turns[-1]["content"] == "我在聽，你接著說。"
    assert memory.turns == [("等等，我想改一下", result.agent.text)]
    # 14: the interrupted selection was abandoned, the delivered one was not.
    assert personalization.abandoned == [1]
    assert personalization.delivered == [2]


def test_cancelled_turn_discards_a_render_that_finishes_after_the_barge_in(
    tmp_path, monkeypatch
):
    """9 (explicit): an MLX render cannot be stopped, so its output is dropped."""

    async def scenario():
        gate = asyncio.Event()
        audio_ready = asyncio.Event()
        turn = VoiceTurnCancellation(1)
        tts = CountingTTS(
            ready=audio_ready, ready_on="第一句。", block_on="第二句。", gate=gate
        )
        monkeypatch.setattr(
            "app.tts.kokoro_streaming.AudioStreamPlayer", TrackingPlayer
        )
        TrackingPlayer.instances = []
        stream = KokoroSentenceStream(
            tts, tmp_path / "x.wav", trusted=True, cancellation=turn
        )
        stream.feed_text("第一句。第二句。")
        await audio_ready.wait()
        await turn.cancel(REASON_BARGE_IN)
        # The kernel finishes only now, well after cancellation.
        gate.set()
        await asyncio.sleep(0)
        return turn, tts

    turn, tts = asyncio.run(scenario())

    assert turn.cancelled is True
    # The player for the cancelled turn was stopped and emptied.
    assert TrackingPlayer.instances[0].parts == []


def test_sentence_buffer_is_not_flushed_when_the_turn_is_cancelled(tmp_path):
    """7: a half-finished clause must never be spoken after a barge-in."""

    async def scenario():
        turn = VoiceTurnCancellation(1)
        tts = CountingTTS()
        stream = KokoroSentenceStream(
            tts, tmp_path / "x.wav", trusted=True, cancellation=turn
        )
        stream.feed_text("這是一段還沒講完的")  # no boundary yet
        assert stream.chunker.pending_text == "這是一段還沒講完的"
        await turn.cancel(REASON_BARGE_IN)
        stream.feed_text("後面不該被唸出來。")
        await stream.abort()
        return tts

    tts = asyncio.run(scenario())

    assert tts.spoken == []


# ==========================================================================
# C. Tool transaction boundary
# ==========================================================================


def test_committed_reminder_survives_a_barge_in(tmp_path, monkeypatch):
    """16: cancelling a voice turn is not a tool transaction rollback."""

    async def scenario():
        audio_ready = asyncio.Event()
        tool_calls: list[str] = []

        async def set_reminder(text):
            tool_calls.append(text)
            return ToolResult(
                tool="set_reminder",
                success=True,
                message="提醒已建立",
                data={"reminder_id": 9},
            )

        class SequentialLLM(LLMProvider):
            def __init__(self):
                self.count = 0

            async def generate(self, messages):
                self.count += 1
                text = (
                    "好的，我已經幫你設定。這一段不應該播完。"
                    if self.count == 1
                    else "我在聽，你接著說。"
                )
                return LLMReply(text, "fake-groq", 12.0)

        gate = asyncio.Event()
        tts = CountingTTS(
            ready=audio_ready,
            ready_on="好的，我已經幫你設定。",
            block_on="這一段不應該播完。",
            gate=gate,
        )
        recognizer = ScriptedRecognizer(
            {"原句": "明天早上八點提醒我吃藥", "插話": "等等，我想改一下"}
        )
        listener = ScriptedListener(
            recognizer, _utterance("原句"), _utterance("插話"), cue=audio_ready
        )
        history = ConversationHistory(system_prompt="sys")
        pipeline = _pipeline(
            tmp_path,
            llm=SequentialLLM(),
            tts=tts,
            listener=listener,
            history=history,
            monkeypatch=monkeypatch,
            planner=lambda text: (
                _action_plan(text) if "提醒" in text else _chat_plan(text)
            ),
            barge_in_enabled=True,
            barge_in_confirm_ms=0,
            executor_kwargs={"tools": {"set_reminder": set_reminder}},
        )
        interrupted = []
        result = await pipeline.run_turn(
            asyncio.Event(),
            on_barge_in=lambda agent, utterance: interrupted.append(agent),
        )
        gate.set()
        return result, tool_calls, interrupted

    result, tool_calls, interrupted = asyncio.run(scenario())

    assert result is not None
    assert tool_calls == ["明天早上八點提醒我吃藥"]
    # The reminder stays committed and is reported to the next turn.
    assert interrupted[0].tool_result.success is True
    assert interrupted[0].tool_result.data == {"reminder_id": 9}


# ==========================================================================
# D. Races and idempotency
# ==========================================================================


def test_barge_in_landing_exactly_at_stream_end_is_safe(tmp_path, monkeypatch):
    """17: EOS and cancellation in the same scheduler pass."""

    async def scenario():
        turn = VoiceTurnCancellation(1)
        llm = ChunkedStreamingLLM(["一句話。"])
        history = ConversationHistory(system_prompt="sys")
        executor = AgentExecutor(llm=llm, conversation_history=history)
        chunks: list[str] = []
        task = asyncio.create_task(
            executor.execute(
                "你好",
                _chat_plan("你好"),
                on_text_chunk=chunks.append,
                should_stop=lambda: turn.cancelled,
            )
        )
        turn.register_task(task)
        await asyncio.sleep(0)
        await turn.cancel(REASON_BARGE_IN)
        return turn, llm, task

    turn, llm, task = asyncio.run(scenario())

    assert turn.state == CANCELLED
    assert task.done()
    # Whether it finished or was cancelled, the generator was closed.
    assert llm.closed is True


def test_duplicate_and_concurrent_cancel_is_idempotent():
    """21: only one teardown runs; every caller still sees a finished turn."""

    async def scenario():
        turn = VoiceTurnCancellation(1)
        calls: list[str] = []

        async def closer():
            calls.append("closed")
            await asyncio.sleep(0)

        turn.register_closer("thing", closer)
        first, second, third = await asyncio.gather(
            turn.cancel(REASON_BARGE_IN),
            turn.cancel(REASON_SHUTDOWN),
            turn.cancel(REASON_ERROR),
        )
        fourth = await turn.cancel(REASON_SHUTDOWN)
        return turn, calls, (first, second, third, fourth)

    turn, calls, results = asyncio.run(scenario())

    assert calls == ["closed"]
    assert sum(results) == 1
    assert turn.reason == REASON_BARGE_IN
    assert turn.state == CANCELLED


def test_duplicate_stream_abort_and_player_stop_are_safe(tmp_path, monkeypatch):
    """22: repeated teardown of the audio path never raises."""

    async def scenario():
        monkeypatch.setattr(
            "app.tts.kokoro_streaming.AudioStreamPlayer", TrackingPlayer
        )
        TrackingPlayer.instances = []
        turn = VoiceTurnCancellation(1)
        stream = KokoroSentenceStream(
            CountingTTS(), tmp_path / "x.wav", trusted=True, cancellation=turn
        )
        await stream.abort()
        await stream.abort()
        await turn.cancel(REASON_BARGE_IN)
        await turn.cancel(REASON_BARGE_IN)

    asyncio.run(scenario())


def test_a_failing_closer_does_not_abort_the_rest_of_the_teardown():
    """27: cleanup completes even when one step fails."""

    async def scenario():
        turn = VoiceTurnCancellation(1)
        done: list[str] = []

        def boom():
            raise RuntimeError("device already gone")

        turn.register_closer("broken", boom)
        turn.register_closer("good", lambda: done.append("good"))
        await turn.cancel(REASON_ERROR)
        return turn, done

    turn, done = asyncio.run(scenario())

    assert done == ["good"]
    assert turn.state == CANCELLED


def test_shutdown_during_playback_cancels_the_turn(tmp_path, monkeypatch):
    """20: stop_event wins the race and tears the turn down."""

    async def scenario():
        stop_event = asyncio.Event()
        audio_ready = asyncio.Event()
        gate = asyncio.Event()
        tts = CountingTTS(
            ready=audio_ready, ready_on="第一句。", block_on="第二句。", gate=gate
        )
        recognizer = ScriptedRecognizer({"原句": "你好"})
        listener = ScriptedListener(recognizer, _utterance("原句"), None)
        history = ConversationHistory(system_prompt="sys")

        class TwoClauseLLM(LLMProvider):
            async def generate(self, messages):
                return LLMReply("第一句。第二句。", "fake-groq", 12.0)

        pipeline = _pipeline(
            tmp_path,
            llm=TwoClauseLLM(),
            tts=tts,
            listener=listener,
            history=history,
            monkeypatch=monkeypatch,
            barge_in_enabled=True,
            barge_in_confirm_ms=0,
        )
        turn_task = asyncio.create_task(pipeline.run_turn(stop_event))
        await audio_ready.wait()
        stop_event.set()
        result = await turn_task
        gate.set()
        return result, pipeline, history

    result, pipeline, history = asyncio.run(scenario())

    assert result is None
    assert pipeline.last_turn.reason == REASON_SHUTDOWN
    assert pipeline.last_turn.state == CANCELLED
    assert history.turns == []


def test_short_speech_below_the_confirmation_window_does_not_interrupt(
    tmp_path, monkeypatch
):
    """28: a 180 ms confirmation window still gates false triggers."""

    async def scenario():
        audio_ready = asyncio.Event()
        tts = CountingTTS(ready=audio_ready, ready_on="第一句。")
        recognizer = ScriptedRecognizer({"原句": "你好", "插話": "嗯"})
        listener = ScriptedListener(
            recognizer,
            _utterance("原句"),
            _utterance("插話"),
            cue=audio_ready,
            speech_ms=1.0,
        )
        history = ConversationHistory(system_prompt="sys")

        class ShortLLM(LLMProvider):
            async def generate(self, messages):
                return LLMReply("第一句。第二句。", "fake-groq", 12.0)

        pipeline = _pipeline(
            tmp_path,
            llm=ShortLLM(),
            tts=tts,
            listener=listener,
            history=history,
            monkeypatch=monkeypatch,
            barge_in_enabled=True,
            # Far longer than the 1 ms of speech the listener produces.
            barge_in_confirm_ms=5_000,
        )
        return await pipeline.run_turn(asyncio.Event()), pipeline, history

    result, pipeline, history = asyncio.run(scenario())

    # The turn completed normally: the brief sound was not an interruption.
    assert result is not None
    assert result.barge_in_count == 0
    assert pipeline.last_turn.state == COMPLETED
    assert len(history.turns) == 2


# ==========================================================================
# E. Failure handling
# ==========================================================================


def test_llm_stream_exception_cancels_the_turn_and_abandons_the_strategy(
    tmp_path, monkeypatch
):
    """24: a streaming failure still tears down cleanly."""

    class ExplodingLLM(StreamingLLMProvider):
        def __init__(self):
            self.closed = False

        async def generate(self, messages):
            raise AssertionError("must not be called")

        def stream_generate(self, messages):
            async def chunks():
                try:
                    yield LLMChunk(
                        text="第一句。",
                        model="boom",
                        sequence=0,
                        is_final=False,
                        processing_ms=1.0,
                    )
                    raise RuntimeError("stream died")
                finally:
                    self.closed = True

            return chunks()

    async def scenario():
        personalization = RecordingPersonalization()
        llm = ExplodingLLM()
        listener = ScriptedListener(
            ScriptedRecognizer({"你好": "你好"}), _utterance("你好"), None
        )
        history = ConversationHistory(system_prompt="sys")
        pipeline = _pipeline(
            tmp_path,
            llm=llm,
            tts=CountingTTS(),
            listener=listener,
            history=history,
            monkeypatch=monkeypatch,
            stream_agent_response=True,
            barge_in_enabled=True,
            barge_in_confirm_ms=0,
            executor_kwargs={"personalization_provider": personalization},
        )
        with pytest.raises(RuntimeError, match="stream died"):
            await pipeline.run_turn(asyncio.Event())
        return pipeline, llm, personalization, history

    pipeline, llm, personalization, history = asyncio.run(scenario())

    assert llm.closed is True
    assert pipeline.last_turn.state == CANCELLED
    assert pipeline.last_turn.reason == REASON_ERROR
    assert personalization.abandoned == [1]
    assert history.turns == []


def test_tts_exception_cancels_the_turn_without_committing(tmp_path, monkeypatch):
    """25: a synthesis failure leaves no half-committed turn."""

    class ExplodingTTS(CountingTTS):
        async def render_audio(self, text):
            raise RuntimeError("kokoro failed")

    async def scenario():
        listener = ScriptedListener(
            ScriptedRecognizer({"你好": "你好"}), _utterance("你好"), None
        )
        history = ConversationHistory(system_prompt="sys")
        memory = FakeMemoryRuntime()

        class PlainLLM(LLMProvider):
            async def generate(self, messages):
                return LLMReply("第一句。", "fake-groq", 12.0)

        pipeline = _pipeline(
            tmp_path,
            llm=PlainLLM(),
            tts=ExplodingTTS(),
            listener=listener,
            history=history,
            monkeypatch=monkeypatch,
            memory=memory,
            barge_in_enabled=True,
            barge_in_confirm_ms=0,
        )
        with pytest.raises(RuntimeError, match="kokoro failed"):
            await pipeline.run_turn(asyncio.Event())
        return history, memory

    history, memory = asyncio.run(scenario())

    assert history.turns == []
    assert memory.turns == []


# ==========================================================================
# F. Instrumentation and task hygiene
# ==========================================================================


def test_turn_records_its_timeline_and_latency_summary():
    turn = VoiceTurnCancellation(7)
    base = time.perf_counter()
    turn.mark_at("speech_end", base)
    turn.mark_at("first_llm_token", base + 0.2)
    turn.mark_at("first_audio_playback", base + 0.5)
    turn.mark_at("user_speech_start", base + 1.0)
    turn.mark_at("barge_in_confirmed", base + 1.18)
    turn.mark_at("playback_stopped", base + 1.19)

    summary = latency_summary(turn)

    assert summary["speech_end_to_first_llm_token_ms"] == pytest.approx(200, abs=1)
    assert summary["speech_end_to_first_audio_ms"] == pytest.approx(500, abs=1)
    assert summary["user_speech_start_to_barge_in_confirmed_ms"] == pytest.approx(
        180, abs=1
    )
    assert summary["barge_in_confirmed_to_playback_stopped_ms"] == pytest.approx(
        10, abs=1
    )
    assert summary["user_speech_start_to_playback_stopped_ms"] == pytest.approx(
        190, abs=1
    )
    # A mark that was never taken stays None rather than being invented.
    assert summary["first_sentence_ready_ms"] is None


def test_unknown_timeline_mark_is_rejected():
    turn = VoiceTurnCancellation(1)
    with pytest.raises(ValueError, match="Unknown timeline mark"):
        turn.mark("not_a_real_mark")


def test_a_cancelled_turn_never_reports_completed():
    async def scenario():
        turn = VoiceTurnCancellation(1)
        await turn.cancel(REASON_BARGE_IN)
        turn.complete()
        turn.set_state(PLAYING)
        return turn

    turn = asyncio.run(scenario())

    assert turn.state == CANCELLED


def test_barge_in_turn_leaves_no_pending_tasks_or_warnings(tmp_path, monkeypatch):
    """14 (success criterion): no dangling tasks and no un-retrieved exceptions."""

    async def scenario():
        (
            pipeline,
            llm,
            tts,
            listener,
            history,
            memory,
            personalization,
            gate,
        ) = _barge_in_scenario(tmp_path, monkeypatch)
        await pipeline.run_turn(asyncio.Event())
        gate.set()
        await asyncio.sleep(0)
        return [
            task
            for task in asyncio.all_tasks()
            if task is not asyncio.current_task() and not task.done()
        ]

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        leftover = asyncio.run(scenario())
        gc.collect()

    assert leftover == []
    destroyed = [
        item
        for item in caught
        if "was destroyed but it is pending" in str(item.message)
        or "coroutine" in str(item.message)
        and "never awaited" in str(item.message)
    ]
    assert destroyed == []


# ==========================================================================
# G. Deterministic integration scenario (spec section 17)
# ==========================================================================


def _three_chunk_scenario(tmp_path, monkeypatch, *, interrupt: bool):
    """「好的，」/「我可以幫你」/「處理這件事情。」 with an optional barge-in on #2."""
    gate = asyncio.Event()
    released = asyncio.Event()
    audio_ready = asyncio.Event()
    llm = ChunkedStreamingLLM(
        ["好的，我知道了。", "我可以幫你。", "處理這件事情。"],
        gate_after=1,
        gate=gate,
        released=released,
        later_chunks=["我在聽，你接著說。"],
    )
    tts = CountingTTS(ready=audio_ready, ready_on="好的，我知道了。")
    recognizer = ScriptedRecognizer({"原句": "你可以幫我嗎", "插話": "等一下"})
    listener = ScriptedListener(
        recognizer,
        _utterance("原句"),
        _utterance("插話") if interrupt else None,
        cue=audio_ready,
    )
    history = ConversationHistory(system_prompt="sys")
    memory = FakeMemoryRuntime()
    pipeline = _pipeline(
        tmp_path,
        llm=llm,
        tts=tts,
        listener=listener,
        history=history,
        monkeypatch=monkeypatch,
        memory=memory,
        stream_agent_response=True,
        barge_in_enabled=True,
        barge_in_confirm_ms=0,
    )
    return pipeline, llm, tts, history, memory, gate, released, audio_ready


def test_integration_barge_in_on_the_second_chunk_stops_everything_after_it(
    tmp_path, monkeypatch
):
    async def scenario():
        (
            pipeline,
            llm,
            tts,
            history,
            memory,
            gate,
            released,
            audio_ready,
        ) = _three_chunk_scenario(tmp_path, monkeypatch, interrupt=True)
        result = await pipeline.run_turn(asyncio.Event())
        # The gate is only released once the turn is over: if anything were
        # still consuming the stream, chunks 2 and 3 would appear below.
        gate.set()
        await asyncio.sleep(0)
        return result, llm, tts, history, memory, pipeline

    result, llm, tts, history, memory, pipeline = asyncio.run(scenario())

    # The first clause was allowed to reach the speaker.
    assert tts.spoken[0] == "好的，我知道了。"
    # Chunks 2 and 3 never left the model on the interrupted stream...
    assert llm.streams[0] == ["好的，我知道了。"]
    # ...and never reached synthesis.
    assert "我可以幫你。" not in tts.spoken
    assert "處理這件事情。" not in tts.spoken
    # The interrupted turn's player was stopped and its queue cleared.
    assert TrackingPlayer.instances[0].stop_count >= 1
    assert TrackingPlayer.instances[0].parts == []
    # Nothing from the abandoned reply was committed.
    assert all("處理這件事情" not in turn["content"] for turn in history.turns)
    assert memory.turns == [("等一下", "我在聽，你接著說。")]
    # The interruption became the next turn.
    assert result is not None
    assert result.final_text == "等一下"
    assert result.barge_in_count == 1


def test_integration_control_without_barge_in_delivers_all_three_chunks(
    tmp_path, monkeypatch
):
    """Same script, no interruption: the full reply is spoken and committed."""

    async def scenario():
        (
            pipeline,
            llm,
            tts,
            history,
            memory,
            gate,
            released,
            audio_ready,
        ) = _three_chunk_scenario(tmp_path, monkeypatch, interrupt=False)
        # No barge-in, so the stream is released as soon as it reaches the gate.
        async def release():
            await released.wait()
            gate.set()

        releaser = asyncio.create_task(release())
        result = await pipeline.run_turn(asyncio.Event())
        await releaser
        return result, llm, tts, history, memory, pipeline

    result, llm, tts, history, memory, pipeline = asyncio.run(scenario())

    assert result is not None
    assert result.barge_in_count == 0
    assert result.agent.text == "好的，我知道了。我可以幫你。處理這件事情。"
    assert tts.spoken == ["好的，我知道了。", "我可以幫你。", "處理這件事情。"]
    assert history.turns == [
        {"role": "user", "content": "你可以幫我嗎"},
        {"role": "assistant", "content": "好的，我知道了。我可以幫你。處理這件事情。"},
    ]
    assert memory.turns == [
        ("你可以幫我嗎", "好的，我知道了。我可以幫你。處理這件事情。")
    ]
    assert pipeline.last_turn.state == COMPLETED


# ==========================================================================
# H. Instrumentation boundaries
# ==========================================================================


def test_final_stt_mark_excludes_the_planner(tmp_path, monkeypatch):
    """Regression: `final_stt_done` used to be stamped after Safety/Router/Decision.

    On real hardware that folded three Groq round trips into "Final STT" and
    reported ~3.1 s for a step that takes well under one second.
    """
    planner_seconds = 0.25

    def slow_planner(text):
        time.sleep(planner_seconds)
        return _chat_plan(text)

    history = ConversationHistory(system_prompt="sys")
    listener = ScriptedListener(
        ScriptedRecognizer({"你好": "你好"}), _utterance("你好"), None
    )
    pipeline = _pipeline(
        tmp_path,
        llm=ChunkedStreamingLLM(["好的。"]),
        tts=CountingTTS(),
        listener=listener,
        history=history,
        monkeypatch=monkeypatch,
        planner=slow_planner,
        stream_agent_response=True,
        barge_in_enabled=True,
        barge_in_confirm_ms=0,
    )

    result = asyncio.run(pipeline.run_turn(asyncio.Event()))

    assert result is not None
    turn = pipeline.last_turn
    stt_ms = turn.elapsed_ms("speech_end", "final_stt_done")
    plan_ms = turn.elapsed_ms("final_stt_done", "plan_ready")
    assert stt_ms is not None and plan_ms is not None
    # The planner's time lands in its own interval, not in STT.
    assert plan_ms >= planner_seconds * 1000 * 0.9
    assert stt_ms < planner_seconds * 1000
    # And the marks are in causal order.
    timeline = turn.timeline
    assert (
        timeline["speech_end"]
        <= timeline["final_stt_done"]
        <= timeline["plan_ready"]
        <= timeline["first_llm_token"]
    )
