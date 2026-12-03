"""Reminder data contracts."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal


ReminderStatus = Literal["active", "completed", "cancelled", "failed"]


def parse_aware_datetime(value: str, *, field_name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a valid ISO 8601 datetime") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return parsed


@dataclass(frozen=True, slots=True)
class Reminder:
    id: int
    title: str
    remind_at: str
    status: ReminderStatus
    created_at: str
    attempt_count: int = 0
    last_attempt_at: str | None = None
    triggered_at: str | None = None
    last_error: str | None = None
    # Scheduler completion means notification sent, not task performed.
    # Only an explicit user complete/cancel action sets this timestamp.
    resolved_at: str | None = None
    revision: int = 0
    recurrence: str = "none"
    series_id: int | None = None
    occurrence_at: str | None = None
    recurrence_active: bool = False
    resolution: str | None = None

    def __post_init__(self) -> None:
        if self.id < 1:
            raise ValueError("id must be positive")
        if not self.title.strip():
            raise ValueError("title cannot be blank")
        parse_aware_datetime(self.remind_at, field_name="remind_at")
        parse_aware_datetime(self.created_at, field_name="created_at")
        if self.status not in {"active", "completed", "cancelled", "failed"}:
            raise ValueError(f"Invalid reminder status: {self.status}")
        if self.attempt_count < 0:
            raise ValueError("attempt_count cannot be negative")
        if self.last_attempt_at is not None:
            parse_aware_datetime(self.last_attempt_at, field_name="last_attempt_at")
        if self.triggered_at is not None:
            parse_aware_datetime(self.triggered_at, field_name="triggered_at")
        if self.resolved_at is not None:
            parse_aware_datetime(self.resolved_at, field_name="resolved_at")

    @classmethod
    def from_row(cls, row: Any) -> "Reminder":
        keys = set(row.keys())
        return cls(
            id=int(row["id"]),
            title=str(row["title"]),
            remind_at=str(row["remind_at"]),
            status=str(row["status"]),
            created_at=str(row["created_at"]),
            attempt_count=(int(row["attempt_count"]) if "attempt_count" in keys else 0),
            last_attempt_at=(
                str(row["last_attempt_at"])
                if "last_attempt_at" in keys and row["last_attempt_at"] is not None
                else None
            ),
            triggered_at=(
                str(row["triggered_at"])
                if "triggered_at" in keys and row["triggered_at"] is not None
                else None
            ),
            last_error=(
                str(row["last_error"])
                if "last_error" in keys and row["last_error"] is not None
                else None
            ),
            resolved_at=(str(row["resolved_at"]) if "resolved_at" in keys and row["resolved_at"] is not None else None),
            revision=int(row["revision"]) if "revision" in keys else 0,
            recurrence=row["recurrence"] if "recurrence" in keys else "none",
            series_id=row["series_id"] if "series_id" in keys else None,
            occurrence_at=row["occurrence_at"] if "occurrence_at" in keys else None,
            recurrence_active=bool(row["recurrence_active"]) if "recurrence_active" in keys else False,
            resolution=row["resolution"] if "resolution" in keys else None,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
