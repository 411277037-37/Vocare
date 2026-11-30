"""Strict WAV loading and VAD boundary extraction for evaluation inputs."""

from __future__ import annotations

import wave
import time
from pathlib import Path

import numpy as np

from app.audio.recorder import TARGET_SAMPLE_RATE
from app.stt.vad import VAD_FRAME_SAMPLES, SpeechSegmenter


def load_pcm16_mono_wav(
    path: str | Path,
    *,
    expected_sample_rate: int | None = None,
) -> tuple[np.ndarray, int]:
    source = Path(path)
    try:
        with wave.open(str(source), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            sample_rate = handle.getframerate()
            compression = handle.getcomptype()
            frames = handle.readframes(handle.getnframes())
    except (OSError, wave.Error) as exc:
        raise ValueError(f"Invalid WAV {source}: {exc}") from exc
    if channels != 1 or width != 2 or compression != "NONE":
        raise ValueError(f"{source} must be uncompressed mono PCM16 WAV")
    if expected_sample_rate is not None and sample_rate != expected_sample_rate:
        raise ValueError(
            f"{source} must use {expected_sample_rate} Hz; got {sample_rate} Hz"
        )
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if samples.size == 0:
        raise ValueError(f"{source} contains no audio")
    return np.ascontiguousarray(samples), int(sample_rate)


def find_first_utterance(
    samples: np.ndarray,
    segmenter: SpeechSegmenter,
    *,
    sample_rate: int = TARGET_SAMPLE_RATE,
) -> tuple[np.ndarray, int, int, float]:
    """Return utterance samples plus VAD start/end sample indices."""
    if sample_rate != TARGET_SAMPLE_RATE:
        raise ValueError(f"VAD evaluation requires {TARGET_SAMPLE_RATE} Hz input")
    segmenter.reset()
    # A quiet tail lets the configured endpoint detector close a spoken file.
    tail_ms = segmenter.silence_duration_ms + segmenter.speech_pad_ms + 300
    audio = np.concatenate(
        [
            np.asarray(samples, dtype=np.float32).reshape(-1),
            np.zeros(int(sample_rate * tail_ms / 1000), dtype=np.float32),
        ]
    )
    start: int | None = None
    for offset in range(0, audio.size, VAD_FRAME_SAMPLES):
        for event in segmenter.feed(audio[offset : offset + VAD_FRAME_SAMPLES]):
            if event.is_start and start is None:
                start = event.sample
            elif not event.is_start and start is not None:
                speech_end_at = time.perf_counter()
                end = min(event.sample, audio.size)
                utterance = audio[start:end].copy()
                if utterance.size == 0:
                    raise ValueError("VAD emitted an empty utterance")
                return utterance, start, end, speech_end_at
    raise ValueError("Silero VAD found no complete speech segment")
