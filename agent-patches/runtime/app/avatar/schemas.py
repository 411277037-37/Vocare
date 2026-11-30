from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class AvatarResult:
    video_path: Path
    model: str
    device: str
    processing_ms: float
    audio_duration_ms: float
    video_duration_ms: float
    fps: float
    frames: int
    rtf: float
    cache_hit: bool
    preparation_ms: float = 0.0
    model_load_ms: float | None = None
    inference_ms: float | None = None
    peak_memory_mb: float | None = None
    cpu_operations: list[str] = field(default_factory=list)
