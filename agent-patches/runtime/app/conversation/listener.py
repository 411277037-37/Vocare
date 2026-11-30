"""Listen on the microphone until the VAD says one sentence finished.

Composes the existing LiveAudioRecorder and SpeechSegmenter rather than
reimplementing them. Rolling partial transcriptions are emitted for subtitles
only; the audio handed back is the whole utterance, so the caller can run one
final transcription over it.
"""

import asyncio
import time
from dataclasses import dataclass

import numpy as np

from app.audio.live_recorder import LiveAudioRecorder
from app.audio.recorder import TARGET_SAMPLE_RATE
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.provider import STTError
from app.stt.realtime_cli import (
    IDLE_KEEP_SECONDS,
    IDLE_TRIM_SECONDS,
    MIN_PARTIAL_SECONDS,
    MIN_UTTERANCE_SECONDS,
    VAD_POLL_SECONDS,
    collapse_repeated_text,
)
from app.stt.vad import SpeechEvent, SpeechSegmenter


@dataclass(slots=True)
class Utterance:
    """One complete sentence plus the instant the VAD closed it."""

    samples: np.ndarray
    sample_rate: int
    speech_end_at: float  # perf_counter at the moment the VAD confirmed the end

    @property
    def duration_ms(self) -> float:
        return self.samples.size / self.sample_rate * 1000


class MicrophoneListener:
    def __init__(
        self,
        *,
        stt: MLXWhisperProvider,
        recorder: LiveAudioRecorder,
        segmenter: SpeechSegmenter,
        partial_interval: float = 2.0,
    ) -> None:
        self.stt = stt
        self.recorder = recorder
        self.segmenter = segmenter
        self.partial_interval = partial_interval
        self._started = False

    async def load(self) -> float:
        """Load the VAD model. Returns load time in ms."""
        return await asyncio.to_thread(self.segmenter.load)

    def start(self) -> None:
        if not self._started:
            self.recorder.start()
            self._started = True

    def stop(self) -> None:
        if self._started:
            self.recorder.abort()
            self._started = False

    async def listen(self, stop_event: asyncio.Event, on_partial=None, on_speech_start=None):
        """Return the next complete utterance, or None if stopped first."""
        self.start()
        self.segmenter.reset()

        speech_start: int | None = None
        fed = 0
        last_partial_at = 0.0
        partial_task: asyncio.Task | None = None
        last_partial_text = ""
        generation = 0

        async def emit_partial(samples: np.ndarray, uid: int) -> None:
            nonlocal last_partial_text
            try:
                result = await self.stt.transcribe_samples(samples)
            except STTError:
                return  # a partial is only a subtitle; never fail the turn for it
            text = collapse_repeated_text(result.text)
            if text and text != last_partial_text and uid == generation and on_partial:
                last_partial_text = text
                on_partial(text)

        try:
            while not stop_event.is_set():
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=VAD_POLL_SECONDS)
                    break
                except asyncio.TimeoutError:
                    pass

                audio = self.recorder.snapshot()
                events = self.segmenter.feed(audio[fed:])
                fed = audio.size

                if speech_start is not None and self.recorder.reached_limit:
                    events = [*events, SpeechEvent("end", audio.size)]

                for event in events:
                    if event.is_start:
                        speech_start = event.sample
                        last_partial_text = ""
                        last_partial_at = time.perf_counter()
                        if on_speech_start:
                            on_speech_start()
                        continue
                    if speech_start is None:
                        continue

                    # The headline clock starts here, the instant the VAD
                    # confirms the sentence is over.
                    speech_end_at = time.perf_counter()
                    end = min(event.sample, audio.size)
                    utterance = audio[speech_start:end].copy()
                    generation += 1
                    if partial_task is not None and not partial_task.done():
                        await partial_task

                    self.recorder.release(end)
                    self.segmenter.reset()

                    if utterance.size < int(TARGET_SAMPLE_RATE * MIN_UTTERANCE_SECONDS):
                        speech_start, fed = None, 0
                        break  # a cough, not a sentence: keep listening
                    return Utterance(utterance, TARGET_SAMPLE_RATE, speech_end_at)

                if speech_start is None:
                    if audio.size > int(TARGET_SAMPLE_RATE * IDLE_TRIM_SECONDS):
                        self.segmenter.reset()
                        self.recorder.release(
                            audio.size - int(TARGET_SAMPLE_RATE * IDLE_KEEP_SECONDS)
                        )
                        fed = 0
                    continue

                spoken = audio.size - speech_start
                due = time.perf_counter() - last_partial_at >= self.partial_interval
                idle = partial_task is None or partial_task.done()
                if due and idle and spoken >= int(TARGET_SAMPLE_RATE * MIN_PARTIAL_SECONDS):
                    last_partial_at = time.perf_counter()
                    partial_task = asyncio.create_task(
                        emit_partial(audio[speech_start:].copy(), generation)
                    )
            return None
        finally:
            generation += 1
            if partial_task is not None and not partial_task.done():
                await asyncio.gather(partial_task, return_exceptions=True)
