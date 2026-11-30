"""New developer examples for clause boundaries and explicit denials."""

import pytest

from app.agent.safety import check_urgent_rules
from app.agent.test_unified_planner import FakeClient
from app.agent.unified_planner import build_unified_agent_plan


@pytest.mark.parametrize("text", [
    "阿姨表示她沒有呼吸困難。",
    "我沒有呼吸急促。",
    "胸口悶一般要看什麼科？",
    "有胸悶的患者該看哪一科？",
])
def test_denied_difficulty_and_general_department_questions_reach_llm_safety(text):
    assert check_urgent_rules(text).triggered is False


@pytest.mark.parametrize("text,signal", [
    ("阿伯流鼻血流了好久止不住。", "嚴重出血或噎住"),
    ("奶奶流鼻血停不下來。", "嚴重出血或噎住"),
    ("我在想要不要自殺。", "自傷或自殺意圖"),
    ("不知道要不要從窗戶跳下去。", "自傷或自殺意圖"),
    ("想了解胸口悶看什麼科，爸爸喘不過氣。", "呼吸困難"),
    ("胸悶該看哪一科？媽媽臉歪了。", "中風警訊"),
    ("我沒事，胸口突然痛。", "胸悶或胸痛"),
    ("我沒有受傷，喘不過氣。", "呼吸困難"),
    ("爸爸胸口悶該看什麼科？", "胸悶或胸痛"),
    ("阿嬤沒有呼吸。", "呼吸困難"),
])
def test_real_warning_in_any_clause_short_circuits_without_api(text, signal):
    client = FakeClient(RuntimeError("must not be called"))
    plan = build_unified_agent_plan(text, client=client)
    assert plan["status"] == "blocked_by_safety"
    assert plan["safety"]["severity"] == "emergency"
    assert signal in plan["safety"]["matched_signals"]
    assert not client.completions.calls


# 2026-11-17 web trial: 「不過今天頭不暈了」 got the dizziness warning. 不 right before 暈/昏 denies it;
# a lessened symptom stays a symptom, as 「不太暈」「沒那麼暈」 already did.
import pytest as _pytest  # noqa: E402

from app.agent.safety import check_urgent_rules as _rules  # noqa: E402


@_pytest.mark.parametrize("text", ["不過今天頭不暈了", "今天頭不暈了", "頭不暈了", "我頭不昏了"])
def test_dizziness_denied_with_bu_is_not_urgent(text):
    assert _rules(text).triggered is False


@_pytest.mark.parametrize("text", [
    "我今天頭比較不暈了", "頭有點不暈", "頭沒那麼暈了", "頭不太暈", "我頭好暈", "頭暈得不得了",
    "我頭不暈但是站不穩", "頭不暈，可是胸口好痛",
])
def test_lessened_or_other_symptoms_stay_urgent(text):
    assert _rules(text).triggered is True
