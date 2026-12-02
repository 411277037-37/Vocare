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

# Wellbeing features (2026-12-01) from Apple 健康 (with the senior's companion consent) and today's 生活回報.
# Each is 0 when its data is missing, so missing data never looks like a shortfall; see wellbeing.py.
WELLBEING_FEATURE_NAMES = (
    "sleep_shortfall",        # last night below the person's own recent nights (Apple 健康, else self-reported)
    "activity_shortfall",     # steps so far below the same part of earlier days
    "hydration_shortfall",    # water recorded so far below the share of the target due by now (only if recorded)
    "reported_discomfort",    # today's self-reported discomfort, 0–10 scaled to 0–1
    "wellbeing_data_coverage",  # share of the four sources above that had usable data
)

# Feature schemas. Production selects with ACTIVE_FEATURE_SCHEMA; SHADOW_FEATURE_SCHEMA is scored and learned beside
# it from the same explicit rewards but never chooses, until it is promoted after review.
FEATURE_SCHEMAS: dict[str, tuple[str, ...]] = {
    "v1": LEGACY_FEATURE_NAMES,                       # 2026-10: the simulation and the paper's LinUCB results
    "v2": FEATURE_NAMES,                              # 2026-11-30: + memory care
    "v3": FEATURE_NAMES + WELLBEING_FEATURE_NAMES,    # 2026-12-01: + Apple 健康 and 生活回報 (shadow)
}
ACTIVE_FEATURE_SCHEMA = "v2"
SHADOW_FEATURE_SCHEMA = "v3"


def schema_dimension(schema: str) -> int:
    return len(FEATURE_SCHEMAS[schema]) + 1


def model_version(schema: str, alpha: float) -> str:
    """Identifies what produced a score: feature schema, dimension (with intercept) and exploration alpha."""
    return f"linucb-{schema}-d{schema_dimension(schema)}-a{alpha:g}"


def shadow_user_id(user_id: str, schema: str = SHADOW_FEATURE_SCHEMA) -> str:
    """The shadow model's arms live beside the production arms under their own key (same table, same senior)."""
    return f"{user_id}@{schema}"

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
        # Any feature schema's dimension (production or shadow); the caller checks it is the one it expects.
        dimension = len(self.b_vector)
        if dimension not in {schema_dimension(schema) for schema in FEATURE_SCHEMAS}:
            raise ValueError("b vector has the wrong dimension")
        if len(self.a_matrix) != dimension:
            raise ValueError("A matrix has the wrong dimension")
        if any(len(row) != dimension for row in self.a_matrix):
            raise ValueError("A matrix must be square")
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
    # Whether any health record of the last 7 days exists (2026-12-02). The v2 feature recent_health_flag is 0 both
    # when nothing is recorded and when nothing is wrong; the reply must not read the first as "healthy".
    health_data: str | None = None  # "recorded" / "missing"; None when not known

    @property
    def instruction(self) -> str:
        return ACTION_INSTRUCTIONS[self.action]

    def to_dict(self) -> dict[str, Any]:
        data = {
            "selection_id": self.selection_id,
            "action": self.action,
            "score": self.score,
            "context": self.context.to_dict(),
            "instruction": self.instruction,
            "created_at": self.created_at,
        }
        if self.health_data == "missing":
            data["health_data"] = "近 7 天沒有健康紀錄：不知道他的身體狀況，不代表身體正常，不要說他身體狀況很好"
        elif self.health_data == "recorded":
            data["health_data"] = "近 7 天有健康紀錄"
        return data


@dataclass(frozen=True, slots=True)
class PersonalizationFeedback:
    selection_id: int
    action: StrategyAction
    reward: RewardValue
    feedback_text: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
