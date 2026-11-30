"""Data contracts for append-only health observations and trend reports."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal


HealthCategory = Literal[
    "sleep",
    "dizziness",
    "medication",
    "mobility",
    "pain",
    "mood",
    "appetite",
    "hydration",
    "swallowing",
    "respiratory",
    "cardiovascular",
    "appointment",
    "general",
]
ObservationState = Literal["present", "uncertain", "absent", "resolved", "scheduled"]
TrendName = Literal["persistent", "recurring", "recent", "historical", "resolved_or_denied"]


def parse_aware_datetime(value: str, *, field_name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a valid ISO 8601 datetime") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return parsed


@dataclass(frozen=True, slots=True)
class HealthObservation:
    id: int
    memory_id: int
    category: HealthCategory
    content: str
    source_text: str
    confidence: Literal["high", "medium", "low"]
    state: ObservationState
    observed_at: str
    created_at: str

    def __post_init__(self) -> None:
        if self.id < 1 or self.memory_id < 1:
            raise ValueError("health observation IDs must be positive")
        if not self.content.strip() or not self.source_text.strip():
            raise ValueError("health observation text cannot be blank")
        if self.confidence not in {"high", "medium", "low"}:
            raise ValueError(f"Invalid health confidence: {self.confidence}")
        if self.state not in {"present", "uncertain", "absent", "resolved", "scheduled"}:
            raise ValueError(f"Invalid health observation state: {self.state}")
        parse_aware_datetime(self.observed_at, field_name="observed_at")
        parse_aware_datetime(self.created_at, field_name="created_at")

    @classmethod
    def from_row(cls, row: Any) -> "HealthObservation":
        return cls(
            id=int(row["id"]),
            memory_id=int(row["memory_id"]),
            category=str(row["category"]),
            content=str(row["content"]),
            source_text=str(row["source_text"]),
            confidence=str(row["confidence"]),
            state=str(row["state"]),
            observed_at=str(row["observed_at"]),
            created_at=str(row["created_at"]),
        )


@dataclass(frozen=True, slots=True)
class WindowStats:
    days: int
    event_count: int
    uncertain_count: int
    resolved_or_absent_count: int


@dataclass(frozen=True, slots=True)
class TopicTrend:
    category: HealthCategory
    trend: TrendName
    windows: tuple[WindowStats, ...]
    latest_state: ObservationState
    latest_observed_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "trend": self.trend,
            "windows": {
                str(window.days): asdict(window) for window in self.windows
            },
            "latest_state": self.latest_state,
            "latest_observed_at": self.latest_observed_at,
        }


@dataclass(frozen=True, slots=True)
class HealthTrendReport:
    status: Literal["ok", "no_data"]
    requested_category: HealthCategory | None
    period_days: int
    topics: tuple[TopicTrend, ...]
    summary: str
    as_of: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "requested_category": self.requested_category,
            "period_days": self.period_days,
            "topics": [topic.to_dict() for topic in self.topics],
            "summary": self.summary,
            "as_of": self.as_of,
            "measurement_note": "event_count 代表使用者提及次數，不是醫療事件或診斷次數",
        }
