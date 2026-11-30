"""Scripted buffers/VAD events, not hardware or speech recognition accuracy."""
import asyncio

import numpy as np
import pytest

import app.conversation.hybrid_listener as module
from app.conversation.hybrid_listener import HybridMicrophoneListener
from app.stt.vad import SpeechEvent, SpeechSegmenter, VADUnavailableError


class SnapshotRecorder:
    reached_limit = False

    def __init__(self):
        # Distinct leading/first/continuation samples expose clipped pre-roll
        # or lost speech. These are markers, not fake "recognised" speech.
        self.audio = np.zeros(56_000, dtype=np.float32)
        self.audio[:3_200] = 0.01
        self.audio[3_200:12_800] = 0.1
        self.audio[27_200:33_600] = 0.2
        self.end = 0
        self.released = []

    def start(self):
        pass

    def snapshot(self):
        self.end = min(self.end + 3_200, len(self.audio))
        return self.audio[:self.end].copy()

    def release(self, count):
        self.released.append(count)


class PauseSegmenter:
    threshold = 0.5
    speech_pad_ms = 300.0
    silence_duration_ms = 700.0

    def __init__(self, silence_duration_ms=700.0):
        self.silence_duration_ms = silence_duration_ms
        self.reset()

    def clone_with_silence_duration(self, duration):
        return PauseSegmenter(duration)

    def reset(self):
        self.consumed = 0
        self.started = self.ended = False
        self.is_speaking = False

    def feed(self, audio):
        self.consumed += len(audio)
        result = []
        if not self.started and self.consumed >= 6_400:
            self.started = self.is_speaking = True
            result.append(SpeechEvent("start", 0))  # includes pre-roll
        # A 900 ms pause: the ordinary 700 ms window closes the first part;
        # the dedicated longer window sees the continuation before closing.
        end = 12_800 if self.silence_duration_ms < 900 else 33_600
        decision = end + int(self.silence_duration_ms * 16)
        if self.started and not self.ended and self.consumed >= decision:
            self.ended = True
            self.is_speaking = False
            result.append(SpeechEvent("end", end + 4_800))
        return result


class RecordingRecognizer:
    partial_text = ""
    streaming_processing_ms = 0.0

    def __init__(self):
        self.parts = []

    async def reset(self):
        pass

    async def feed(self, audio):
        self.parts.append(audio.copy())

    async def flush(self, audio):
        self.parts.append(audio.copy())


def make_listener():
    recorder = SnapshotRecorder()
    recognizer = RecordingRecognizer()
    segmenter = PauseSegmenter()
    return HybridMicrophoneListener(recognizer=recognizer, recorder=recorder, segmenter=segmenter), recorder, recognizer, segmenter


def test_ordinary_listen_keeps_existing_silence_timeout(monkeypatch):
    monkeypatch.setattr(module, "VAD_POLL_SECONDS", 0.0001)
    listener, recorder, _, segmenter = make_listener()
    result = asyncio.run(listener.listen(asyncio.Event()))
    assert result.samples.size == 17_600
    assert listener.segmenter is segmenter
    assert segmenter.silence_duration_ms == 700
    assert recorder.released == [17_600]


def test_barge_pause_keeps_both_parts_and_preconfirmation_audio(monkeypatch):
    monkeypatch.setattr(module, "VAD_POLL_SECONDS", 0.0001)
    listener, recorder, recognizer, ordinary = make_listener()
    callbacks = []
    result = asyncio.run(listener.listen_for_barge_in(
        asyncio.Event(), on_speech_start=lambda: callbacks.append("start"),
        on_speech_end=lambda: callbacks.append("end")))
    assert np.array_equal(result.samples, recorder.audio[:38_400])
    assert np.all(result.samples[:3_200] == 0.01)  # confirmation never slices onset
    assert np.all(result.samples[27_200:33_600] == 0.2)
    assert callbacks == ["start", "end"]
    assert recorder.released == [38_400]
    assert listener.segmenter is ordinary
    assert ordinary.silence_duration_ms == 700
    # Prefix through the complete continuation was fed exactly once to STT.
    fed = np.concatenate(recognizer.parts)
    assert np.array_equal(fed[:33_600], recorder.audio[:33_600])


def test_barge_capture_restores_original_segmenter_after_cancel():
    async def scenario():
        listener, _, _, original = make_listener()
        stop = asyncio.Event()
        stop.set()
        assert await listener.listen_for_barge_in(stop) is None
        assert listener.segmenter is original
    asyncio.run(scenario())


def test_barge_capture_restores_original_segmenter_after_error(monkeypatch):
    async def scenario():
        listener, _, _, original = make_listener()
        async def explode(*args, **kwargs):
            raise RuntimeError("input failure")
        monkeypatch.setattr(listener, "listen", explode)
        with pytest.raises(RuntimeError, match="input failure"):
            await listener.listen_for_barge_in(asyncio.Event())
        assert listener.segmenter is original
    asyncio.run(scenario())


def test_segmenter_clone_reuses_model_and_keeps_detection_gates():
    class Iterator:
        def __init__(self, model, **kwargs):
            self.model, self.options = model, kwargs
    original = SpeechSegmenter()
    original._model = object()
    original._iterator_factory = Iterator
    original._torch = object()
    original._iterator = Iterator(original._model)
    cloned = original.clone_with_silence_duration(1100)
    assert cloned._model is original._model
    assert cloned._torch is original._torch
    assert cloned.threshold == original.threshold == 0.5
    assert cloned.speech_pad_ms == original.speech_pad_ms == 300
    assert cloned._iterator.options["min_silence_duration_ms"] == 1100
    assert original.silence_duration_ms == 700


def test_segmenter_clone_requires_loaded_model():
    with pytest.raises(VADUnavailableError, match="loaded"):
        SpeechSegmenter().clone_with_silence_duration(1100)


def test_barge_capture_restores_original_on_actual_task_cancellation(monkeypatch):
    async def scenario():
        listener, _, _, original = make_listener()
        entered = asyncio.Event()
        async def pending_listen(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()
        monkeypatch.setattr(listener, "listen", pending_listen)
        task = asyncio.create_task(listener.listen_for_barge_in(asyncio.Event()))
        await entered.wait()
        assert listener.segmenter is not original
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert listener.segmenter is original
    asyncio.run(scenario())


def test_barge_capture_reuses_iterator_between_monitor_calls(monkeypatch):
    async def scenario():
        listener, _, _, original = make_listener()
        clone = original.clone_with_silence_duration
        calls = []
        def count_clone(duration):
            calls.append(duration)
            return clone(duration)
        monkeypatch.setattr(original, "clone_with_silence_duration", count_clone)
        stopped = asyncio.Event()
        stopped.set()
        await listener.listen_for_barge_in(stopped)
        await listener.listen_for_barge_in(stopped)
        assert calls == [1100]
        assert listener.segmenter is original
    asyncio.run(scenario())


def test_pipeline_monitor_uses_dedicated_capture_without_changing_normal_turn(tmp_path, monkeypatch):
    from tests.test_voice_turn_cancellation import _barge_in_scenario
    async def scenario():
        pipeline, _, _, listener, _, _, _, _ = _barge_in_scenario(tmp_path, monkeypatch)
        normal_listen = listener.listen
        barge_calls = []
        async def dedicated(stop, **callbacks):
            barge_calls.append(listener.listen_count)
            return await normal_listen(stop, **callbacks)
        listener.listen_for_barge_in = dedicated
        result = await pipeline.run_turn(asyncio.Event())
        assert result.barge_in_count == 1
        assert barge_calls and barge_calls[0] == 1  # first ordinary input already captured
    asyncio.run(scenario())
