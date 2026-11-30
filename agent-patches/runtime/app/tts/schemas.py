from dataclasses import dataclass, field
from pathlib import Path

import numpy as np


@dataclass(slots=True)
class TTSResult:
    audio_path: Path
    model: str
    voice_mode: str
    device: str
    processing_ms: float
    audio_duration_ms: float
    rtf: float
    model_load_ms: float | None = None
    peak_memory_mb: float | None = None
    cpu_fallback: bool = False
    cpu_operations: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RenderedAudio:
    """In-memory speech used by a streaming playback coordinator."""

    samples: np.ndarray
    sample_rate: int
    processing_ms: float
    peak_memory_mb: float | None = None


@dataclass(slots=True)
class TTSAudioChunk:
    """One newly generated slice of audio, never a repeat of earlier samples."""

    samples: np.ndarray
    sample_rate: int
    sequence: int
    duration_ms: float
    is_final: bool = False

    @classmethod
    def from_samples(
        cls,
        samples: np.ndarray,
        sample_rate: int,
        sequence: int,
        *,
        is_final: bool = False,
    ) -> "TTSAudioChunk":
        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        rate = int(sample_rate)
        return cls(
            samples=audio,
            sample_rate=rate,
            sequence=int(sequence),
            duration_ms=audio.size / rate * 1000 if rate else 0.0,
            is_final=is_final,
        )


@dataclass(slots=True)
class StreamingTTSResult:
    """Outcome of a streaming synthesis: what was played and what was saved."""

    audio_path: Path
    model: str
    voice_mode: str
    device: str
    # When the model handed over the first chunk, versus when the speaker
    # actually started producing sound. They differ by the prebuffer.
    time_to_first_chunk_ms: float
    time_to_first_playback_ms: float | None
    generation_ms: float
    playback_ms: float
    audio_duration_ms: float
    rtf: float
    chunk_count: int
    underrun_count: int
    underrun_ms: float = 0.0
    device_underflow_count: int = 0
    model_load_ms: float | None = None
    peak_memory_mb: float | None = None
    cpu_fallback: bool = False
    cpu_operations: list[str] = field(default_factory=list)
