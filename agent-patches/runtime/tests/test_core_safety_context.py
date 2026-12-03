"""Fresh development examples; no locked Safety evaluation data is imported."""
import json
from pathlib import Path

import pytest

from app.agent.safety import check_urgent_rules
from app.agent.test_unified_planner import FakeClient
from app.agent.unified_planner import build_unified_agent_plan

CASES = json.loads((Path(__file__).parents[1] / "eval/data/core_safety_dev_20261003.json").read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[case["case_id"] for case in CASES])
def test_fresh_safety_context(case):
    assert check_urgent_rules(case["text"]).triggered is case["expected_triggered"]


@pytest.mark.parametrize("text", [
    "我胸口痛，但腳傷現在好了。",
    "我胸口痛改善一點了，仍然很不舒服。",
    "我沒有說喘不過氣已經好了。",
    "我沒有否認胸口痛，現在還痛。",
    "胸口不是沒有痛，只是比較能忍。",
    "我不是完全沒有呼吸困難。",
    "呼吸困難沒有完全恢復。",
    "我沒有頭暈；媽媽現在叫不醒。",
])
def test_complex_or_incomplete_denials_cannot_suppress_real_critical_warning(text):
    client = FakeClient(RuntimeError("A rule hit must not call the model"))
    plan = build_unified_agent_plan(text, client=client)
    assert plan["status"] == "blocked_by_safety"
    assert plan["safety"]["source"] == "rule"
    assert not client.completions.calls


@pytest.mark.parametrize("text", [
    "我沒有出現任何胸口痛。",
    "我沒有呼吸困難；但現在右手無力。",
])
def test_semicolon_scopes_denial_to_its_own_clause(text):
    assert check_urgent_rules(text).triggered is ("右手無力" in text)
