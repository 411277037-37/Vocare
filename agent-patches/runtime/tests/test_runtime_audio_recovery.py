"""Offline regressions for audio observers, failed monitors and teardown."""

import asyncio
from types import SimpleNamespace

import numpy as np
import pytest

from app.audio.stream_player import AudioPlaybackError, AudioStreamPlayer
from app.conversation.agent_voice_pipeline import AgentVoicePipeline
from app.conversation.hybrid_listener import HybridMicrophoneListener
from app.conversation.turn_cancellation import REASON_ERROR, VoiceTurnCancellation
from app.llm.provider import ConversationHistory, LLMReply
from app.tts.kokoro_streaming import KokoroSentenceStream
from tests.test_kokoro_streaming import FakeKokoro, FakePlayer
from tests.test_voice_turn_cancellation import (
    ChunkedStreamingLLM, CountingTTS, FakeMemoryRuntime, RecordingPersonalization,
    ScriptedListener, ScriptedRecognizer, _pipeline, _utterance,
)


def _pump(player, frames=8):
    output = np.full((frames, 1), -1.0, dtype=np.float32)
    player._callback(output, frames, None, None)
    return output[:, 0]


def test_first_output_observer_can_read_player_without_deadlocking():
    player = AudioStreamPlayer(24_000, prebuffer_ms=0)
    observed = []

    def observer(stamp):
        # Probe the lock before reading so a regression fails without hanging
        # pytest's audio callback forever.
        lock_free = player._lock.acquire(blocking=False)
        if lock_free:
            player._lock.release()
            observed.append((stamp, player.first_output_at, player.played_samples))

    player.set_first_output_callback(observer)
    player.write(np.ones(8, dtype=np.float32))
    player.mark_source_finished()
    try:
        assert np.array_equal(_pump(player), np.ones(8))
        assert observed == [(player.first_output_at, player.first_output_at, 8)]
        assert player.wait_until_drained(timeout=0) is True
    finally:
        player.stop()


def test_first_output_observer_failure_does_not_break_audio_or_drain():
    player = AudioStreamPlayer(24_000, prebuffer_ms=0)
    calls = []

    def observer(stamp):
        calls.append(stamp)
        raise BrokenPipeError("diagnostic observer disconnected")

    player.set_first_output_callback(observer)
    player.write(np.ones(8, dtype=np.float32))
    player.mark_source_finished()
    try:
        assert np.array_equal(_pump(player), np.ones(8))
        assert player.played_samples == 8
        assert player.wait_until_drained(timeout=0) is True
        _pump(player)
        assert len(calls) == 1
    finally:
        player.stop()


def test_stopped_player_rejects_late_producer_audio():
    player = AudioStreamPlayer(24_000)
    player.stop()
    with pytest.raises(AudioPlaybackError, match="stopped"):
        player.write(np.ones(8, dtype=np.float32))
    assert player.buffered_samples == 0


def test_player_owns_queued_samples_even_if_producer_reuses_buffer():
    player = AudioStreamPlayer(24_000, prebuffer_ms=0)
    audio = np.ones(8, dtype=np.float32)
    player.write(audio)
    audio[:] = 0
    try:
        assert np.array_equal(_pump(player), np.ones(8))
    finally:
        player.stop()


def test_callback_after_stop_is_silent_without_new_underruns():
    player = AudioStreamPlayer(24_000, prebuffer_ms=0)
    player.stop()
    assert np.array_equal(_pump(player), np.zeros(8))
    assert player.underrun_count == 0
    assert player.first_output_at is None


def test_aborted_player_drain_is_not_successful_delivery():
    player = AudioStreamPlayer(24_000, prebuffer_ms=0)
    player.write(np.ones(16, dtype=np.float32))
    _pump(player)
    player.mark_source_finished()
    player.stop()
    assert player.played_samples == 8
    assert player.wait_until_drained(timeout=0) is False


def test_stop_during_device_open_cannot_leak_a_started_stream():
    streams = []

    class Device:
        def start(self):
            player.stop()

        def abort(self):
            self.aborted = True

        def close(self):
            self.closed = True

    def factory(**_kwargs):
        stream = Device()
        streams.append(stream)
        return stream

    player = AudioStreamPlayer(24_000, stream_factory=factory)
    with pytest.raises(AudioPlaybackError, match="stopped"):
        player.start()
    assert player.started is False
    assert streams[0].aborted and streams[0].closed


def test_drain_timeout_cannot_publish_successful_kokoro_response(tmp_path):
    instances = []

    class TimedOutPlayer(FakePlayer):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.stopped = False
            instances.append(self)

        def wait_until_drained(self):
            return False

        def stop(self):
            self.stopped = True

    async def scenario():
        output = tmp_path / "not_delivered.wav"
        stream = KokoroSentenceStream(
            FakeKokoro(), output, trusted=True, player_factory=TimedOutPlayer,
        )
        stream.feed_text("尚未播放完畢。")
        with pytest.raises(AudioPlaybackError, match="drain"):
            await stream.finish()
        assert not output.exists()
        assert not output.with_name(f".{output.name}.partial").exists()

    asyncio.run(scenario())
    assert instances[0].stopped is True


def test_cancelling_teardown_waiter_does_not_abandon_resource_closers():
    async def scenario():
        started, release = asyncio.Event(), asyncio.Event()
        closed = []
        turn = VoiceTurnCancellation(1)

        async def slow_close():
            started.set()
            await release.wait()
            closed.append("slow")

        turn.register_closer("slow", slow_close)
        turn.register_closer("next", lambda: closed.append("next"))
        waiter = asyncio.create_task(turn.cancel(REASON_ERROR))
        await started.wait()
        waiter.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await waiter
        finally:
            release.set()
            await asyncio.wait_for(turn.cancel(REASON_ERROR), 1)
        assert closed == ["slow", "next"]

    asyncio.run(scenario())


def test_registered_producer_can_request_cancel_without_awaiting_itself():
    async def scenario():
        turn = VoiceTurnCancellation(1)
        closed = []
        turn.register_closer("resource", lambda: closed.append(True))

        async def producer():
            turn.register_task(asyncio.current_task())
            return await turn.cancel(REASON_ERROR)

        assert await asyncio.wait_for(producer(), 1) is True
        assert closed == [True]

    asyncio.run(scenario())


def test_cancelled_producer_cleanup_cannot_wait_on_its_own_teardown():
    async def scenario():
        turn = VoiceTurnCancellation(1)
        started = asyncio.Event()
        closed = []

        async def producer():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                await turn.cancel(REASON_ERROR)

        task = asyncio.create_task(producer())
        turn.register_task(task)
        turn.register_closer("resource", lambda: closed.append(True))
        await started.wait()
        waiter = asyncio.create_task(turn.cancel(REASON_ERROR))
        done, _ = await asyncio.wait({waiter}, timeout=0.5)
        if not done:
            # Break a regressed dependency cycle so the test can report the
            # deadlock instead of hanging asyncio.run's shutdown as well.
            task.cancel()
        await asyncio.wait_for(asyncio.gather(waiter, task, return_exceptions=True), 1)
        assert done, "producer cleanup and turn teardown waited on each other"
        assert closed == [True]

    asyncio.run(scenario())


@pytest.mark.parametrize("monitor_outcome", ["error", "unexpected_end"])
def test_failed_barge_in_monitor_stops_turn_without_waiting_for_speech(
    tmp_path, monitor_outcome,
):
    async def scenario():
        class Listener:
            stopped = False

            async def listen(self, *_args, **_kwargs):
                if monitor_outcome == "error":
                    raise RuntimeError("microphone disconnected")
                return None

            def stop(self):
                self.stopped = True

        listener = Listener()
        pipeline = AgentVoicePipeline(
            listener=listener, executor=SimpleNamespace(), tts=SimpleNamespace(),
            history=ConversationHistory(system_prompt="test"), output_dir=tmp_path,
        )
        turn = VoiceTurnCancellation(1)
        speech = asyncio.create_task(asyncio.Event().wait())
        turn.register_task(speech)
        with pytest.raises(RuntimeError, match="microphone|monitor"):
            await asyncio.wait_for(
                pipeline._play_interruptibly(
                    SimpleNamespace(), asyncio.Event(), turn=turn, speech_task=speech,
                ),
                0.5,
            )
        assert speech.done()
        assert turn.cancelled
        assert listener.stopped

    asyncio.run(scenario())


@pytest.mark.parametrize("failed_resource", ["memory", "listener", "llm", "tts"])
def test_pipeline_close_attempts_all_resources_and_reports_first_failure(
    tmp_path, failed_resource,
):
    calls = []

    def close_sync(name):
        calls.append(name)
        if name == failed_resource:
            raise RuntimeError(f"{name} close failed")

    async def close_async(name):
        close_sync(name)

    pipeline = AgentVoicePipeline(
        listener=SimpleNamespace(close=lambda: close_async("listener")),
        executor=SimpleNamespace(llm=SimpleNamespace(close=lambda: close_async("llm"))),
        tts=SimpleNamespace(close=lambda: close_sync("tts")),
        memory=SimpleNamespace(shutdown=lambda: close_async("memory")),
        history=ConversationHistory(system_prompt="test"), output_dir=tmp_path,
    )
    with pytest.raises(RuntimeError, match=f"{failed_resource} close failed"):
        asyncio.run(pipeline.close())
    assert calls == ["memory", "listener", "llm", "tts"]


@pytest.mark.parametrize("failed_resource", ["input", "recognizer", "recorder"])
def test_listener_close_releases_recorder_even_when_an_earlier_step_fails(failed_resource):
    calls = []

    def close_sync(name):
        calls.append(name)
        if name == failed_resource:
            raise RuntimeError(f"{name} close failed")

    async def close_recognizer():
        close_sync("recognizer")

    listener = HybridMicrophoneListener(
        recognizer=SimpleNamespace(close=close_recognizer),
        recorder=SimpleNamespace(
            abort=lambda: close_sync("input"), close=lambda: close_sync("recorder"),
        ),
        segmenter=SimpleNamespace(),
    )
    listener._started = True
    with pytest.raises(RuntimeError, match=f"{failed_resource} close failed"):
        asyncio.run(listener.close())
    assert calls == ["input", "recognizer", "recorder"]
    assert listener._started is False


@pytest.mark.parametrize("stream_response", [False, True])
def test_monitor_failure_cannot_commit_history_memory_or_personalization(
    tmp_path, monkeypatch, stream_response,
):
    async def scenario():
        rendering = asyncio.Event()

        class BrokenMonitor(ScriptedListener):
            async def listen(self, *args, **kwargs):
                if self.listen_count:
                    await rendering.wait()
                    raise RuntimeError("microphone disconnected")
                return await super().listen(*args, **kwargs)

        class LLM(ChunkedStreamingLLM):
            async def generate(self, messages):
                return LLMReply("您好。", "fake", 1.0)

        history = ConversationHistory(system_prompt="test")
        memory = FakeMemoryRuntime()
        personalization = RecordingPersonalization()
        listener = BrokenMonitor(
            ScriptedRecognizer({"你好": "你好"}), _utterance("你好"), None,
        )
        pipeline = _pipeline(
            tmp_path, llm=LLM(["您好。"]),
            tts=CountingTTS(ready=rendering, block_on="您好。", gate=asyncio.Event()),
            listener=listener, history=history, memory=memory, monkeypatch=monkeypatch,
            barge_in_enabled=True, stream_agent_response=stream_response,
            executor_kwargs={"personalization_provider": personalization},
        )
        with pytest.raises(RuntimeError, match="microphone disconnected"):
            await asyncio.wait_for(pipeline.run_turn(asyncio.Event()), 1)
        assert history.turns == []
        assert memory.turns == []
        assert personalization.delivered == []
        assert personalization.abandoned == [1]
        assert pipeline.last_turn.cancelled
        assert pipeline.turns == []
        assert not [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]

    asyncio.run(scenario())
