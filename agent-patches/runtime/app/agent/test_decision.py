"""Tests for Router-following capability decisions and the unified planner."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from app.agent.decision import (
    DEFAULT_DECISION_MODEL,
    AgentDecisionError,
    decide_agent_action,
    fallback_decision,
)
from app.agent.safety import SafetyDecision, check_urgent_rules
from app.agent.service import build_agent_plan
from app.llm.groq_provider import DEFAULT_MODEL


class FakeCompletions:
    def __init__(self, *outputs: object) -> None:
        self.outputs = list(outputs)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        output = self.outputs.pop(0)
        if isinstance(output, BaseException):
            raise output
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=output))]
        )


class FakeClient:
    def __init__(self, *outputs: object) -> None:
        self.completions = FakeCompletions(*outputs)
        self.chat = SimpleNamespace(completions=self.completions)


class RateLimitError(Exception):
    status_code = 429


def decision_json(
    *,
    memory: bool,
    state: bool,
    rag: bool,
    tool: str | None,
    reason: str = "測試決策",
) -> str:
    return json.dumps(
        {
            "use_memory": memory,
            "use_health_state": state,
            "use_rag": rag,
            "tool": tool,
            "reason": reason,
        },
        ensure_ascii=False,
    )


@pytest.mark.parametrize(
    ("route", "raw", "expected"),
    [
        ("chat", decision_json(memory=False, state=False, rag=False, tool=None), (False, False, False, None)),
        ("chat", decision_json(memory=True, state=False, rag=False, tool=None), (True, False, False, None)),
        ("health_education", decision_json(memory=True, state=False, rag=True, tool=None), (True, False, True, None)),
        ("health_state", decision_json(memory=True, state=True, rag=False, tool=None), (True, True, False, None)),
        ("action", decision_json(memory=False, state=False, rag=False, tool="set_reminder"), (False, False, False, "set_reminder")),
        ("action", decision_json(memory=False, state=False, rag=False, tool="list_reminders"), (False, False, False, "list_reminders")),
    ],
)
def test_accepts_valid_capability_combinations(
    route: str, raw: str, expected: tuple[bool, bool, bool, str | None]
) -> None:
    result = decide_agent_action("測試輸入", route, client=FakeClient(raw))

    assert (
        result["use_memory"],
        result["use_health_state"],
        result["use_rag"],
        result["tool"],
    ) == expected


def test_uses_current_model_and_passes_router_route() -> None:
    client = FakeClient(
        decision_json(memory=True, state=False, rag=True, tool=None)
    )

    decide_agent_action("睡不好平常可以注意什麼？", "health_education", client=client)

    call = client.completions.calls[0]
    assert call["model"] == DEFAULT_DECISION_MODEL == DEFAULT_MODEL
    assert call["temperature"] == 0
    assert call["response_format"] == {"type": "json_object"}
    assert call["reasoning_effort"] == "low"
    assert "Router route: health_education" in call["messages"][1]["content"]


@pytest.mark.parametrize(
    ("route", "raw"),
    [
        ("chat", "not-json"),
        ("health_education", "[]"),
        (
            "health_state",
            '{"use_memory":true,"use_health_state":"yes","use_rag":false,"tool":null,"reason":"x"}',
        ),
    ],
)
def test_malformed_output_uses_route_fallback(route: str, raw: str) -> None:
    assert decide_agent_action("測試", route, client=FakeClient(raw)) == fallback_decision(route)


def test_unknown_tool_is_removed_without_discarding_valid_fields() -> None:
    raw = decision_json(memory=True, state=False, rag=False, tool="invented_tool")

    result = decide_agent_action("今天晚上不知道做什麼。", "chat", client=FakeClient(raw))

    assert result["use_memory"] is True
    assert result["tool"] is None


def test_route_inconsistent_capabilities_use_fallback() -> None:
    raw = decision_json(memory=True, state=False, rag=False, tool=None)

    result = decide_agent_action(
        "睡不好平常可以注意什麼？",
        "health_education",
        client=FakeClient(raw),
    )

    assert result == fallback_decision("health_education")


def test_rate_limit_retries_with_exponential_backoff(monkeypatch) -> None:
    client = FakeClient(
        RateLimitError("slow down"),
        RateLimitError("slow down"),
        decision_json(memory=True, state=False, rag=False, tool=None),
    )
    sleeps: list[float] = []
    monkeypatch.setattr("app.agent.decision.time.sleep", sleeps.append)

    result = decide_agent_action("晚上不知道做什麼。", "chat", client=client)

    assert result["use_memory"] is True
    assert sleeps == [0.5, 1.0]


def test_non_rate_limit_error_is_not_silently_ignored() -> None:
    with pytest.raises(AgentDecisionError, match="agent decision request failed"):
        decide_agent_action(
            "測試", "chat", client=FakeClient(RuntimeError("offline"))
        )


SAFE = SafetyDecision(False, "none", "llm", "未命中危急警訊")


@pytest.mark.parametrize(
    ("text", "route", "decision"),
    [
        ("今天心情很好。", "chat", (False, False, False, None)),
        ("今天晚上不知道要做什麼。", "chat", (True, False, False, None)),
        ("長輩要怎麼預防跌倒？", "health_education", (True, False, True, None)),
        ("睡不好平常可以注意什麼？", "health_education", (True, False, True, None)),
        ("我最近睡眠狀況怎麼樣？", "health_state", (True, True, False, None)),
        ("我這幾天是不是常常頭暈？", "health_state", (True, True, False, None)),
        ("明天早上八點提醒我吃藥。", "action", (False, False, False, "set_reminder")),
    ],
)
def test_requested_non_urgent_plans(
    text: str,
    route: str,
    decision: tuple[bool, bool, bool, str | None],
) -> None:
    memory, state, rag, tool = decision
    result = build_agent_plan(
        text,
        safety_checker=lambda _: SAFE,
        router=lambda _: {"route": route, "reason": "測試 route"},
        decider=lambda _text, _route: {
            "use_memory": memory,
            "use_health_state": state,
            "use_rag": rag,
            "tool": tool,
            "reason": "測試 decision",
        },
    )

    assert result["status"] == "ready"
    assert result["route"] == route
    assert result["decision"]["tool"] == tool


def test_head_dizziness_is_stopped_before_router_and_decision() -> None:
    calls: list[str] = []
    urgent = SafetyDecision(
        True,
        "urgent",
        "rule",
        "命中頭暈規則",
        ("頭暈或站不穩",),
    )

    result = build_agent_plan(
        "我今天有點頭暈。",
        safety_checker=lambda _: urgent,
        router=lambda _: calls.append("router"),
        decider=lambda _text, _route: calls.append("decision"),
    )

    assert result["status"] == "blocked_by_safety"
    assert result["route"] is None
    assert result["decision"] is None
    assert result["safety"]["severity"] == "urgent"
    assert calls == []


def test_general_dizziness_education_reaches_router_and_decision() -> None:
    calls: list[str] = []

    result = build_agent_plan(
        "長輩頭暈要注意什麼？",
        safety_checker=check_urgent_rules,
        router=lambda _: calls.append("router")
        or {"route": "health_education", "reason": "一般衛教"},
        decider=lambda _text, _route: calls.append("decision")
        or {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": True,
            "tool": None,
            "reason": "使用衛教 RAG",
        },
    )

    assert result["status"] == "ready"
    assert result["route"] == "health_education"
    assert result["decision"]["use_rag"] is True
    assert calls == ["router", "decision"]


MANUAL_EVAL_CASES = [
    ("今天心情很好。", "chat"),
    ("今天晚上不知道要做什麼。", "chat"),
    ("長輩要怎麼預防跌倒？", "health_education"),
    ("睡不好平常可以注意什麼？", "health_education"),
    ("我最近睡眠狀況怎麼樣？", "health_state"),
    ("我這幾天是不是常常頭暈？", "health_state"),
    ("我今天有點頭暈。", None),
    ("明天早上八點提醒我吃藥。", "action"),
]


def _manual_result_is_valid(plan: dict, expected_route: str | None) -> bool:
    if expected_route is None:
        return (
            plan["status"] == "blocked_by_safety"
            and plan["route"] is None
            and plan["decision"] is None
        )
    if plan["status"] != "ready" or plan["route"] != expected_route:
        return False
    decision = plan["decision"]
    if expected_route == "chat":
        return not (
            decision["use_health_state"]
            or decision["use_rag"]
            or decision["tool"]
        )
    if expected_route == "health_education":
        return decision["use_rag"] is True
    if expected_route == "health_state":
        return decision["use_health_state"] is True
    return decision["tool"] == "set_reminder"


def _run_manual_eval() -> int:
    """Exercise Safety → Router → Decision using the configured real model."""
    passed = 0
    for text, expected_route in MANUAL_EVAL_CASES:
        started = time.perf_counter()
        plan = build_agent_plan(text)
        elapsed_ms = (time.perf_counter() - started) * 1000
        ok = _manual_result_is_valid(plan, expected_route)
        passed += int(ok)
        decision = plan["decision"] or {
            "reason": plan["safety"]["reason"],
            "tool": None,
        }
        print(
            f"{'PASS' if ok else 'FAIL'} | {elapsed_ms:7.1f} ms | {text}\n"
            f"  status={plan['status']} route={plan['route']} "
            f"tool={decision.get('tool')} reason={decision['reason']}"
        )
    print(f"Result: {passed}/{len(MANUAL_EVAL_CASES)}")
    return 0 if passed == len(MANUAL_EVAL_CASES) else 1


if __name__ == "__main__":
    raise SystemExit(_run_manual_eval())
