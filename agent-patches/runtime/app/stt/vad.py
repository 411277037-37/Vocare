"""Silero VAD speech segmentation for the realtime STT loop."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np

from app.audio.recorder import TARGET_SAMPLE_RATE

from .provider import STTError


# Silero's 16 kHz model accepts exactly this many samples per call and raises
# otherwise, so audio is framed before it reaches the model.
VAD_FRAME_SAMPLES = 512
DEFAULT_SPEECH_THRESHOLD = 0.5
# Mandarin conversation breathes between clauses. Silero's own 100 ms default
# splits 「今天有記得吃飯嗎？外面天氣很熱，記得多喝水」 into four fragments;
# 700 ms keeps the sentence whole while still ending it promptly.
DEFAULT_SILENCE_DURATION_MS = 700.0
# Silero reports a boundary slightly inside the speech, which clips the first
# and last syllable. Padding both sides restores them.
DEFAULT_SPEECH_PAD_MS = 300.0

INSTALL_HINT = "Install it into this environment with: pip install silero-vad"


class VADUnavailableError(STTError):
    """silero-vad cannot be used in this environment."""


@dataclass(frozen=True)
class SpeechEvent:
    """A speech boundary, indexed into the stream fed since the last reset."""

    kind: Literal["start", "end"]
    sample: int

    @property
    def is_start(self) -> bool:
        return self.kind == "start"

    def seconds(self, sample_rate: int = TARGET_SAMPLE_RATE) -> float:
        return self.sample / sample_rate


class SpeechSegmenter:
    """Turns a 16 kHz mono stream into speech start/end events.

    Wraps ``silero_vad.VADIterator``. Callers push whatever audio they have and
    get back the boundaries it completed; sample indices are positions in the
    stream fed since construction or the last :meth:`reset`, so a caller holding
    that same audio can slice the utterance straight out of its own buffer.
    """

    def __init__(
        self,
        *,
        threshold: float = DEFAULT_SPEECH_THRESHOLD,
        silence_duration_ms: float = DEFAULT_SILENCE_DURATION_MS,
        speech_pad_ms: float = DEFAULT_SPEECH_PAD_MS,
        sample_rate: int = TARGET_SAMPLE_RATE,
    ) -> None:
        if sample_rate != TARGET_SAMPLE_RATE:
            raise VADUnavailableError(
                f"Speech detection runs at {TARGET_SAMPLE_RATE} Hz, not {sample_rate} Hz; "
                "resample with the recorder before feeding it"
            )
        if not 0.0 < threshold < 1.0:
            raise VADUnavailableError("Speech threshold must be between 0 and 1")
        if silence_duration_ms <= 0:
            raise VADUnavailableError("Silence duration must be positive")
        if speech_pad_ms < 0:
            raise VADUnavailableError("Speech padding cannot be negative")

        self.threshold = threshold
        self.silence_duration_ms = silence_duration_ms
        self.speech_pad_ms = speech_pad_ms
        self.sample_rate = sample_rate
        self._iterator: Any | None = None
        self._torch: Any | None = None
        self._model: Any | None = None
        self._iterator_factory: Any | None = None
        self._load_ms: float | None = None
        self._pending = np.empty(0, dtype=np.float32)
        self._consumed = 0
        self._speaking = False

    @property
    def is_loaded(self) -> bool:
        return self._iterator is not None

    @property
    def is_speaking(self) -> bool:
        return self._speaking

    @property
    def consumed_samples(self) -> int:
        """Whole frames handed to the model since the last reset."""
        return self._consumed

    @property
    def load_ms(self) -> float | None:
        return self._load_ms

    def load(self) -> float:
        """Load the model that ships inside the package; returns load time in ms."""
        if self._iterator is not None:
            return self._load_ms or 0.0
        try:
            import torch
            from silero_vad import VADIterator, load_silero_vad
        except ImportError as exc:
            raise VADUnavailableError(f"silero-vad is not installed. {INSTALL_HINT}") from exc

        started = time.perf_counter()
        try:
            model = load_silero_vad()
            iterator = VADIterator(
                model,
                threshold=self.threshold,
                sampling_rate=self.sample_rate,
                min_silence_duration_ms=int(self.silence_duration_ms),
                speech_pad_ms=int(self.speech_pad_ms),
            )
        except Exception as exc:
            raise VADUnavailableError(f"Failed to load the Silero VAD model: {exc}") from exc

        self._torch = torch
        self._model = model
        self._iterator_factory = VADIterator
        self._iterator = iterator
        self._load_ms = (time.perf_counter() - started) * 1000
        return self._load_ms

    def clone_with_silence_duration(self, duration_ms: float) -> SpeechSegmenter:
        """Reuse loaded weights with a separate utterance-ending iterator.

        Silero has recurrent state: these iterators must be used sequentially,
        never concurrently. Each listener resets the model before feeding.
        """
        if self._model is None or self._iterator_factory is None or not self.is_loaded:
            raise VADUnavailableError("Silero VAD must be loaded before cloning")
        cloned = SpeechSegmenter(threshold=self.threshold, silence_duration_ms=duration_ms,
                                 speech_pad_ms=self.speech_pad_ms, sample_rate=self.sample_rate)
        try:
            cloned._iterator = self._iterator_factory(
                self._model, threshold=cloned.threshold, sampling_rate=cloned.sample_rate,
                min_silence_duration_ms=int(duration_ms), speech_pad_ms=int(cloned.speech_pad_ms),
            )
        except Exception as exc:
            raise VADUnavailableError(f"Failed to create the Silero VAD iterator: {exc}") from exc
        cloned._model = self._model
        cloned._iterator_factory = self._iterator_factory
        cloned._torch = self._torch
        cloned._load_ms = 0.0
        return cloned

    def feed(self, samples: np.ndarray) -> list[SpeechEvent]:
        """Push new audio and collect the boundaries it completed.

        Audio that does not fill a whole frame is held until enough arrives, so
        callers can push arbitrary lengths without losing samples.
        """
        if self._iterator is None:
            raise VADUnavailableError("Silero VAD has not been loaded yet")

        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        if audio.size:
            self._pending = (
                np.concatenate([self._pending, audio]) if self._pending.size else audio
            )

        events: list[SpeechEvent] = []
        while self._pending.size >= VAD_FRAME_SAMPLES:
            frame = np.ascontiguousarray(self._pending[:VAD_FRAME_SAMPLES])
            self._pending = self._pending[VAD_FRAME_SAMPLES:]
            self._consumed += VAD_FRAME_SAMPLES
            try:
                verdict = self._iterator(self._torch.from_numpy(frame))
            except Exception as exc:
                raise VADUnavailableError(f"Silero VAD inference failed: {exc}") from exc
            if not verdict:
                continue
            if "start" in verdict:
                self._speaking = True
                events.append(SpeechEvent("start", max(0, int(verdict["start"]))))
            elif "end" in verdict:
                self._speaking = False
                events.append(SpeechEvent("end", min(self._consumed, int(verdict["end"]))))
        return events

    def reset(self) -> None:
        """Begin a fresh stream so sample indices restart at zero."""
        if self._iterator is not None:
            self._iterator.reset_states()
        self._pending = np.empty(0, dtype=np.float32)
        self._consumed = 0
        self._speaking = False
