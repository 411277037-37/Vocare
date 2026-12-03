from dataclasses import dataclass
from pathlib import Path


@dataclass(slots=True, frozen=True)
class RecordedAudio:
    audio_path: Path
    duration_ms: float
    sample_rate: int
    channels: int

    def cleanup(self) -> None:
        self.audio_path.unlink(missing_ok=True)

