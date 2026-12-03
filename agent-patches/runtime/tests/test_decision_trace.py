"""Decision Trace persistence, lifecycle, privacy and planner integration."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.agent.executor import AgentExecutionResult
from app.agent.safety import SafetyCheckError
from app.agent.unified_planner import build_unified_agent_plan
from app.decision_trace import DecisionTraceRecorder, DecisionTraceStore
from app.tools.schemas import ToolResult


class _FakeCompletions:
    def __init__(self, raw: str) -> None:
        self.raw = raw
        self.calls = 0

    def create(self, **_kwargs):
        self.calls += 1
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.raw), finish_reason="stop")]
        )


class _FakeClient:
    def __init__(self, raw: str) -> None:
        self.completions = _FakeCompletions(raw)
        self.chat = SimpleNamespace(completions=self.completions)


def _response(
    *,
    route: str = "chat",
    memory: bool = True,
    health: bool = False,
    rag: bool = False,
    tool: str | None = None,
) -> str:
    return json.dumps(
        {
            "is_urgent": False,
            "severity": "none",
            "safety_reason": "safe",
            "matched_signals": [],
            "route": route,
            "router_reason": "test",
            "decision": {
                "use_memory": memory,
                "use_health_state": health,
                "use_rag": rag,
                "tool": tool,
                "reason": "test",
            },
        }
    )


def _recorder(tmp_path):
    store = DecisionTraceStore(tmp_path / "decision_traces.db")
    return store, DecisionTraceRecorder(store)


def _record_plan(recorder, plan, *, conversation="conversation-a"):
    trace_id = recorder.start_turn(conversation_id=conversation)
    recorder.record_plan(trace_id, plan, planning_ms=12.5)
    return trace_id


def test_safety_rule_short_circuit_has_no_router_or_tool(tmp_path) -> None:
    store, recorder = _recorder(tmp_path)
    client = _FakeClient(_response())
    plan = build_unified_agent_plan("我現在胸痛。", client=client)
    trace_id = _record_plan(recorder, plan)
    recorder.record_executor_started(trace_id)
    recorder.finalize(trace_id, "blocked_by_safety", assistant_turn_delivered=True)

    trace = store.get(trace_id)
    assert trace is not None
    assert client.completions.calls == 0
    assert trace.safety_rule_hit is True
    assert trace.safety_source == "rule"
    assert trace.llm_safety_result == "not_run"
    assert trace.router_proposed_route is None
    assert trace.final_tool is None
    assert trace.turn_status == "blocked_by_safety"


def test_normal_chat_keeps_proposed_and_final_route(tmp_path) -> None:
    store, recorder = _recorder(tmp_path)
    plan = build_unified_agent_plan("今天想聊聊天。", client=_FakeClient(_response()))
    trace_id = _record_plan(recorder, plan)
    recorder.finalize(trace_id, "completed", assistant_turn_delivered=True)

    trace = store.get(trace_id)
    assert trace is not None
    assert trace.safety_rule_hit is False
    assert trace.llm_safety_result == "safe"
    assert trace.router_proposed_route == "chat"
    assert trace.final_route == "chat"
    assert trace.validation_passed is True


def test_reminder_route_guard_preserves_llm_route_and_final_route(tmp_path) -> None:
    store, recorder = _recorder(tmp_path)
    plan = build_unified_agent_plan(
        "等等，改成九點。",
        client=_FakeClient(_response()),
        reminder_update_route_guard=lambda _text: True,
    )
    trace_id = _record_plan(recorder, plan)
    recorder.finalize(trace_id, "completed", assistant_turn_delivered=True)

    trace = store.get(trace_id)
    assert trace is not None
    assert trace.router_proposed_route == "chat"
    assert trace.route_guard_applied is True
    assert trace.route_guard_type == "reminder_update"
    assert (
        trace.route_guard_reason
        == "recent_committed_reminder_and_explicit_new_time"
    )
    assert trace.final_route == "action"
    assert trace.final_tool == "update_reminder"


def test_invalid_tool_for_route_is_traced_as_validation_failure(tmp_path) -> None:
    store, recorder = _recorder(tmp_path)
    trace_id = recorder.start_turn(conversation_id="conversation-a")
    with pytest.raises(SafetyCheckError) as caught:
        build_unified_agent_plan(
            "今天想聊聊天。",
            client=_FakeClient(_response(tool="update_reminder")),
        )
    recorder.record_planner_failure(trace_id, caught.value, planning_ms=3.0)
    recorder.finalize(trace_id, "validation_failed")

    trace = store.get(trace_id)
    assert trace is not None
    assert trace.router_proposed_route == "chat"
    assert trace.proposed_tool == "update_reminder"
    assert trace.final_tool is None
    assert trace.validation_passed is False
    assert trace.validation_reason_codes == ("tool_not_allowed_for_route",)
    assert trace.tool_executed is False


def _execution(tool_result: ToolResult) -> AgentExecutionResult:
    return AgentExecutionResult(
        user_text="not persisted by trace",
        status="completed" if tool_result.success else "tool_failed",
        route="action",
        decision={
            "use_memory": False,
            "use_health_state": False,
            "use_rag": False,
            "tool": tool_result.tool,
        },
        text="not persisted by trace",
        spoken_text="not persisted by trace",
        model="tool-confirmation" if tool_result.success else "none",
        tool_result=tool_result,
    )


def test_reminder_update_success_and_deterministic_reply(tmp_path) -> None:
    store, recorder = _recorder(tmp_path)
    trace_id = _record_plan(
        recorder,
        build_unified_agent_plan(
            "等等，改成九點。",
            client=_FakeClient(_response()),
            reminder_update_route_guard=lambda _text: True,
        ),
    )
    recorder.record_executor_started(trace_id)
    recorder.record_executor_result(
        trace_id,
        _execution(
            ToolResult(
                tool="update_reminder",
                success=True,
                message="updated",
                final=True,
                data={"operation": "update", "reminder_id": 7},
            )
        ),
        executor_ms=5.0,
    )
    recorder.finalize(trace_id, "completed", assistant_turn_delivered=True)

    trace = store.get(trace_id)
    assert trace is not None
    assert trace.tool_executed is True
    assert trace.tool_success is True
    assert trace.tool_result_code == "success"
    assert trace.reminder_id == 7
    assert trace.deterministic_reply_used is True


def test_tool_failure_preserves_result_code(tmp_path) -> None:
    store, recorder = _recorder(tmp_path)
    trace_id = recorder.start_turn(conversation_id="conversation-a")
    recorder.record_executor_result(
        trace_id,
        _execution(
            ToolResult(
                tool="update_reminder",
                success=False,
                message="not found",
                error="reminder_not_found",
            )
        ),
    )
    recorder.finalize(trace_id, "tool_failed", assistant_turn_delivered=True)

    trace = store.get(trace_id)
    assert trace is not None
    assert trace.tool_success is False
    assert trace.tool_result_code == "reminder_not_found"
    assert trace.turn_status == "tool_failed"


def test_barge_in_does_not_rollback_committed_tool(tmp_path) -> None:
    store, recorder = _recorder(tmp_path)
    trace_id = recorder.start_turn(conversation_id="conversation-a")
    recorder.record_executor_result(
        trace_id,
        _execution(
            ToolResult(
                tool="update_reminder",
                success=True,
                message="updated",
                final=True,
                data={"reminder_id": 8},
            )
        ),
    )
    recorder.record_barge_in(trace_id)
    recorder.finalize(trace_id, "cancelled_by_barge_in")

    trace = store.get(trace_id)
    assert trace is not None
    assert trace.tool_success is True
    assert trace.reminder_id == 8
    assert trace.barge_in_occurred is True
    assert trace.assistant_turn_delivered is False
    assert trace.assistant_turn_cancelled is True


def test_next_turn_has_new_trace_and_turn_ids(tmp_path) -> None:
    store, recorder = _recorder(tmp_path)
    first = recorder.start_turn(conversation_id="conversation-a")
    recorder.finalize(first, "cancelled_by_barge_in")
    second = recorder.start_turn(conversation_id="conversation-a")
    recorder.finalize(second, "completed")

    traces = store.list_by_conversation("conversation-a")
    assert first != second
    assert len({trace.turn_id for trace in traces}) == 2
    assert {trace.trace_id for trace in traces} == {first, second}


def test_trace_persists_after_store_is_reopened(tmp_path) -> None:
    db_path = tmp_path / "decision_traces.db"
    recorder = DecisionTraceRecorder(DecisionTraceStore(db_path))
    trace_id = recorder.start_turn(conversation_id="conversation-a")
    recorder.finalize(trace_id, "completed", assistant_turn_delivered=True)

    reopened = DecisionTraceStore(db_path).get(trace_id)
    assert reopened is not None
    assert reopened.turn_status == "completed"


def test_trace_storage_failure_never_escapes_primary_path() -> None:
    class BrokenStore:
        def insert(self, _trace):
            raise OSError("disk unavailable")

        def update(self, _trace):
            raise OSError("disk unavailable")

    recorder = DecisionTraceRecorder(BrokenStore())
    trace_id = recorder.start_turn(conversation_id="conversation-a")
    recorder.record_executor_started(trace_id)
    recorder.finalize(trace_id, "completed")

    assert [failure.operation for failure in recorder.failures] == ["start", "finalize"]


def test_trace_schema_does_not_contain_sensitive_conversation_payloads(tmp_path) -> None:
    store, recorder = _recorder(tmp_path)
    trace_id = recorder.start_turn(conversation_id="conversation-a")
    recorder.record_executor_result(
        trace_id,
        _execution(
            ToolResult(
                tool="set_reminder",
                success=True,
                message="私密的完整助理回覆",
                final=True,
                data={
                    "reminder_id": 9,
                    "title": "私密健康內容",
                    "rag_passage": "完整衛教段落",
                },
            )
        ),
    )
    recorder.finalize(trace_id, "completed")

    trace = store.get(trace_id)
    assert trace is not None
    serialized = json.dumps(trace.to_dict(), ensure_ascii=False)
    assert "私密的完整助理回覆" not in serialized
    assert "私密健康內容" not in serialized
    assert "完整衛教段落" not in serialized
    assert not {"user_text", "assistant_text", "health_content", "rag_passage"}.intersection(
        trace.to_dict()
    )


def test_list_by_turn_returns_only_matching_trace(tmp_path) -> None:
    store, recorder = _recorder(tmp_path)
    trace_id = recorder.start_turn(conversation_id="conversation-a", turn_id="turn-a")
    recorder.finalize(trace_id, "completed")
    recorder.finalize(
        recorder.start_turn(conversation_id="conversation-a", turn_id="turn-b"),
        "completed",
    )

    traces = store.list_by_turn("turn-a")
    assert [trace.trace_id for trace in traces] == [trace_id]
