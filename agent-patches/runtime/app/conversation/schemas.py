from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class TurnLatency:
    """Where one turn's wall time went.

    ``speech_end_to_first_audio_ms`` is the headline number: it starts when the
    VAD confirms the user stopped talking and ends when the speaker emits its
    first real sample. The VAD's own silence window sits *before* that start,
    so it is deliberately not included.
    """

    final_stt_ms: float
    llm_ms: float
    tts_ms: float
    speech_end_to_first_audio_ms: float

    @property
    def accounted_ms(self) -> float:
        return self.final_stt_ms + self.llm_ms + self.tts_ms

    @property
    def overhead_ms(self) -> float:
        """Time not spent in the three stages: playback start, glue, scheduling."""
        return self.speech_end_to_first_audio_ms - self.accounted_ms


@dataclass(slots=True)
class TurnResult:
    index: int
    user_text: str
    assistant_text: str
    latency: TurnLatency
    audio_path: Path
    audio_duration_ms: float
    underrun_count: int = 0


@dataclass(slots=True)
class RealtimeTurnLatency:
    fast_stt_ms: float
    llm_first_token_ms: float | None
    llm_total_ms: float
    tts_ms: float
    tts_first_audio_ms: float
    speech_end_to_first_token_ms: float | None
    speech_end_to_first_audio_ms: float


@dataclass(slots=True)
class RealtimeTurnResult:
    index: int
    fast_text: str
    assistant_text: str
    latency: RealtimeTurnLatency
    audio_path: Path
    audio_duration_ms: float
    verified_text: str | None = None
    verification_changed: bool = False
    verification_applied: bool = False
    verification_late: bool = False
    verification_error: str | None = None
    verification: Any | None = None
    tts_sentence_count: int = 0
    playback_underrun_count: int = 0
    playback_underrun_ms: float = 0.0


@dataclass(slots=True)
class AgentVoiceTurnLatency:
    final_stt_ms: float
    planning_ms: float
    agent_execution_ms: float
    retrieval_ms: float
    llm_generation_ms: float
    tts_generation_ms: float
    tts_first_audio_ms: float
    speech_end_to_first_audio_ms: float

    @property
    def agent_total_ms(self) -> float:
        return self.planning_ms + self.agent_execution_ms


@dataclass(slots=True)
class AgentVoiceTurnResult:
    index: int
    fast_text: str
    final_text: str
    stt_source: str
    agent: Any
    latency: AgentVoiceTurnLatency
    audio_path: Path
    audio_duration_ms: float
    tts_sentence_count: int
    barge_in_count: int = 0
    playback_underrun_count: int = 0
    playback_underrun_ms: float = 0.0
