"""Best-effort recorder that cannot fail the assistant's primary path."""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from .schemas import DecisionTrace, TraceStatus, TraceWriteFailure
from .storage import DecisionTraceStore


logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _capabilities(decision: dict[str, Any] | None) -> tuple[str, ...]:
    if not isinstance(decision, dict):
        return ()
    names: list[str] = []
    for key, name in (
        ("use_memory", "memory"),
        ("use_health_state", "health_state"),
        ("use_rag", "rag"),
    ):
        if decision.get(key) is True:
            names.append(name)
    if decision.get("tool") is not None:
        names.append("tool")
    return tuple(names)


class DecisionTraceRecorder:
    """Accumulate one turn in memory and persist only start + final checkpoints."""

    def __init__(
        self,
        store: DecisionTraceStore | None,
        *,
        enabled: bool = True,
    ) -> None:
        self.store = store
        self.enabled = bool(enabled and store is not None)
        self._states: dict[str, DecisionTrace] = {}
        self._failures: list[TraceWriteFailure] = []
        self._lock = threading.RLock()

    @property
    def failures(self) -> tuple[TraceWriteFailure, ...]:
        with self._lock:
            return tuple(self._failures)

    def start_turn(
        self,
        *,
        conversation_id: str,
        turn_id: str | None = None,
    ) -> str:
        trace_id = str(uuid.uuid4())
        if not self.enabled:
            return trace_id
        stamp = _now_iso()
        trace = DecisionTrace(
            trace_id=trace_id,
            conversation_id=str(conversation_id),
            turn_id=turn_id or str(uuid.uuid4()),
            created_at=stamp,
            updated_at=stamp,
        )
        with self._lock:
            self._states[trace_id] = trace
        self._persist(trace_id, "start", insert=True)
        return trace_id

    def record_plan(
        self,
        trace_id: str,
        plan: dict[str, Any],
        *,
        planning_ms: float | None = None,
    ) -> None:
        trace = self._state(trace_id)
        if trace is None:
            return
        metadata = plan.get("_decision_trace")
        metadata = metadata if isinstance(metadata, dict) else {}
        safety = plan.get("safety") if isinstance(plan.get("safety"), dict) else {}
        proposed = metadata.get("proposed_decision")
        final = plan.get("decision") if isinstance(plan.get("decision"), dict) else None

        trace.safety_rule_checked = bool(metadata.get("safety_rule_checked", True))
        trace.safety_rule_hit = bool(
            metadata.get("safety_rule_hit", safety.get("source") == "rule")
        )
        trace.safety_rule_ids = tuple(
            metadata.get("safety_rule_ids", safety.get("matched_signals") or ())
        )
        trace.safety_source = str(metadata.get("safety_source", safety.get("source", "none")))
        trace.llm_safety_result = str(
            metadata.get(
                "llm_safety_result",
                "not_run" if trace.safety_rule_hit else (
                    "safe" if not safety.get("triggered") else safety.get("severity", "urgent")
                ),
            )
        )
        trace.safety_final_result = str(
            metadata.get(
                "safety_final_result",
                safety.get("severity", "none") if safety else "not_run",
            )
        )
        if trace.safety_final_result == "none":
            trace.safety_final_result = "safe"
        trace.safety_short_circuit = bool(
            metadata.get("safety_short_circuit", plan.get("status") == "blocked_by_safety")
        )
        trace.router_proposed_route = metadata.get("router_proposed_route", plan.get("route"))
        trace.route_guard_applied = bool(
            metadata.get("route_guard_applied", plan.get("route_guard_applied", False))
        )
        trace.route_guard_type = metadata.get("route_guard_type")
        trace.route_guard_reason = metadata.get("route_guard_reason")
        trace.final_route = metadata.get("final_route", plan.get("route"))
        trace.proposed_capabilities = tuple(
            metadata.get("proposed_capabilities", _capabilities(proposed or final))
        )
        trace.allowed_capabilities = tuple(metadata.get("allowed_capabilities", ()))
        trace.final_capabilities = tuple(
            metadata.get("final_capabilities", _capabilities(final))
        )
        trace.proposed_tool = metadata.get(
            "proposed_tool",
            proposed.get("tool") if isinstance(proposed, dict) else None,
        )
        trace.final_tool = metadata.get(
            "final_tool",
            final.get("tool") if isinstance(final, dict) else None,
        )
        trace.validation_passed = metadata.get(
            "validation_passed",
            plan.get("status") in {"ready", "blocked_by_safety"},
        )
        trace.validation_reason_codes = tuple(
            metadata.get("validation_reason_codes", ())
        )
        trace.safety_ms = metadata.get("safety_ms")
        trace.planning_ms = planning_ms if planning_ms is not None else metadata.get("planning_ms")
        trace.total_decision_ms = trace.planning_ms

    def record_planner_failure(
        self,
        trace_id: str,
        error: BaseException,
        *,
        planning_ms: float | None = None,
    ) -> None:
        trace = self._state(trace_id)
        if trace is None:
            return
        metadata = getattr(error, "decision_trace", {})
        if isinstance(metadata, dict):
            synthetic = {
                "status": "invalid",
                "route": metadata.get("final_route"),
                "decision": None,
                "safety": metadata.get("safety", {}),
                "_decision_trace": metadata,
            }
            self.record_plan(trace_id, synthetic, planning_ms=planning_ms)
        trace.validation_passed = False
        reason_codes = getattr(error, "validation_reason_codes", None)
        trace.validation_reason_codes = tuple(reason_codes or ("planner_error",))

    def record_executor_started(self, trace_id: str) -> None:
        trace = self._state(trace_id)
        if trace is not None:
            trace.executor_started = True

    def record_executor_result(
        self,
        trace_id: str,
        result: Any,
        *,
        executor_ms: float | None = None,
    ) -> None:
        trace = self._state(trace_id)
        if trace is None:
            return
        trace.executor_started = True
        trace.executor_ms = executor_ms
        memory_care = getattr(result, "memory_care", None)
        if isinstance(memory_care, dict):
            trace.memory_care = memory_care
        adaptive = getattr(result, "adaptive", None)
        if isinstance(adaptive, dict):
            trace.adaptive = adaptive
        for kind in ("rag", "chat"):
            if getattr(result, f"{kind}_check_failed", False):
                self.record_error(trace_id, f"{kind}_reply_check_failed")
        tool_result = getattr(result, "tool_result", None)
        if tool_result is None:
            return
        trace.tool_executed = True
        if trace.final_tool is None:
            trace.final_tool = str(tool_result.tool)
        trace.tool_success = bool(tool_result.success)
        trace.tool_result_code = "success" if tool_result.success else str(tool_result.error)
        data = tool_result.data if isinstance(tool_result.data, dict) else {}
        operation_id = data.get("tool_operation_id")
        trace.tool_operation_id = None if operation_id is None else str(operation_id)
        reminder_id = data.get("reminder_id")
        trace.reminder_id = int(reminder_id) if isinstance(reminder_id, int) else None
        trace.deterministic_reply_used = bool(
            tool_result.success
            and (tool_result.final or getattr(result, "model", "") == "tool-result-fallback")
        )

    def record_barge_in(self, trace_id: str) -> None:
        trace = self._state(trace_id)
        if trace is None:
            return
        trace.barge_in_occurred = True
        trace.assistant_turn_delivered = False
        trace.assistant_turn_cancelled = True

    def record_error(self, trace_id: str, reason_code: str) -> None:
        trace = self._state(trace_id)
        if trace is not None:
            trace.validation_reason_codes = tuple(
                dict.fromkeys((*trace.validation_reason_codes, reason_code))
            )

    def finalize(
        self,
        trace_id: str,
        status: TraceStatus,
        *,
        assistant_turn_delivered: bool | None = None,
        assistant_turn_cancelled: bool | None = None,
    ) -> None:
        trace = self._state(trace_id)
        if trace is None:
            return
        trace.turn_status = status
        if assistant_turn_delivered is not None:
            trace.assistant_turn_delivered = assistant_turn_delivered
        if assistant_turn_cancelled is not None:
            trace.assistant_turn_cancelled = assistant_turn_cancelled
        trace.updated_at = _now_iso()
        self._persist(trace_id, "finalize", insert=False)
        with self._lock:
            self._states.pop(trace_id, None)

    def live_trace(self, trace_id: str) -> DecisionTrace | None:
        return self._state(trace_id)

    def _state(self, trace_id: str) -> DecisionTrace | None:
        if not self.enabled:
            return None
        with self._lock:
            return self._states.get(trace_id)

    def _persist(self, trace_id: str, operation: str, *, insert: bool) -> None:
        trace = self._state(trace_id)
        if trace is None or self.store is None:
            return
        try:
            if insert:
                self.store.insert(trace)
            else:
                self.store.update(trace)
        except Exception as exc:
            failure = TraceWriteFailure(
                trace_id=trace_id,
                operation=operation,
                error_type=type(exc).__name__,
                message=str(exc),
            )
            with self._lock:
                self._failures.append(failure)
            logger.warning(
                "decision trace %s failed during %s (%s: %s)",
                trace_id,
                operation,
                type(exc).__name__,
                exc,
            )
