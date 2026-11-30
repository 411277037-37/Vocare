"""Reusable microphone listener for Silero VAD and stateful FunASR."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from dataclasses import dataclass

import numpy as np

from app.audio.live_recorder import LiveAudioRecorder
from app.audio.recorder import TARGET_SAMPLE_RATE
from app.stt.hybrid_streaming import HybridStreamingRecognizer
from app.stt.realtime_cli import (
    IDLE_KEEP_SECONDS,
    IDLE_TRIM_SECONDS,
    MIN_UTTERANCE_SECONDS,
    VAD_POLL_SECONDS,
    collapse_repeated_text,
)
from app.stt.vad import SpeechEvent, SpeechSegmenter


logger = logging.getLogger(__name__)
# A new offline pause probe preserves a 900 ms continuation at 1100 ms. This
# changes utterance completion only, not VAD sensitivity or barge confirmation.
DEFAULT_BARGE_IN_SILENCE_DURATION_MS = 1100.0


@dataclass(slots=True)
class FastPathUtterance:
    """One VAD-delimited sentence and its immediately committed FunASR text."""

    samples: np.ndarray
    sample_rate: int
    speech_end_at: float
    fast_text: str
    fast_commit_ms: float
    funasr_processing_ms: float

    @property
    def duration_ms(self) -> float:
        return self.samples.size / self.sample_rate * 1000


class HybridMicrophoneListener:
    def __init__(
        self,
        *,
        recognizer: HybridStreamingRecognizer,
        recorder: LiveAudioRecorder,
        segmenter: SpeechSegmenter,
    ) -> None:
        self.recognizer = recognizer
        self.recorder = recorder
        self.segmenter = segmenter
        self._started = False
        self._barge_segmenter: SpeechSegmenter | None = None
        self._barge_segmenter_source: SpeechSegmenter | None = None

    async def load(self) -> dict[str, float]:
        started = time.perf_counter()
        await self.recognizer.load()
        recognizer_ms = (time.perf_counter() - started) * 1000
        started = time.perf_counter()
        await asyncio.to_thread(self.segmenter.load)
        vad_ms = (time.perf_counter() - started) * 1000
        return {"recognizer_ms": recognizer_ms, "vad_ms": vad_ms}

    def start(self) -> None:
        if not self._started:
            self.recorder.start()
            self._started = True

    def stop(self) -> None:
        if self._started:
            try:
                self.recorder.abort()
            finally:
                self._started = False

    async def close(self) -> None:
        resources = [("input", self.stop), ("recognizer", self.recognizer.close)]
        close_recorder = getattr(self.recorder, "close", None)
        if close_recorder is not None:
            resources.append(("recorder", close_recorder))
        failure = None
        for name, close_resource in resources:
            try:
                pending = close_resource()
                if inspect.isawaitable(pending):
                    await pending
            except (Exception, asyncio.CancelledError) as exc:
                if failure is None:
                    failure = exc
                logger.warning("Microphone %s cleanup failed", name, exc_info=True)
        if failure is not None:
            raise failure

    async def listen(
        self,
        stop_event: asyncio.Event,
        *,
        on_partial=None,
        on_speech_start=None,
        on_speech_end=None,
    ) -> FastPathUtterance | None:
        """Return when VAD closes one sentence; never wait for Whisper here."""
        self.start()
        self.segmenter.reset()
        await self.recognizer.reset()

        speech_start: int | None = None
        streamed_until: int | None = None
        fed_samples = 0
        last_partial = ""

        def emit_partial() -> None:
            nonlocal last_partial
            text = collapse_repeated_text(self.recognizer.partial_text)
            if text and text != last_partial:
                last_partial = text
                if on_partial:
                    on_partial(text)

        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=VAD_POLL_SECONDS)
                break
            except asyncio.TimeoutError:
                pass

            audio = self.recorder.snapshot()
            events = self.segmenter.feed(audio[fed_samples:])
            fed_samples = audio.size
            if speech_start is not None and self.recorder.reached_limit:
                events = [*events, SpeechEvent("end", audio.size)]

            for event in events:
                if event.is_start and speech_start is None:
                    speech_start = min(event.sample, audio.size)
                    streamed_until = speech_start
                    last_partial = ""
                    if on_speech_start:
                        on_speech_start()
                    continue
                if event.is_start or speech_start is None or streamed_until is None:
                    continue

                speech_end_at = time.perf_counter()
                if on_speech_end:
                    on_speech_end()
                utterance_end = min(event.sample, audio.size)
                remaining = audio[streamed_until:utterance_end].copy()
                utterance = audio[speech_start:utterance_end].copy()
                await self.recognizer.flush(remaining)
                emit_partial()
                fast_text = collapse_repeated_text(self.recognizer.partial_text)
                processing_ms = self.recognizer.streaming_processing_ms
                fast_commit_ms = (time.perf_counter() - speech_end_at) * 1000

                self.recorder.release(utterance_end)
                self.segmenter.reset()
                await self.recognizer.reset()
                fed_samples = 0
                speech_start = None
                streamed_until = None

                if utterance.size < int(
                    TARGET_SAMPLE_RATE * MIN_UTTERANCE_SECONDS
                ):
                    break
                return FastPathUtterance(
                    samples=utterance,
                    sample_rate=TARGET_SAMPLE_RATE,
                    speech_end_at=speech_end_at,
                    fast_text=fast_text,
                    fast_commit_ms=fast_commit_ms,
                    funasr_processing_ms=processing_ms,
                )

            if speech_start is None or streamed_until is None:
                if audio.size > int(TARGET_SAMPLE_RATE * IDLE_TRIM_SECONDS):
                    self.segmenter.reset()
                    self.recorder.release(
                        audio.size - int(TARGET_SAMPLE_RATE * IDLE_KEEP_SECONDS)
                    )
                    fed_samples = 0
                continue

            if audio.size > streamed_until:
                await self.recognizer.feed(audio[streamed_until:].copy())
                streamed_until = audio.size
                emit_partial()
        return None

    async def listen_for_barge_in(self, stop_event: asyncio.Event, **callbacks) -> FastPathUtterance | None:
        """Capture an interruption with a longer end-of-speech window.

        Keeps the ordinary listener's pre-roll and recognizer buffer path.
        Uses the same microphone/model sequentially; ordinary turns retain
        their segmenter even after cancellation or an error.
        """
        ordinary = self.segmenter
        duration = max(ordinary.silence_duration_ms, DEFAULT_BARGE_IN_SILENCE_DURATION_MS)
        if (self._barge_segmenter_source is not ordinary or self._barge_segmenter is None
                or self._barge_segmenter.silence_duration_ms != duration
                or self._barge_segmenter.threshold != ordinary.threshold
                or self._barge_segmenter.speech_pad_ms != ordinary.speech_pad_ms):
            self._barge_segmenter = ordinary.clone_with_silence_duration(duration)
            self._barge_segmenter_source = ordinary
        self.segmenter = self._barge_segmenter
        try:
            return await self.listen(stop_event, **callbacks)
        finally:
            self.segmenter = ordinary
