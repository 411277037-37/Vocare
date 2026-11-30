"""Regression tests for the production one-round-trip planner."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.agent.safety import SafetyCheckError
from app.agent.prompts import UNIFIED_AGENT_PLANNING_PROMPT
from app.agent.unified_planner import (
    PLAN_AS_TEXT_NOTE,
    build_unified_agent_plan,
    make_unified_agent_planner,
)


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
            choices=[SimpleNamespace(message=SimpleNamespace(content=output), finish_reason="stop")]
        )


class FakeClient:
    def __init__(self, *outputs: object) -> None:
        self.completions = FakeCompletions(*outputs)
        self.chat = SimpleNamespace(completions=self.completions)


def response_json(
    *,
    urgent: bool = False,
    severity: str = "none",
    route: str | None = "chat",
    memory: bool = False,
    health: bool = False,
    rag: bool = False,
    tool: str | None = None,
) -> str:
    return json.dumps(
        {
            "is_urgent": urgent,
            "severity": severity,
            "safety_reason": "測試安全判斷",
            "matched_signals": ["急性警訊"] if urgent else [],
            "route": route,
            "router_reason": None if urgent else "測試分類",
            "decision": None
            if urgent
            else {
                "use_memory": memory,
                "use_health_state": health,
                "use_rag": rag,
                "tool": tool,
                "reason": "測試決策",
            },
        },
        ensure_ascii=False,
    )


def test_rule_hit_stops_with_zero_api_calls() -> None:
    client = FakeClient(RuntimeError("must not be called"))

    result = build_unified_agent_plan("我現在頭暈。", client=client)

    assert result["status"] == "blocked_by_safety"
    assert result["planning_mode"] == "rule"
    assert result["api_call_count"] == 0
    assert client.completions.calls == []


def test_safe_input_builds_safety_route_and_decision_in_one_api_call() -> None:
    client = FakeClient(
        response_json(
            route="health_education",
            memory=True,
            rag=True,
        )
    )

    result = build_unified_agent_plan("長輩要怎麼預防跌倒？", client=client)

    assert result["status"] == "ready"
    assert result["safety"]["triggered"] is False
    assert result["route"] == "health_education"
    assert result["decision"]["use_rag"] is True
    assert result["planning_mode"] == "unified_llm"
    assert result["api_call_count"] == 1
    assert len(client.completions.calls) == 1


def test_llm_safety_hit_stops_before_route_execution() -> None:
    client = FakeClient(
        response_json(urgent=True, severity="emergency", route=None)
    )

    result = build_unified_agent_plan("我覺得很不對勁。", client=client)

    assert result["status"] == "blocked_by_safety"
    assert result["safety"]["source"] == "llm"
    assert result["safety"]["severity"] == "emergency"
    assert result["route"] is None
    assert result["api_call_count"] == 1


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        response_json(route="health_education", rag=False),
        response_json(urgent=False, severity="urgent"),
    ],
)
def test_invalid_or_inconsistent_output_fails_closed(raw: str) -> None:
    with pytest.raises(SafetyCheckError):
        build_unified_agent_plan("今天想聊天。", client=FakeClient(raw))


def test_bound_planner_reuses_one_client_across_turns() -> None:
    client = FakeClient(response_json(), response_json(memory=True))
    planner = make_unified_agent_planner(client=client)

    first = planner("今天心情不錯。")
    second = planner("晚上不知道要做什麼。")

    assert first["route"] == second["route"] == "chat"
    assert len(client.completions.calls) == 2



class ProviderRejection(RuntimeError):
    """Shape of a Groq HTTP 400 whose body carries an error code."""

    def __init__(self, code: object, *, status: int = 400, nested: bool = True) -> None:
        super().__init__("synthetic provider rejection")
        error = {"code": code, "failed_generation": response_json(route="health_state", health=True)}
        self.status_code = status
        self.body = {"error": error} if nested else error


@pytest.mark.parametrize("code", ["tool_use_failed", "json_validate_failed"])
@pytest.mark.parametrize("nested", [True, False])
def test_a_rejected_generation_is_asked_again_with_the_note_and_fully_validated(code: str, nested: bool) -> None:
    # Observed live on 2026-11-10: after reminder turns, "查一下我目前的提醒"
    # came back as HTTP 400 tool_use_failed instead of a plan.
    client = FakeClient(
        ProviderRejection(code, nested=nested),
        response_json(route="action", tool="list_reminders"),
    )

    result = build_unified_agent_plan("查一下我目前的提醒", client=client)

    # failed_generation proposed health_state; only the completed retry counts.
    assert result["status"] == "ready" and result["route"] == "action"
    assert result["decision"]["tool"] == "list_reminders"
    assert result["api_call_count"] == 2
    first, second = client.completions.calls
    assert first["response_format"] == second["response_format"] == {"type": "json_object"}
    assert first["messages"][0]["content"] == UNIFIED_AGENT_PLANNING_PROMPT
    assert second["messages"][0]["content"] == UNIFIED_AGENT_PLANNING_PROMPT + "\n\n" + PLAN_AS_TEXT_NOTE
    assert first["messages"][1:] == second["messages"][1:]


@pytest.mark.parametrize("code", ["tool_use_failed", "json_validate_failed"])
def test_repeated_provider_rejections_fail_closed_within_the_attempt_budget(code: str) -> None:
    client = FakeClient(*(ProviderRejection(code) for _ in range(4)))

    with pytest.raises(SafetyCheckError):
        build_unified_agent_plan("查一下我目前的提醒", client=client)

    calls = client.completions.calls
    assert len(calls) == 3
    # The note is not stacked on a second retry.
    assert calls[1]["messages"] == calls[2]["messages"]


def test_a_recovered_request_cannot_bypass_plan_validation() -> None:
    client = FakeClient(
        ProviderRejection("tool_use_failed"),
        response_json(route="chat", tool="list_reminders"),
    )

    with pytest.raises(SafetyCheckError):
        build_unified_agent_plan("查一下我目前的提醒", client=client)


def test_a_recovered_request_still_stops_on_an_urgent_answer() -> None:
    client = FakeClient(
        ProviderRejection("tool_use_failed"),
        response_json(urgent=True, severity="urgent", route=None),
    )

    result = build_unified_agent_plan("我覺得很不對勁。", client=client)

    assert result["status"] == "blocked_by_safety" and result["api_call_count"] == 2


@pytest.mark.parametrize(
    "error",
    [
        ProviderRejection("invalid_api_key"),
        ProviderRejection("tool_use_failed", status=500),
        ProviderRejection(None),
        TimeoutError("synthetic timeout"),
    ],
)
def test_other_request_failures_are_not_retried_as_rejected_generations(error: Exception) -> None:
    client = FakeClient(error, response_json())

    with pytest.raises(SafetyCheckError):
        build_unified_agent_plan("今天想聊天。", client=client)

    assert len(client.completions.calls) == 1


def test_a_null_route_after_a_verified_non_urgent_safety_result_becomes_chat() -> None:
    # Live on 2026-11-12: "我女兒住在哪裡？" came back with route null ("涉及個人隱私資訊") 14 of 16 times.
    raw = json.loads(response_json(route=None))
    raw["router_reason"] = None
    client = FakeClient(json.dumps(raw, ensure_ascii=False))

    result = build_unified_agent_plan("我女兒住在哪裡？", client=client)

    assert result["status"] == "ready" and result["route"] == "chat"
    assert result["decision"]["tool"] is None and result["decision"]["use_rag"] is False
    assert result["decision"]["use_memory"] is True  # a question about the user's own family
    trace = result["_decision_trace"]
    assert trace["route_guard_applied"] is True and trace["route_guard_type"] == "null_route_chat"
    assert result["api_call_count"] == 1


@pytest.mark.parametrize("raw", [
    response_json(route="weather"),
    response_json(urgent=True, severity="none", route=None),
])
def test_an_unknown_route_or_inconsistent_safety_still_fails_closed(raw: str) -> None:
    with pytest.raises(SafetyCheckError):
        build_unified_agent_plan("我女兒住在哪裡？", client=FakeClient(raw))


def test_an_urgent_answer_with_no_route_is_still_blocked() -> None:
    client = FakeClient(response_json(urgent=True, severity="urgent", route=None))
    assert build_unified_agent_plan("我覺得很不對勁。", client=client)["status"] == "blocked_by_safety"


@pytest.mark.parametrize("text,memory", [
    ("你還記得我女兒住哪裡嗎？", True),
    ("你記得我女兒叫什麼名字嗎？", True),
    ("我兒子在哪裡工作？", True),  # the planner chose no Memory for this one 12 of 12 times
    ("我女兒住在哪裡？", True),
    ("我兒子做什麼工作？", True),
    ("我最喜歡吃什麼？", True),
    ("我平常早上都做什麼運動？", True),
    ("我孫子叫什麼名字？", True),
    ("今天天氣不錯，想跟你聊聊天。", False),
    ("我女兒今天回來看我。", False),
    ("我最喜歡吃虱目魚粥。", False),
])
def test_questions_about_what_the_user_told_use_memory(text: str, memory: bool) -> None:
    result = build_unified_agent_plan(text, client=FakeClient(response_json(route="chat")))
    assert result["decision"]["use_memory"] is memory


@pytest.mark.parametrize("error,code", [
    (ProviderRejection("output_parse_failed"), "provider_400_output_parse_failed"),
    (ProviderRejection("invalid_api_key", status=401), "provider_401"),
    (TimeoutError("synthetic timeout"), "provider_error"),
])
def test_a_failed_planning_request_keeps_the_provider_code_for_the_trace(error: Exception, code: str) -> None:
    with pytest.raises(SafetyCheckError) as caught:
        build_unified_agent_plan("今天想聊天。", client=FakeClient(error))
    assert caught.value.validation_reason_codes == (code,)


@pytest.mark.parametrize("text,upgraded", [
    ("鼻胃管灌食要注意什麼？", True), ("失眠怎麼辦？", True), ("我媽媽失智了要怎麼照顧？", True),
    ("氣喘的人冬天要注意什麼？", True), ("跟孫子出去玩要注意什麼？", False), ("我知道高血壓要注意什麼。", False),
    ("今天天氣不錯，想跟你聊聊天。", False),
])
def test_a_direct_care_question_on_a_corpus_topic_uses_health_education(text: str, upgraded: bool) -> None:
    result = build_unified_agent_plan(text, client=FakeClient(response_json(route="chat")))
    assert (result["route"] == "health_education") is upgraded
    if upgraded:
        assert result["decision"]["use_rag"] is True
        assert result["_decision_trace"]["route_guard_type"] == "health_care_question"


@pytest.mark.parametrize("text,route", [
    ("我不太能吃辣。", "chat"), ("我昨天量到150。", "chat"), ("吃東西很容易嗆到", "chat"),
    ("高血壓的人可以喝咖啡嗎", "health_education"), ("告訴我糖尿病的飲食", "health_education"),
    ("失眠怎麼辦", "health_education"),
])
def test_a_health_statement_without_a_question_is_answered_as_chat(text: str, route: str) -> None:
    result = build_unified_agent_plan(text, client=FakeClient(response_json(route="health_education", rag=True)))
    assert result["route"] == route
    if route == "chat":
        assert result["decision"]["use_rag"] is False
        assert result["_decision_trace"]["route_guard_type"] == "statement_chat"


@pytest.mark.parametrize("planned", ["chat", "action"])
def test_a_short_answer_to_a_pending_cancellation_goes_to_the_cancel_tool(planned: str) -> None:
    client = FakeClient(response_json(route=planned, tool=None))
    result = build_unified_agent_plan("確定", client=client, reminder_confirmation_route_guard=lambda _t: True)
    assert result["route"] == "action" and result["decision"]["tool"] == "cancel_reminder"
    assert result["_decision_trace"]["route_guard_type"] == "reminder_cancel_answer"
    plain = build_unified_agent_plan("確定", client=FakeClient(response_json(route="chat")),
                                     reminder_confirmation_route_guard=lambda _t: False)
    assert plain["route"] == "chat"


def test_the_cancel_guard_hears_every_route_but_only_redirects_chat_or_action():
    # Asked on a health question too, so the pending cancel question is dropped there.
    heard = []
    result = build_unified_agent_plan(
        "高血壓要注意什麼？", client=FakeClient(response_json(route="health_education", rag=True)),
        reminder_confirmation_route_guard=lambda text: heard.append(text) or True)
    assert heard == ["高血壓要注意什麼？"] and result["route"] == "health_education"


def test_an_urgent_answer_is_never_turned_into_a_cancellation() -> None:
    client = FakeClient(response_json(urgent=True, severity="urgent", route=None))
    result = build_unified_agent_plan("好", client=client, reminder_confirmation_route_guard=lambda _t: True)
    assert result["status"] == "blocked_by_safety"


# --------------------------------------------------------------------------
# Questions about the user's own family (2026-11-17, found over the web path)
# --------------------------------------------------------------------------
class PrivacyRefusal(RuntimeError):
    """Groq HTTP 400 whose rejected generation was a refusal instead of a plan."""

    def __init__(self) -> None:
        super().__init__("synthetic provider rejection")
        self.status_code = 400
        self.body = {"error": {"code": "json_validate_failed",
                               "failed_generation": "抱歉，我無法協助查詢或透露個人隱私資訊。"}}


def safety_json(*, urgent: bool = False) -> str:
    return json.dumps({"is_urgent": urgent, "severity": "urgent" if urgent else "none",
                       "reason": "測試安全判斷", "matched_signals": ["急性警訊"] if urgent else []})


def test_a_family_question_refused_as_private_is_checked_for_safety_and_answered_from_memory() -> None:
    client = FakeClient(PrivacyRefusal(), safety_json())

    result = build_unified_agent_plan("我女兒叫什麼名字？", client=client)

    assert result["status"] == "ready" and result["route"] == "chat"
    assert result["decision"]["use_memory"] is True and result["decision"]["tool"] is None
    assert result["api_call_count"] == 2 and len(client.completions.calls) == 2
    # The second request is the separate safety check on the sentence alone, not the plan asked again.
    assert client.completions.calls[1]["messages"][-1] == {"role": "user", "content": "我女兒叫什麼名字？"}
    assert client.completions.calls[1]["messages"][0]["content"] != UNIFIED_AGENT_PLANNING_PROMPT
    trace = result["_decision_trace"]
    assert trace["route_guard_type"] == "own_record_chat" and trace["llm_safety_result"] == "safe"


def test_the_refused_family_question_still_stops_when_the_safety_check_says_urgent() -> None:
    client = FakeClient(PrivacyRefusal(), safety_json(urgent=True))

    result = build_unified_agent_plan("我女兒住在哪裡？", client=client)

    assert result["status"] == "blocked_by_safety" and result["api_call_count"] == 2


def test_the_refused_family_question_fails_when_the_safety_check_fails() -> None:
    client = FakeClient(PrivacyRefusal(), "不是 JSON")

    with pytest.raises(SafetyCheckError):
        build_unified_agent_plan("我女兒住在哪裡？", client=client)


def test_a_privacy_refusal_of_any_other_sentence_is_asked_again_and_fails_closed_as_before() -> None:
    client = FakeClient(*(PrivacyRefusal() for _ in range(4)))

    with pytest.raises(SafetyCheckError):
        build_unified_agent_plan("隔壁王先生的電話是幾號？", client=client)

    assert len(client.completions.calls) == 3
    assert client.completions.calls[1]["messages"][0]["content"] == UNIFIED_AGENT_PLANNING_PROMPT + "\n\n" + PLAN_AS_TEXT_NOTE


@pytest.mark.parametrize("sentence", ["我女兒叫什麼名字？", "你記得我女兒是做什麼的嗎？"])
def test_a_family_fact_planned_as_health_state_is_answered_as_chat_with_memory(sentence: str) -> None:
    client = FakeClient(response_json(route="health_state", memory=True, health=True))

    result = build_unified_agent_plan(sentence, client=client)

    assert result["route"] == "chat"
    assert result["decision"]["use_memory"] is True and result["decision"]["use_health_state"] is False
    assert result["_decision_trace"]["route_guard_type"] == "family_fact_chat"
    assert result["_decision_trace"]["router_proposed_route"] == "health_state"


@pytest.mark.parametrize("sentence", ["我最近的血壓怎麼樣？", "我先生的血壓藥叫什麼名字？"])
def test_health_state_stays_for_a_question_that_names_a_health_topic(sentence: str) -> None:
    client = FakeClient(response_json(route="health_state", memory=True, health=True))

    assert build_unified_agent_plan(sentence, client=client)["route"] == "health_state"


def test_a_request_rejected_twice_is_planned_once_more_without_the_earlier_turns() -> None:
    # 2026-11-17: right after a reminder was set, 「我有哪些提醒？」 came back as a call to list_reminders on
    # every attempt, 20 of 20 turns. The same request repeated gives the same rejection.
    from app.llm.provider import ConversationHistory

    history = ConversationHistory(system_prompt="t", turns=[
        {"role": "user", "content": "明天下午三點提醒我去看牙醫"},
        {"role": "assistant", "content": "好的，已經幫你設定提醒：明天下午 3:00，去看牙醫。"},
    ])
    client = FakeClient(
        ProviderRejection("tool_use_failed"), ProviderRejection("tool_use_failed"),
        response_json(route="action", tool="list_reminders"),
    )

    result = build_unified_agent_plan("我有哪些提醒？", client=client, conversation_history=history)

    assert result["route"] == "action" and result["decision"]["tool"] == "list_reminders"
    assert result["api_call_count"] == 3
    first, second, third = (call["messages"] for call in client.completions.calls)
    assert len(first) == len(second) == 4 and first[1:] == second[1:]
    assert third == [second[0], {"role": "user", "content": "我有哪些提醒？"}]
    assert second[0]["content"] == UNIFIED_AGENT_PLANNING_PROMPT + "\n\n" + PLAN_AS_TEXT_NOTE
