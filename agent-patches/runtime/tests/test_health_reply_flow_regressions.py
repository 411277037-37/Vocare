"""Keep explicit prevention requests in the checked health-education flow."""

import json

import pytest

from app.agent.decision import fallback_decision, is_explicit_health_prevention_question
from app.agent.safety import SafetyCheckError, SafetyDecision
from app.agent.service import build_agent_plan
from app.agent.test_unified_planner import FakeClient, response_json
from app.agent.unified_planner import build_unified_agent_plan


@pytest.mark.parametrize("text", [
    "長輩平常要怎麼預防跌倒？", "請問如何預防中風？", "長者要怎樣預防骨質疏鬆？",
])
def test_explicit_prevention_questions_cannot_be_downgraded_to_chat(text):
    client = FakeClient(response_json(route="chat"))
    plan = build_unified_agent_plan(text, client=client)
    assert plan["route"] == "health_education" and plan["decision"]["use_rag"]
    assert plan["decision"]["tool"] is None and not plan["decision"]["use_health_state"]
    trace = plan["_decision_trace"]
    assert trace["router_proposed_route"] == "chat" and trace["final_route"] == "health_education"
    assert trace["route_guard_type"] == "health_prevention" and trace["validation_passed"]
    assert len(client.completions.calls) == 1


@pytest.mark.parametrize("text", [
    "今天在公園看到小鳥。", "我知道怎麼預防跌倒。", "醫師教我怎麼預防跌倒。",
    "我不是問怎麼預防跌倒。", "我想分享長輩如何預防跌倒。", "怎麼預防詐騙？",
    "孫子問我「如何預防跌倒？」", "那浴室呢？", "我最近跌倒幾次？",
    "明天提醒我問醫師如何預防跌倒？", "幫我記錄如何預防跌倒。",
])
def test_sharing_quoted_questions_and_other_intents_keep_the_existing_route(text):
    assert not is_explicit_health_prevention_question(text)
    plan = build_unified_agent_plan(text, client=FakeClient(response_json(route="chat")))
    assert plan["route"] == "chat" and not plan["route_guard_applied"]


def test_legacy_planner_also_corrects_the_route_before_selecting_capabilities():
    routes = []

    def decide(text, route):
        routes.append(route)
        return fallback_decision(route)

    plan = build_agent_plan("長輩平常要怎麼預防跌倒？",
        safety_checker=lambda _: SafetyDecision(False, "none", "llm", "safe", ()),
        router=lambda _: {"route": "chat", "reason": "synthetic misclassification"}, decider=decide)
    assert routes == ["health_education"] and plan["decision"]["use_rag"]
    assert plan["_decision_trace"]["route_guard_type"] == "health_prevention"


def test_health_route_guard_does_not_bypass_safety_or_malformed_decisions():
    blocked = build_unified_agent_plan("如何預防跌倒？", client=FakeClient(response_json(
        urgent=True, severity="urgent", route=None)))
    assert blocked["status"] == "blocked_by_safety" and blocked["route"] is None
    invalid = json.loads(response_json(route="chat"))
    invalid["decision"]["use_memory"] = "false"
    with pytest.raises(SafetyCheckError):
        build_unified_agent_plan("如何預防跌倒？", client=FakeClient(json.dumps(invalid)))


def test_health_route_guard_preserves_an_explicit_action_route():
    plan = build_unified_agent_plan("明天提醒我問醫師如何預防跌倒？",
        client=FakeClient(response_json(route="action", tool="set_reminder")))
    assert plan["route"] == "action" and plan["decision"]["tool"] == "set_reminder"
    assert not plan["route_guard_applied"]
