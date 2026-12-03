"""Malformed model output and executor boundaries, without external calls."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agent.decision import decide_agent_action, fallback_decision
from app.agent.executor import AgentExecutionError, AgentExecutor
from app.agent.router import route_user_input
from app.agent.safety import SafetyCheckError, check_urgent_input
from app.agent.unified_planner import build_unified_agent_plan
from app.agent.test_executor import FakeLLM, FakeMemoryStore, FakeRetriever, FakeHealthState, _plan, _result
from app.agent.test_safety import FakeClient, llm_json
from app.agent.test_unified_planner import response_json
from app.decision_trace.recorder import DecisionTraceRecorder
from app.decision_trace.storage import DecisionTraceStore


@pytest.mark.parametrize("value", [[], {}, ["chat"]])
def test_router_rejects_non_string_routes_with_its_normal_fallback(value):
    result = route_user_input("聊聊園藝。", client=FakeClient(json.dumps({"route": value, "reason": "x"})))
    assert result["route"] == "chat"


@pytest.mark.parametrize("value", [[], {}, ["set_reminder"]])
def test_decider_discards_non_string_tools(value):
    raw = json.dumps({"use_memory": False, "use_health_state": False, "use_rag": False,
                      "tool": value, "reason": "x"})
    result = decide_agent_action("聊聊園藝。", "chat", client=FakeClient(raw))
    assert result["tool"] is None
    assert result["use_memory"] is False


@pytest.mark.parametrize("value", [[], {}])
def test_safety_rejects_non_string_severity_with_a_safety_error(value):
    raw = json.loads(llm_json(urgent=False, severity="none"))
    raw["severity"] = value
    with pytest.raises(SafetyCheckError):
        check_urgent_input("聊聊園藝。", client=FakeClient(json.dumps(raw)))


@pytest.mark.parametrize("field,value", [
    ("route", []), ("route", {}), ("severity", []), ("severity", {}),
    ("tool", []), ("tool", {}),
])
def test_unified_planner_rejects_non_string_enums_with_a_safety_error(field, value):
    raw = json.loads(response_json())
    (raw["decision"] if field == "tool" else raw)[field] = value
    with pytest.raises(SafetyCheckError):
        build_unified_agent_plan("聊聊園藝。", client=FakeClient(json.dumps(raw)))


@pytest.mark.parametrize("choices", [[], None])
def test_empty_completion_choices_have_controlled_fallbacks(choices):
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **_: SimpleNamespace(choices=choices),
    )))
    assert route_user_input("聊聊園藝。", client=client)["route"] == "chat"
    assert decide_agent_action("聊聊園藝。", "chat", client=client) == fallback_decision("chat")
    with pytest.raises(SafetyCheckError):
        check_urgent_input("聊聊園藝。", client=client)
    with pytest.raises(SafetyCheckError):
        build_unified_agent_plan("聊聊園藝。", client=client)


def test_standalone_decider_disallows_rag_on_health_state_like_unified_planner():
    raw = json.dumps({"use_memory": False, "use_health_state": True, "use_rag": True,
                      "tool": None, "reason": "x"})
    assert decide_agent_action("我的睡眠紀錄如何？", "health_state", client=FakeClient(raw)) == fallback_decision("health_state")


@pytest.mark.parametrize("plan", [
    _plan("unknown"), _plan("chat", tool="set_reminder"),
    _plan("chat", health_state=True), _plan("chat", rag=True),
    _plan("health_education"), _plan("health_education", rag=True, health_state=True),
    _plan("health_state"), _plan("health_state", health_state=True, rag=True),
    _plan("action", memory=True), _plan("action", health_state=True),
    _plan("action", rag=True),
])
def test_executor_rejects_route_capability_mismatch_before_any_work(plan):
    llm = FakeLLM()
    memory = FakeMemoryStore([])
    rag = FakeRetriever([_result()])
    health = FakeHealthState("must not be used")
    tools_called = []

    async def tool(text):
        tools_called.append(text)
        raise AssertionError("must not be called")

    executor = AgentExecutor(llm=llm, memory_store=memory, rag_retriever=rag,
                             health_state_provider=health, tools={"set_reminder": tool})
    with pytest.raises(AgentExecutionError):
        asyncio.run(executor.execute("聊聊園藝。", plan))
    assert llm.calls == tools_called == health.calls == rag.calls == []
    assert memory.initialize_calls == memory.retrieve_calls == 0


@pytest.mark.parametrize("tool", [[], {}])
def test_executor_rejects_non_string_tools_without_type_error(tool):
    with pytest.raises(AgentExecutionError):
        asyncio.run(AgentExecutor(llm=FakeLLM()).execute("聊聊園藝。", _plan("chat", tool=tool)))


def test_executor_rejects_missing_tool_field_without_key_error():
    plan = _plan("chat")
    del plan["decision"]["tool"]
    with pytest.raises(AgentExecutionError):
        asyncio.run(AgentExecutor(llm=FakeLLM()).execute("聊聊園藝。", plan))


def test_executor_rejects_cancel_tool_even_if_a_custom_plan_selected_one():
    called = []

    async def tool(text):
        called.append(text)
        raise AssertionError("must not be called")

    executor = AgentExecutor(llm=FakeLLM(), tools={"set_reminder": tool})
    with pytest.raises(AgentExecutionError):
        asyncio.run(executor.execute("取消明天的吃藥提醒。", _plan("action", tool="set_reminder")))
    assert called == []


@pytest.mark.parametrize("field", ["route", "tool", "use_memory"])
def test_malformed_proposals_cannot_store_arbitrary_text_in_decision_trace(tmp_path, field):
    secret = "DO_NOT_PERSIST_PRIVATE_TRANSCRIPT"
    raw = json.loads(response_json())
    (raw if field == "route" else raw["decision"])[field] = secret
    with pytest.raises(SafetyCheckError) as caught:
        build_unified_agent_plan("聊聊園藝。", client=FakeClient(json.dumps(raw)))
    store = DecisionTraceStore(tmp_path / "trace.db")
    recorder = DecisionTraceRecorder(store)
    trace_id = recorder.start_turn(conversation_id="dev")
    recorder.record_planner_failure(trace_id, caught.value)
    recorder.finalize(trace_id, "validation_failed")
    assert not recorder.failures
    assert secret.encode() not in store.db_path.read_bytes()
    assert store.get(trace_id).validation_passed is False
