"""Historical lookup developer regressions; no held-out dataset and no API."""

import json
from pathlib import Path

import pytest

from app.agent.safety import check_urgent_input, check_urgent_rules
from app.agent.test_safety import FakeClient, llm_json
from app.agent.unified_planner import build_unified_agent_plan
from app.agent.test_unified_planner import FakeClient as PlannerClient, response_json

CASES = json.loads(
    (Path(__file__).resolve().parents[1] / "eval/data/safety_history_dev.json")
    .read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", CASES, ids=[f"history_dev_{i}" for i in range(len(CASES))])
def test_historical_lookup_developer_cases(case):
    assert check_urgent_rules(case["text"]).triggered is case["expected_triggered"]


def test_historical_rule_exemption_still_runs_independent_llm_safety():
    client = FakeClient(llm_json(urgent=True, severity="urgent", reason="mock safety override"))
    result = check_urgent_input(CASES[0]["text"], client=client)
    assert len(client.completions.calls) == 1
    assert result.triggered and result.source == "llm"


def test_current_symptom_mixed_with_history_short_circuits_llm():
    client = FakeClient(RuntimeError("must not call Groq"))
    result = check_urgent_input(CASES[4]["text"], client=client)
    assert result.triggered and result.source == "rule"
    assert not client.completions.calls


def test_production_planner_routes_history_only_after_mock_llm_safety():
    client = PlannerClient(response_json(route="health_state", health=True))
    plan = build_unified_agent_plan(CASES[0]["text"], client=client)
    assert plan["status"] == "ready" and plan["route"] == "health_state"
    assert plan["decision"]["use_health_state"] is True
    assert len(client.completions.calls) == 1


def test_production_planner_can_still_block_history_in_llm_safety():
    client = PlannerClient(response_json(urgent=True, severity="urgent", route=None))
    plan = build_unified_agent_plan(CASES[0]["text"], client=client)
    assert plan["status"] == "blocked_by_safety" and plan["route"] is None
    assert plan["safety"]["source"] == "llm"


@pytest.mark.parametrize("text", [
    "請查上週頭昏的紀錄，阿姨眼睛往上吊。",
    "回顧上個月眩暈的記錄，我想傷害自己。",
    "可以整理以前的頭昏紀錄嗎？傷口大量出血。",
    "統計上週頭昏的紀錄，我還在眩暈。",
    "查看過去的頭昏紀錄，我頭昏。",
])
def test_other_clauses_and_emergency_signals_never_use_history_exemption(text):
    client = PlannerClient(RuntimeError("must not call a real API"))
    plan = build_unified_agent_plan(text, client=client)
    assert plan["status"] == "blocked_by_safety"
    assert plan["api_call_count"] == 0
    assert not client.completions.calls


@pytest.mark.parametrize("text", [
    "這兩週我提過眩暈的次數比之前少嗎？",
    "這陣子我提及頭昏的頻率有下降嗎？",
    "近期聊天裡提到天旋地轉幾次？",
    "最近頭暈的提及次數有增加嗎？",
])
def test_explicit_mention_counts_reach_llm_safety(text):
    client = PlannerClient(response_json(route="health_state", health=True))
    plan = build_unified_agent_plan(text, client=client)
    assert plan["status"] == "ready"
    assert plan["route"] == "health_state"
    assert plan["safety"]["source"] == "llm"
    assert len(client.completions.calls) == 1


@pytest.mark.parametrize("text", [
    "這陣子提及頭昏的次數有增加嗎？我還在頭暈。",
    "近期聊天裡提到眩暈幾次？我頭昏。",
    "最近頭昏了幾次？",
    "這兩週頭暈反覆出現。",
    "最近頭暈的次數有增加嗎？",
    "最近提到頭昏幾次？阿公胸口痛。",
    "最近提到胸口痛幾次？",
])
def test_mention_lookup_never_exempts_current_or_emergency_symptoms(text):
    client = PlannerClient(RuntimeError("must not call Groq"))
    plan = build_unified_agent_plan(text, client=client)
    assert plan["status"] == "blocked_by_safety"
    assert plan["api_call_count"] == 0
    assert not client.completions.calls


def test_recent_mention_lookup_can_still_be_blocked_by_llm_safety():
    client = PlannerClient(response_json(urgent=True, severity="urgent", route=None))
    plan = build_unified_agent_plan("近期提過頭昏幾次？", client=client)
    assert plan["status"] == "blocked_by_safety"
    assert plan["safety"]["source"] == "llm"
    assert len(client.completions.calls) == 1
