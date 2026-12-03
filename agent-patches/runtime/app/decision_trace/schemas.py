"""Data model for one turn's observable decision lifecycle."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


TraceStatus = Literal[
    "in_progress",
    "completed",
    "blocked_by_safety",
    "cancelled_by_barge_in",
    "validation_failed",
    "tool_failed",
    "internal_error",
]


@dataclass(slots=True)
class DecisionTrace:
    """Structured facts already produced by the application, never model reasoning."""

    trace_id: str
    conversation_id: str
    turn_id: str
    created_at: str
    updated_at: str

    safety_rule_checked: bool = False
    safety_rule_hit: bool = False
    safety_rule_ids: tuple[str, ...] = ()
    safety_source: str = "none"
    llm_safety_result: str = "not_run"
    safety_final_result: str = "not_run"
    safety_short_circuit: bool = False

    router_proposed_route: str | None = None
    route_guard_applied: bool = False
    route_guard_type: str | None = None
    route_guard_reason: str | None = None
    final_route: str | None = None

    proposed_capabilities: tuple[str, ...] = ()
    allowed_capabilities: tuple[str, ...] = ()
    final_capabilities: tuple[str, ...] = ()
    proposed_tool: str | None = None
    final_tool: str | None = None

    validation_passed: bool | None = None
    validation_reason_codes: tuple[str, ...] = ()

    executor_started: bool = False
    tool_executed: bool = False
    tool_success: bool | None = None
    tool_result_code: str | None = None
    tool_operation_id: str | None = None
    reminder_id: int | None = None
    deterministic_reply_used: bool = False

    barge_in_occurred: bool = False
    assistant_turn_delivered: bool = False
    assistant_turn_cancelled: bool = False
    turn_status: TraceStatus = "in_progress"

    safety_ms: float | None = None
    planning_ms: float | None = None
    executor_ms: float | None = None
    total_decision_ms: float | None = None

    # Memory-driven care (2026-11-30): retrieved memory ids and similarities, validity, candidates with their
    # CareScore parts, the trigger decision and reason, cooldowns, feedback and state updates, and the LinUCB
    # candidates. Ids, numbers and reason codes only: never memory text or what the person said.
    memory_care: dict[str, Any] = field(default_factory=dict)
    # Adaptive strategy (2026-12-01): feature schema and model version, data sources with missing/stale flags,
    # allowed and excluded actions with reasons, every action's expected reward, exploration and UCB, the choice and
    # who made it (LinUCB, default, a rule), the shadow model's scores, the previous decision's feedback and whether
    # it updated the model, and timings. Derived numbers and codes only, never samples or text.
    adaptive: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        for key in (
            "safety_rule_ids",
            "proposed_capabilities",
            "allowed_capabilities",
            "final_capabilities",
            "validation_reason_codes",
        ):
            value[key] = list(value[key])
        return value


@dataclass(frozen=True, slots=True)
class TraceWriteFailure:
    trace_id: str
    operation: str
    error_type: str
    message: str
