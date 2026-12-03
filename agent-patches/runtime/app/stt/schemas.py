from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class STTResult:
    text: str
    language: str | None
    model: str
    duration_ms: float | None
    processing_ms: float
    segments: list[dict[str, Any]] = field(default_factory=list)
    model_load_ms: float | None = None
    peak_memory_mb: float | None = None

    @property
    def rtf(self) -> float | None:
        if not self.duration_ms or self.duration_ms <= 0:
            return None
        return self.processing_ms / self.duration_ms


@dataclass(slots=True)
class StreamingSTTResult:
    """One stateful streaming-ASR chunk result."""

    text: str
    model: str
    device: str
    is_final: bool
    processing_ms: float
    audio_duration_ms: float
    sequence: int

    @property
    def rtf(self) -> float | None:
        if self.audio_duration_ms <= 0:
            return None
        return self.processing_ms / self.audio_duration_ms


@dataclass(slots=True)
class HybridSTTResult:
    """Final text selected after a streaming preview and Whisper verification."""

    text: str
    partial_text: str
    source: str
    language: str | None
    model: str
    device: str
    audio_duration_ms: float
    processing_ms: float | None
    fallback_reason: str | None = None

    @property
    def rtf(self) -> float | None:
        if self.processing_ms is None or self.audio_duration_ms <= 0:
            return None
        return self.processing_ms / self.audio_duration_ms
