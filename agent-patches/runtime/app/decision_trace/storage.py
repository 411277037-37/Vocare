"""SQLite persistence for privacy-minimised decision traces."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .schemas import DecisionTrace


DEFAULT_DECISION_TRACE_DB = Path("data/decision_traces/decision_traces.db")

CREATE_DECISION_TRACES_TABLE = """
CREATE TABLE IF NOT EXISTS decision_traces (
    trace_id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    turn_id TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    safety_rule_checked INTEGER NOT NULL DEFAULT 0,
    safety_rule_hit INTEGER NOT NULL DEFAULT 0,
    safety_rule_ids_json TEXT NOT NULL DEFAULT '[]',
    safety_source TEXT NOT NULL DEFAULT 'none',
    llm_safety_result TEXT NOT NULL DEFAULT 'not_run',
    safety_final_result TEXT NOT NULL DEFAULT 'not_run',
    safety_short_circuit INTEGER NOT NULL DEFAULT 0,

    router_proposed_route TEXT,
    route_guard_applied INTEGER NOT NULL DEFAULT 0,
    route_guard_type TEXT,
    route_guard_reason TEXT,
    final_route TEXT,

    proposed_capabilities_json TEXT NOT NULL DEFAULT '[]',
    allowed_capabilities_json TEXT NOT NULL DEFAULT '[]',
    final_capabilities_json TEXT NOT NULL DEFAULT '[]',
    proposed_tool TEXT,
    final_tool TEXT,

    validation_passed INTEGER,
    validation_reason_codes_json TEXT NOT NULL DEFAULT '[]',

    executor_started INTEGER NOT NULL DEFAULT 0,
    tool_executed INTEGER NOT NULL DEFAULT 0,
    tool_success INTEGER,
    tool_result_code TEXT,
    tool_operation_id TEXT,
    reminder_id INTEGER,
    deterministic_reply_used INTEGER NOT NULL DEFAULT 0,

    barge_in_occurred INTEGER NOT NULL DEFAULT 0,
    assistant_turn_delivered INTEGER NOT NULL DEFAULT 0,
    assistant_turn_cancelled INTEGER NOT NULL DEFAULT 0,
    turn_status TEXT NOT NULL DEFAULT 'in_progress' CHECK (
        turn_status IN (
            'in_progress', 'completed', 'blocked_by_safety',
            'cancelled_by_barge_in', 'validation_failed', 'tool_failed',
            'internal_error'
        )
    ),

    safety_ms REAL,
    planning_ms REAL,
    executor_ms REAL,
    total_decision_ms REAL,
    memory_care_json TEXT NOT NULL DEFAULT '{}',
    adaptive_json TEXT NOT NULL DEFAULT '{}'
);
"""

CREATE_DECISION_TRACE_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_decision_traces_conversation "
    "ON decision_traces(conversation_id, created_at, trace_id)",
    "CREATE INDEX IF NOT EXISTS idx_decision_traces_turn "
    "ON decision_traces(turn_id)",
)

_FIELDS = (
    "trace_id",
    "conversation_id",
    "turn_id",
    "created_at",
    "updated_at",
    "safety_rule_checked",
    "safety_rule_hit",
    "safety_rule_ids_json",
    "safety_source",
    "llm_safety_result",
    "safety_final_result",
    "safety_short_circuit",
    "router_proposed_route",
    "route_guard_applied",
    "route_guard_type",
    "route_guard_reason",
    "final_route",
    "proposed_capabilities_json",
    "allowed_capabilities_json",
    "final_capabilities_json",
    "proposed_tool",
    "final_tool",
    "validation_passed",
    "validation_reason_codes_json",
    "executor_started",
    "tool_executed",
    "tool_success",
    "tool_result_code",
    "tool_operation_id",
    "reminder_id",
    "deterministic_reply_used",
    "barge_in_occurred",
    "assistant_turn_delivered",
    "assistant_turn_cancelled",
    "turn_status",
    "safety_ms",
    "planning_ms",
    "executor_ms",
    "total_decision_ms",
    "memory_care_json",
    "adaptive_json",
)


def _optional_bool(value: object) -> bool | None:
    return None if value is None else bool(value)


def _json_tuple(value: object) -> tuple[str, ...]:
    parsed = json.loads(str(value))
    return tuple(str(item) for item in parsed)


class DecisionTraceStore:
    """Idempotent schema migration plus per-operation SQLite connections."""

    def __init__(self, db_path: str | Path = DEFAULT_DECISION_TRACE_DB) -> None:
        self.db_path = Path(db_path)

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(CREATE_DECISION_TRACES_TABLE)
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(decision_traces)")}
            if "memory_care_json" not in columns:
                connection.execute("ALTER TABLE decision_traces ADD COLUMN memory_care_json TEXT NOT NULL DEFAULT '{}'")
            if "adaptive_json" not in columns:
                connection.execute("ALTER TABLE decision_traces ADD COLUMN adaptive_json TEXT NOT NULL DEFAULT '{}'")
            for statement in CREATE_DECISION_TRACE_INDEXES:
                connection.execute(statement)

    def insert(self, trace: DecisionTrace) -> None:
        self.initialize()
        values = self._values(trace)
        placeholders = ", ".join("?" for _ in _FIELDS)
        with self._connect() as connection:
            connection.execute(
                f"INSERT INTO decision_traces ({', '.join(_FIELDS)}) "
                f"VALUES ({placeholders})",
                values,
            )

    def update(self, trace: DecisionTrace) -> None:
        self.initialize()
        assignments = ", ".join(f"{field} = ?" for field in _FIELDS[1:])
        values = self._values(trace)
        with self._connect() as connection:
            cursor = connection.execute(
                f"UPDATE decision_traces SET {assignments} WHERE trace_id = ?",
                (*values[1:], trace.trace_id),
            )
            if cursor.rowcount == 0:
                placeholders = ", ".join("?" for _ in _FIELDS)
                connection.execute(
                    f"INSERT INTO decision_traces ({', '.join(_FIELDS)}) "
                    f"VALUES ({placeholders})",
                    values,
                )

    def get(self, trace_id: str) -> DecisionTrace | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM decision_traces WHERE trace_id = ?",
                (trace_id,),
            ).fetchone()
        return None if row is None else self._from_row(row)

    def list_by_conversation(self, conversation_id: str) -> list[DecisionTrace]:
        self.initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM decision_traces WHERE conversation_id = ? "
                "ORDER BY created_at, trace_id",
                (conversation_id,),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def list_recent(self, limit: int = 20) -> list[DecisionTrace]:
        """The most recent decisions, newest first (the adaptive-decision analysis page)."""
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200")
        self.initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM decision_traces ORDER BY created_at DESC, trace_id DESC LIMIT ?", (limit,),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def list_by_turn(self, turn_id: str) -> list[DecisionTrace]:
        self.initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM decision_traces WHERE turn_id = ? "
                "ORDER BY created_at, trace_id",
                (turn_id,),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    @staticmethod
    def _values(trace: DecisionTrace) -> tuple[object, ...]:
        return (
            trace.trace_id,
            trace.conversation_id,
            trace.turn_id,
            trace.created_at,
            trace.updated_at,
            int(trace.safety_rule_checked),
            int(trace.safety_rule_hit),
            json.dumps(trace.safety_rule_ids, ensure_ascii=False),
            trace.safety_source,
            trace.llm_safety_result,
            trace.safety_final_result,
            int(trace.safety_short_circuit),
            trace.router_proposed_route,
            int(trace.route_guard_applied),
            trace.route_guard_type,
            trace.route_guard_reason,
            trace.final_route,
            json.dumps(trace.proposed_capabilities, ensure_ascii=False),
            json.dumps(trace.allowed_capabilities, ensure_ascii=False),
            json.dumps(trace.final_capabilities, ensure_ascii=False),
            trace.proposed_tool,
            trace.final_tool,
            None if trace.validation_passed is None else int(trace.validation_passed),
            json.dumps(trace.validation_reason_codes, ensure_ascii=False),
            int(trace.executor_started),
            int(trace.tool_executed),
            None if trace.tool_success is None else int(trace.tool_success),
            trace.tool_result_code,
            trace.tool_operation_id,
            trace.reminder_id,
            int(trace.deterministic_reply_used),
            int(trace.barge_in_occurred),
            int(trace.assistant_turn_delivered),
            int(trace.assistant_turn_cancelled),
            trace.turn_status,
            trace.safety_ms,
            trace.planning_ms,
            trace.executor_ms,
            trace.total_decision_ms,
            json.dumps(trace.memory_care, ensure_ascii=False, sort_keys=True),
            json.dumps(trace.adaptive, ensure_ascii=False, sort_keys=True),
        )

    @staticmethod
    def _from_row(row: sqlite3.Row) -> DecisionTrace:
        return DecisionTrace(
            trace_id=str(row["trace_id"]),
            conversation_id=str(row["conversation_id"]),
            turn_id=str(row["turn_id"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            safety_rule_checked=bool(row["safety_rule_checked"]),
            safety_rule_hit=bool(row["safety_rule_hit"]),
            safety_rule_ids=_json_tuple(row["safety_rule_ids_json"]),
            safety_source=str(row["safety_source"]),
            llm_safety_result=str(row["llm_safety_result"]),
            safety_final_result=str(row["safety_final_result"]),
            safety_short_circuit=bool(row["safety_short_circuit"]),
            router_proposed_route=row["router_proposed_route"],
            route_guard_applied=bool(row["route_guard_applied"]),
            route_guard_type=row["route_guard_type"],
            route_guard_reason=row["route_guard_reason"],
            final_route=row["final_route"],
            proposed_capabilities=_json_tuple(row["proposed_capabilities_json"]),
            allowed_capabilities=_json_tuple(row["allowed_capabilities_json"]),
            final_capabilities=_json_tuple(row["final_capabilities_json"]),
            proposed_tool=row["proposed_tool"],
            final_tool=row["final_tool"],
            validation_passed=_optional_bool(row["validation_passed"]),
            validation_reason_codes=_json_tuple(row["validation_reason_codes_json"]),
            executor_started=bool(row["executor_started"]),
            tool_executed=bool(row["tool_executed"]),
            tool_success=_optional_bool(row["tool_success"]),
            tool_result_code=row["tool_result_code"],
            tool_operation_id=row["tool_operation_id"],
            reminder_id=row["reminder_id"],
            deterministic_reply_used=bool(row["deterministic_reply_used"]),
            barge_in_occurred=bool(row["barge_in_occurred"]),
            assistant_turn_delivered=bool(row["assistant_turn_delivered"]),
            assistant_turn_cancelled=bool(row["assistant_turn_cancelled"]),
            turn_status=str(row["turn_status"]),
            safety_ms=row["safety_ms"],
            planning_ms=row["planning_ms"],
            executor_ms=row["executor_ms"],
            total_decision_ms=row["total_decision_ms"],
            memory_care=json.loads(row["memory_care_json"] or "{}") if "memory_care_json" in row.keys() else {},
            adaptive=json.loads(row["adaptive_json"] or "{}") if "adaptive_json" in row.keys() else {},
        )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()
