"""Data contracts for companion-only LinUCB personalization."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Literal


StrategyAction = Literal[
    "walk_suggestion",
    "music_suggestion",
    "conversation",
    "rest_suggestion",
]
RewardValue = Literal[-1, 0, 1]

ACTIONS: tuple[StrategyAction, ...] = (
    "walk_suggestion",
    "music_suggestion",
    "conversation",
    "rest_suggestion",
)
LEGACY_FEATURE_NAMES = (
    "time_of_day",
    "fatigue",
    "recent_health_flag",
    "walking_preference",
    "recent_activity",
    "previous_acceptance_rate",
)
# Memory-driven care (2026-11-30): two numbers derived from memory, never its text. Both are 0 on a turn with no
# care candidate, so the six-feature simulation (which has none) gives exactly the same results as before.
#   care_need:        the highest CareScore among this turn's eligible care candidates (app/care/service.py)
#   care_receptivity: how often the person answered earlier care questions rather than declining them
CARE_FEATURE_NAMES = ("care_need", "care_receptivity")
FEATURE_NAMES = LEGACY_FEATURE_NAMES + CARE_FEATURE_NAMES
MODEL_DIMENSION = len(FEATURE_NAMES) + 1  # One intercept plus eight features.
LEGACY_MODEL_DIMENSION = len(LEGACY_FEATURE_NAMES) + 1

ACTION_INSTRUCTIONS: dict[StrategyAction, str] = {
    "walk_suggestion": (
        "先接住使用者正在說的事；只有符合當下對話時，才自然詢問是否想出去走走，"
        "不相關就不提。不可描述成醫療建議，也不可假設天氣或身體狀況適合；"
        "只能提供線上對話陪伴，不能說會陪同出門或一起在現場散步。"
    ),
    "music_suggestion": "只有符合當下對話時，才自然詢問是否想聊聊或聽點音樂；不硬轉話題，也不能聲稱能替使用者播放音樂。",
    "conversation": "延續使用者正在談的具體內容；可以問一個自然、容易回答的問題，也可以直接接話，不必每次都追問。",
    "rest_suggestion": "如果符合當下對話，可以溫和詢問使用者是否想休息一下，不要命令或診斷。",
}


def _validate_unit_interval(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be numeric")
    if not 0.0 <= float(value) <= 1.0:
        raise ValueError(f"{name} must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class PersonalizationContext:
    time_of_day: float
    fatigue: float
    recent_health_flag: float
    walking_preference: float
    recent_activity: float
    previous_acceptance_rate: float
    care_need: float = 0.0
    care_receptivity: float = 0.0

    def __post_init__(self) -> None:
        for name in FEATURE_NAMES:
            _validate_unit_interval(name, getattr(self, name))

    def to_vector(self) -> tuple[float, ...]:
        return (1.0, *(float(getattr(self, name)) for name in FEATURE_NAMES))

    def to_dict(self) -> dict[str, float]:
        return {name: float(getattr(self, name)) for name in FEATURE_NAMES}


@dataclass(frozen=True, slots=True)
class ArmState:
    action: StrategyAction
    a_matrix: tuple[tuple[float, ...], ...]
    b_vector: tuple[float, ...]
    pull_count: int
    reward_sum: float

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise ValueError(f"Unknown personalization action: {self.action}")
        if len(self.a_matrix) != MODEL_DIMENSION:
            raise ValueError("A matrix has the wrong dimension")
        if any(len(row) != MODEL_DIMENSION for row in self.a_matrix):
            raise ValueError("A matrix must be square")
        if len(self.b_vector) != MODEL_DIMENSION:
            raise ValueError("b vector has the wrong dimension")
        if self.pull_count < 0:
            raise ValueError("pull_count cannot be negative")


@dataclass(frozen=True, slots=True)
class PersonalizationSelection:
    selection_id: int
    user_id: str
    action: StrategyAction
    score: float
    context: PersonalizationContext
    created_at: str

    @property
    def instruction(self) -> str:
        return ACTION_INSTRUCTIONS[self.action]

    def to_dict(self) -> dict[str, Any]:
        return {
            "selection_id": self.selection_id,
            "action": self.action,
            "score": self.score,
            "context": self.context.to_dict(),
            "instruction": self.instruction,
            "created_at": self.created_at,
        }


@dataclass(frozen=True, slots=True)
class PersonalizationFeedback:
    selection_id: int
    action: StrategyAction
    reward: RewardValue
    feedback_text: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
