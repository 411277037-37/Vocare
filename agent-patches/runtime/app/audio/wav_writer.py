"""Incremental WAV writing that never leaves a half-written file behind."""

import os
import wave
from pathlib import Path

import numpy as np


SAMPLE_WIDTH_BYTES = 2
INT16_PEAK = 32767.0


class WavWriteError(RuntimeError):
    """Raised when the streamed WAV cannot be written or published."""


class StreamingWavWriter:
    """Append float32 audio to a temp file, then publish it atomically.

    Callers see the destination path appear only once the stream finished
    cleanly, so an interrupted run cannot leave a WAV that looks complete.
    """

    def __init__(self, path: Path | str, sample_rate: int, *, channels: int = 1) -> None:
        self.path = Path(path)
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.temp_path = self.path.with_name(f".{self.path.name}.partial")
        self._writer: wave.Wave_write | None = None
        self._total_samples = 0
        self._finalized = False

    @property
    def total_samples(self) -> int:
        return self._total_samples

    @property
    def duration_ms(self) -> float:
        return self._total_samples / self.sample_rate * 1000 if self.sample_rate else 0.0

    @property
    def finalized(self) -> bool:
        return self._finalized

    def __enter__(self) -> "StreamingWavWriter":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if not self._finalized:
            self.abort()

    def open(self) -> None:
        if self._writer is not None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            writer = wave.open(str(self.temp_path), "wb")
            writer.setnchannels(self.channels)
            writer.setsampwidth(SAMPLE_WIDTH_BYTES)
            writer.setframerate(self.sample_rate)
        except OSError as exc:
            raise WavWriteError(f"Cannot open {self.temp_path} for writing: {exc}") from exc
        self._writer = writer

    def append(self, samples: np.ndarray) -> int:
        if self._finalized:
            raise WavWriteError("Cannot append to a finalized WAV")
        if self._writer is None:
            self.open()
        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return 0
        frames = (np.clip(audio, -1.0, 1.0) * INT16_PEAK).astype(np.int16)
        try:
            self._writer.writeframes(frames.tobytes())
        except OSError as exc:
            raise WavWriteError(f"Cannot write audio to {self.temp_path}: {exc}") from exc
        self._total_samples += audio.size
        return audio.size

    def finalize(self) -> Path:
        """Close the temp file and move it into place; returns the final path."""
        if self._finalized:
            return self.path
        if self._writer is None:
            raise WavWriteError("Nothing was written, so there is no WAV to finalize")
        if self._total_samples == 0:
            self.abort()
            raise WavWriteError("Refusing to publish an empty WAV")
        try:
            self._writer.close()
            self._writer = None
            os.replace(self.temp_path, self.path)
        except OSError as exc:
            self.abort()
            raise WavWriteError(f"Cannot publish {self.path}: {exc}") from exc
        self._finalized = True
        return self.path

    def abort(self) -> None:
        """Discard the partial file. Safe to call more than once."""
        if self._writer is not None:
            try:
                self._writer.close()
            except Exception:
                pass
            self._writer = None
        self.temp_path.unlink(missing_ok=True)
