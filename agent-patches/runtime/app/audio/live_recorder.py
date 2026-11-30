"""Non-blocking microphone capture for low-latency STT."""

from __future__ import annotations

import threading
from typing import Any

import numpy as np

from .recorder import (
    MAX_DURATION_SECONDS,
    TARGET_CHANNELS,
    TARGET_SAMPLE_RATE,
    AudioRecorder,
    NoMicrophoneError,
    RecordingFailedError,
)

__all__ = ["LiveAudioRecorder", "TARGET_SAMPLE_RATE"]


class LiveAudioRecorder:
    """Capture continuously and expose resampled snapshots without closing.

    The buffer holds only audio that has not been released, so a caller that
    releases each finished utterance can listen indefinitely; `max_duration_seconds`
    then bounds how much unreleased audio may pile up rather than the whole session.
    """

    def __init__(
        self,
        *,
        device: int | str | None = None,
        max_duration_seconds: float = MAX_DURATION_SECONDS,
    ) -> None:
        self.device = device
        self.max_duration_seconds = max_duration_seconds
        self._stream: Any | None = None
        self._native_sample_rate: int | None = None
        self._max_frames = 0
        self._chunks: list[np.ndarray] = []
        self._frames = 0
        self._lock = threading.Lock()
        self._overflowed = False

    @property
    def duration_seconds(self) -> float:
        if not self._native_sample_rate:
            return 0.0
        with self._lock:
            return self._frames / self._native_sample_rate

    @property
    def reached_limit(self) -> bool:
        with self._lock:
            return self._frames >= self._max_frames > 0

    def start(self) -> None:
        import sounddevice as sd

        if self._stream is not None:
            raise RecordingFailedError("A live recording is already active")
        try:
            info = sd.query_devices(self.device, "input")
        except (sd.PortAudioError, ValueError) as exc:
            raise AudioRecorder._map_device_error(exc) from exc
        if int(info["max_input_channels"]) < TARGET_CHANNELS:
            raise NoMicrophoneError("No usable microphone input device was found")
        rate = int(round(float(info["default_samplerate"])))
        if rate <= 0:
            raise RecordingFailedError("The microphone reported an invalid sample rate")

        self._native_sample_rate = rate
        self._max_frames = int(rate * self.max_duration_seconds)
        self._chunks = []
        self._frames = 0
        self._overflowed = False
        try:
            self._stream = sd.InputStream(
                device=self.device,
                samplerate=rate,
                channels=TARGET_CHANNELS,
                dtype="float32",
                callback=self._callback,
            )
            self._stream.start()
        except sd.PortAudioError as exc:
            self._stream = None
            raise AudioRecorder._map_device_error(exc) from exc

    def _callback(self, indata, _frames, _time_info, status) -> None:
        if status and getattr(status, "input_overflow", False):
            self._overflowed = True
        with self._lock:
            remaining = self._max_frames - self._frames
            if remaining <= 0:
                return
            chunk = np.asarray(indata[:remaining, :TARGET_CHANNELS], dtype=np.float32).copy()
            self._chunks.append(chunk)
            self._frames += len(chunk)

    def snapshot(self) -> np.ndarray:
        if self._native_sample_rate is None:
            raise RecordingFailedError("Live recording has not started")
        with self._lock:
            native = (
                np.concatenate(self._chunks, axis=0).reshape(-1)
                if self._chunks
                else np.empty(0, dtype=np.float32)
            )
        return AudioRecorder._resample(native, self._native_sample_rate)

    def release(self, samples: int) -> int:
        """Drop already-consumed audio from the front of the buffer.

        `samples` is counted at TARGET_SAMPLE_RATE, the domain callers work in.
        Returns how many samples actually left the 16 kHz view: resampling makes
        the native conversion approximate, so callers keep their stream indices
        exact by using the measured figure instead of predicting it.
        """
        if self._native_sample_rate is None:
            raise RecordingFailedError("Live recording has not started")
        if samples <= 0:
            return 0

        before = self.snapshot().size
        native_target = int(samples * self._native_sample_rate / TARGET_SAMPLE_RATE)
        with self._lock:
            remaining = native_target
            while remaining > 0 and self._chunks:
                head = self._chunks[0]
                if len(head) <= remaining:
                    remaining -= len(head)
                    self._frames -= len(head)
                    self._chunks.pop(0)
                else:
                    self._chunks[0] = head[remaining:]
                    self._frames -= remaining
                    remaining = 0
        return before - self.snapshot().size

    def stop(self) -> np.ndarray:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        samples = self.snapshot()
        if self._overflowed:
            raise RecordingFailedError("Microphone input overflowed during live recording")
        return samples

    def abort(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
