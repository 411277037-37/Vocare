"""Unit tests for the first-version intent router."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from app.agent.router import (
    ALLOWED_ROUTES,
    DEFAULT_ROUTER_MODEL,
    ROUTER_RESPONSE_SCHEMA,
    RouterError,
    handle_user_input,
    route_user_input,
)
from app.llm.groq_provider import DEFAULT_MODEL
from app.agent.safety import SafetyDecision


ROUTER_EVAL_CASES = [
    ("今天心情很好。", "chat"),
    ("今天晚上不知道要做什麼。", "chat"),
    ("長輩要怎麼預防跌倒？", "health_education"),
    ("睡不好平常可以注意什麼？", "health_education"),
    ("我最近睡眠狀況怎麼樣？", "health_state"),
    ("我這幾天是不是常常頭暈？", "health_state"),
    ("我今天有點頭暈。", "chat"),
    ("明天早上八點提醒我吃藥。", "action"),
]


class FakeCompletions:
    def __init__(self, outputs: list[object]) -> None:
        self.outputs = list(outputs)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        output = self.outputs.pop(0)
        if isinstance(output, BaseException):
            raise output
        message = SimpleNamespace(content=output)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)]
        )


class FakeClient:
    def __init__(self, *outputs: object) -> None:
        self.completions = FakeCompletions(list(outputs))
        self.chat = SimpleNamespace(completions=self.completions)


class RateLimitError(Exception):
    status_code = 429


@pytest.mark.parametrize("route", sorted(ALLOWED_ROUTES))
def test_accepts_every_allowed_route(route: str) -> None:
    client = FakeClient(json.dumps({"route": route, "reason": "test"}))

    result = route_user_input("測試輸入", client=client)

    assert result == {"route": route, "reason": "test"}


def test_uses_current_project_model_and_json_mode() -> None:
    client = FakeClient('{"route":"chat","reason":"日常聊天"}')

    route_user_input("今天心情很好。", client=client)

    call = client.completions.calls[0]
    assert call["model"] == DEFAULT_ROUTER_MODEL == DEFAULT_MODEL
    assert call["temperature"] == 0
    assert call["reasoning_effort"] == "low"
    assert call["reasoning_format"] == "hidden"
    assert call["max_completion_tokens"] == 256
    assert call["response_format"] == {"type": "json_object"}
    assert set(ROUTER_RESPONSE_SCHEMA["properties"]["route"]["enum"]) == ALLOWED_ROUTES
    assert call["messages"][1] == {"role": "user", "content": "今天心情很好。"}


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        ("not-json", "Router JSON parse failed; fallback to chat"),
        ('["chat"]', "Router response was not an object; fallback to chat"),
        ('{"route":"other","reason":"x"}', "Unknown route; fallback to chat"),
        ("", "Router returned empty output; fallback to chat"),
    ],
)
def test_malformed_output_falls_back_to_chat(raw: str, reason: str) -> None:
    assert route_user_input("測試", client=FakeClient(raw)) == {
        "route": "chat",
        "reason": reason,
    }


def test_empty_input_never_calls_api() -> None:
    client = FakeClient()

    result = route_user_input("  ", client=client)

    assert result["route"] == "chat"
    assert client.completions.calls == []


def test_rate_limit_retries_with_exponential_backoff(monkeypatch) -> None:
    client = FakeClient(
        RateLimitError("slow down"),
        RateLimitError("slow down"),
        '{"route":"chat","reason":"ok"}',
    )
    sleeps: list[float] = []
    monkeypatch.setattr("app.agent.router.time.sleep", sleeps.append)

    result = route_user_input("測試", client=client)

    assert result["route"] == "chat"
    assert sleeps == [0.5, 1.0]


def test_non_rate_limit_request_error_is_not_silently_routed() -> None:
    with pytest.raises(RouterError, match="Groq router request failed"):
        route_user_input("測試", client=FakeClient(RuntimeError("offline")))


@pytest.mark.parametrize(
    ("route", "expected"),
    [
        ("chat", "chat"),
        ("health_education", "rag"),
        ("health_state", "state"),
        ("action", "action"),
    ],
)
def test_handle_user_input_dispatches_to_selected_handler(
    route: str, expected: str
) -> None:
    calls: list[tuple[str, str]] = []

    def handler(name: str):
        def run(text: str) -> str:
            calls.append((name, text))
            return name

        return run

    result = handle_user_input(
        "使用者輸入",
        handle_chat=handler("chat"),
        handle_health_rag=handler("rag"),
        handle_health_state=handler("state"),
        handle_action=handler("action"),
        handle_urgent=lambda _text, _decision: "urgent",
        safety_checker=lambda _: SafetyDecision(
            False, "none", "none", "safe for routing"
        ),
        router=lambda _: {"route": route, "reason": "test"},
    )

    assert result == expected
    assert calls == [(expected, "使用者輸入")]


def test_handle_user_input_stops_before_router_when_safety_gate_triggers() -> None:
    router_called = False

    def forbidden_router(_text: str) -> dict[str, str]:
        nonlocal router_called
        router_called = True
        raise AssertionError("router must not run after a safety hit")

    decision = SafetyDecision(
        True,
        "urgent",
        "rule",
        "命中頭暈規則",
        ("頭暈或站不穩",),
    )
    result = handle_user_input(
        "我今天有點頭暈。",
        handle_chat=lambda _: "chat",
        handle_health_rag=lambda _: "rag",
        handle_health_state=lambda _: "state",
        handle_action=lambda _: "action",
        handle_urgent=lambda text, safety: (text, safety),
        safety_checker=lambda _: decision,
        router=forbidden_router,
    )

    assert result == ("我今天有點頭暈。", decision)
    assert router_called is False


def _run_manual_eval() -> int:
    """Run the eight requested cases against the configured real Groq model."""
    passed = 0
    for text, expected in ROUTER_EVAL_CASES:
        started = time.perf_counter()
        result = route_user_input(text)
        elapsed_ms = (time.perf_counter() - started) * 1000
        ok = result["route"] == expected
        passed += int(ok)
        print(
            f"{'PASS' if ok else 'FAIL'} | {elapsed_ms:7.1f} ms | "
            f"{text} -> {result['route']} ({result['reason']})"
        )
    print(f"Result: {passed}/{len(ROUTER_EVAL_CASES)}")
    return 0 if passed == len(ROUTER_EVAL_CASES) else 1


if __name__ == "__main__":
    raise SystemExit(_run_manual_eval())
