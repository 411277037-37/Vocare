"""Follow-up state per memory and the person's care preferences, in the memory database.

SQLite creates the table in `MemoryStore.initialize`; PostgreSQL gets it from the web backend's Alembic migration
20261201_0026. Statements use the shared `?` dialect that `app/integration/postgres.py` translates.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

FollowupStatus = Literal["pending", "followed_up", "resolved", "deferred", "dismissed"]
FOLLOWUP_STATUSES: tuple[FollowupStatus, ...] = ("pending", "followed_up", "resolved", "deferred", "dismissed")
CareFrequency = Literal["normal", "low"]

CARE_STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_care_state (
    memory_id INTEGER PRIMARY KEY,
    care_kind TEXT NOT NULL,
    topic TEXT NOT NULL DEFAULT '',
    followup_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (followup_status IN ('pending', 'followed_up', 'resolved', 'deferred', 'dismissed')),
    followup_count INTEGER NOT NULL DEFAULT 0 CHECK (followup_count >= 0),
    last_followup_at TEXT,
    next_followup_at TEXT,
    user_feedback TEXT,
    last_confirmed_at TEXT,
    resolved_at TEXT,
    updated_at TEXT NOT NULL
)
"""
CARE_SETTING_COLUMNS = {
    "care_health": "ALTER TABLE memory_settings ADD COLUMN care_health INTEGER NOT NULL DEFAULT 1",
    "care_events": "ALTER TABLE memory_settings ADD COLUMN care_events INTEGER NOT NULL DEFAULT 1",
    "care_frequency": "ALTER TABLE memory_settings ADD COLUMN care_frequency TEXT NOT NULL DEFAULT 'normal'",
}
_STATE_FIELDS = ("memory_id", "care_kind", "topic", "followup_status", "followup_count", "last_followup_at",
                 "next_followup_at", "user_feedback", "last_confirmed_at", "resolved_at", "updated_at")


def utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


@dataclass(frozen=True, slots=True)
class CarePreferences:
    health: bool = True     # 健康與心情關懷
    events: bool = True     # 生活事件與家人關懷
    frequency: CareFrequency = "normal"

    def to_dict(self) -> dict[str, Any]:
        return {"health": self.health, "events": self.events, "frequency": self.frequency}


@dataclass(slots=True)
class CareState:
    memory_id: int
    care_kind: str
    topic: str = ""
    followup_status: FollowupStatus = "pending"
    followup_count: int = 0
    last_followup_at: str | None = None
    next_followup_at: str | None = None
    user_feedback: str | None = None
    last_confirmed_at: str | None = None
    resolved_at: str | None = None
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in _STATE_FIELDS}


def ensure_sqlite_schema(connection: Any) -> None:
    connection.execute(CARE_STATE_SCHEMA)
    columns = {row["name"] for row in connection.execute("PRAGMA table_info(memory_settings)")}
    for name, statement in CARE_SETTING_COLUMNS.items():
        if name not in columns:
            connection.execute(statement)


def read_preferences(connection: Any) -> CarePreferences:
    row = connection.execute(
        "SELECT care_health, care_events, care_frequency FROM memory_settings WHERE id=1").fetchone()
    if row is None:
        return CarePreferences()
    frequency = row["care_frequency"] if row["care_frequency"] in {"normal", "low"} else "normal"
    return CarePreferences(health=bool(row["care_health"]), events=bool(row["care_events"]), frequency=frequency)


def write_preferences(connection: Any, *, health: bool | None = None, events: bool | None = None,
                      frequency: str | None = None) -> CarePreferences:
    if frequency is not None and frequency not in {"normal", "low"}:
        raise ValueError("關懷頻率只能是一般或降低。")
    for column, value in (("care_health", health), ("care_events", events)):
        if value is not None:
            if type(value) is not bool:
                raise ValueError("關懷設定必須是開或關。")
            connection.execute(f"UPDATE memory_settings SET {column}=? WHERE id=1", (int(value),))
    if frequency is not None:
        connection.execute("UPDATE memory_settings SET care_frequency=? WHERE id=1", (frequency,))
    return read_preferences(connection)


def load_states(connection: Any) -> dict[int, CareState]:
    rows = connection.execute(f"SELECT {', '.join(_STATE_FIELDS)} FROM memory_care_state").fetchall()
    return {int(row["memory_id"]): CareState(**{name: row[name] for name in _STATE_FIELDS}) for row in rows}


def save_state(connection: Any, state: CareState, *, now: datetime) -> None:
    state.updated_at = utc_iso(now)
    values = state.to_dict()
    assignments = ", ".join(f"{name}=?" for name in _STATE_FIELDS[1:])
    changed = connection.execute(
        f"UPDATE memory_care_state SET {assignments} WHERE memory_id=?",
        (*[values[name] for name in _STATE_FIELDS[1:]], state.memory_id),
    ).rowcount
    if not changed:
        placeholders = ", ".join("?" for _ in _STATE_FIELDS)
        connection.execute(
            f"INSERT INTO memory_care_state ({', '.join(_STATE_FIELDS)}) VALUES ({placeholders})",
            tuple(values[name] for name in _STATE_FIELDS),
        )


def delete_state(connection: Any, memory_id: int) -> None:
    connection.execute("DELETE FROM memory_care_state WHERE memory_id=?", (memory_id,))
