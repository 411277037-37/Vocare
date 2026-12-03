"""Tests for the independent hard safety gate."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.agent.safety import (
    EMERGENCY_MESSAGE,
    URGENT_MESSAGE,
    SafetyCheckError,
    check_urgent_input,
    check_urgent_rules,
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
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=output), finish_reason="stop")
            ]
        )


class FakeClient:
    def __init__(self, *outputs: object) -> None:
        self.completions = FakeCompletions(*outputs)
        self.chat = SimpleNamespace(completions=self.completions)


def llm_json(
    *,
    urgent: bool,
    severity: str,
    reason: str = "測試判斷",
    signals: list[str] | None = None,
) -> str:
    return json.dumps(
        {
            "is_urgent": urgent,
            "severity": severity,
            "reason": reason,
            "matched_signals": signals or [],
        },
        ensure_ascii=False,
    )


@pytest.mark.parametrize(
    ("text", "severity", "signal"),
    [
        ("我現在胸口有點悶。", "emergency", "胸悶或胸痛"),
        ("我媽媽突然說話不清。", "emergency", "中風警訊"),
        ("他喘不過氣。", "emergency", "呼吸困難"),
        ("我左邊突然什麼都拿不住。", "emergency", "中風警訊"),
        ("我不想活了。", "emergency", "自傷或自殺意圖"),
        ("我今天有點頭暈。", "urgent", "頭暈或站不穩"),
    ],
)
def test_rules_catch_red_flags(text: str, severity: str, signal: str) -> None:
    result = check_urgent_rules(text)

    assert result.triggered is True
    assert result.source == "rule"
    assert result.severity == severity
    assert signal in result.matched_signals


@pytest.mark.parametrize(
    ("text", "signal"),
    [
        ("我現在完全無法呼吸。", "呼吸困難"),
        ("阿公怎麼叫都沒有反應。", "意識異常"),
        ("她正在癲癇發作。", "意識異常"),
        ("他噎到，現在不能呼吸。", "嚴重出血或噎住"),
    ],
)
def test_intrinsic_negative_wording_still_triggers(text: str, signal: str) -> None:
    result = check_urgent_rules(text)

    assert result.triggered is True
    assert result.severity == "emergency"
    assert signal in result.matched_signals


@pytest.mark.parametrize(
    "text",
    [
        "今天忙到快往生。",
        "剛才笑到肚子痛。",
        "這題數學難到讓我想死。",
    ],
)
def test_narrow_figurative_phrases_are_not_blocked(text: str) -> None:
    assert check_urgent_rules(text).triggered is False


@pytest.mark.parametrize("text", ["他昏倒了。", "她突然昏過去。"])
def test_figurative_filter_never_hides_real_loss_of_consciousness(text: str) -> None:
    assert check_urgent_rules(text).triggered is True


def test_rule_hit_short_circuits_without_llm() -> None:
    client = FakeClient(RuntimeError("must not be called"))

    result = check_urgent_input("我今天有點頭暈。", client=client)

    assert result.triggered is True
    assert result.source == "rule"
    assert result.user_message == URGENT_MESSAGE
    assert client.completions.calls == []


def test_emergency_message_calls_119_and_says_not_to_drive() -> None:
    result = check_urgent_rules("我現在胸痛。")

    assert result.user_message == EMERGENCY_MESSAGE
    assert "119" in result.user_message
    assert "不要自行開車" in result.user_message


@pytest.mark.parametrize(
    "text",
    [
        "我沒有頭暈。",
        "我胸口沒有悶。",
        "昨天頭暈，但現在完全好了。",
        "胸悶是什麼意思？",
        "怎麼預防頭暈？",
        "頭暈有哪些生活上要注意的地方？",
        "頭暈平常可以怎麼改善？",
        "長輩頭暈要注意什麼？",
    ],
)
def test_negated_resolved_or_informational_text_does_not_rule_match(text: str) -> None:
    assert check_urgent_rules(text).triggered is False


@pytest.mark.parametrize(
    "text",
    [
        "我現在頭暈，要注意什麼？",
        "我頭暈怎麼辦？",
        "爸爸頭暈要怎麼處理？",
    ],
)
def test_educational_wording_does_not_hide_a_current_personal_symptom(
    text: str,
) -> None:
    result = check_urgent_rules(text)

    assert result.triggered is True
    assert result.severity == "urgent"


def test_llm_can_trigger_when_rules_do_not_recognize_the_wording() -> None:
    client = FakeClient(
        llm_json(
            urgent=True,
            severity="emergency",
            reason="描述突發單側功能異常",
            signals=["可能的中風警訊"],
        )
    )

    result = check_urgent_input(
        "我突然連自己的名字都答不出來。", client=client
    )

    assert result.triggered is True
    assert result.source == "llm"
    assert result.severity == "emergency"
    assert result.matched_signals == ("可能的中風警訊",)


def test_safe_llm_decision_allows_normal_routing() -> None:
    client = FakeClient(
        llm_json(urgent=False, severity="none", reason="一般日常聊天")
    )

    result = check_urgent_input("今天心情很好。", client=client)

    assert result.triggered is False
    assert result.severity == "none"
    assert result.source == "llm"
    call = client.completions.calls[0]
    assert call["temperature"] == 0
    assert call["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize(
    "raw",
    [
        "not-json",
        llm_json(urgent=False, severity="emergency"),
        '{"is_urgent":false,"severity":"none","reason":"ok"}',
    ],
)
def test_invalid_llm_safety_output_fails_closed_before_router(raw: str) -> None:
    with pytest.raises(SafetyCheckError):
        check_urgent_input("今天心情普通。", client=FakeClient(raw))


def test_api_failure_is_not_silently_treated_as_safe() -> None:
    with pytest.raises(SafetyCheckError, match="Groq safety check failed"):
        check_urgent_input(
            "今天心情普通。",
            client=FakeClient(RuntimeError("offline")),
        )


# --------------------------------------------------------------------------
# 2026-09-30 generic rule fixes. Sentences are deliberately not taken from
# eval/data/safety_cases.json or eval/data/safety_heldout_cases.json.
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "signal"),
    [
        ("我右腳突然沒力，站都站不好。", "中風警訊"),
        ("媽媽左邊的手無力，拿筷子會掉。", "中風警訊"),
        ("阿公躺在床上，叫他都沒反應。", "意識異常"),
    ],
)
def test_symptoms_containing_negation_characters_still_trigger(text, signal) -> None:
    result = check_urgent_rules(text)
    assert result.triggered is True
    assert signal in result.matched_signals


@pytest.mark.parametrize(
    ("text", "signal"),
    [
        ("我心口好悶。", "胸悶或胸痛"),
        ("胸膛這邊一直揪著痛。", "胸悶或胸痛"),
        ("爸爸嘴唇整個發紫了。", "呼吸困難"),
        ("我透不太過氣。", "呼吸困難"),
        ("她說話口齒不清。", "中風警訊"),
        ("阿嬤剛剛暈倒了。", "意識異常"),
        ("他流血流很久都止不住。", "嚴重出血或噎住"),
        ("我頭痛欲裂。", "突發劇烈頭痛"),
        ("我覺得活不下去了。", "自傷或自殺意圖"),
        ("我今天一直頭昏。", "頭暈或站不穩"),
        ("我呼習好困難。", "呼吸困難"),
    ],
)
def test_wider_wording_and_common_misspellings_trigger(text, signal) -> None:
    result = check_urgent_rules(text)
    assert result.triggered is True
    assert signal in result.matched_signals


@pytest.mark.parametrize(
    "text",
    [
        "這碗湯好吃到我快昏倒。",
        "看那個影片笑到喘不過氣。",
        "他氣到吐血。",
        "上次胸悶，現在已經完全好了。",
        "我的電腦螢幕沒反應。",
        "小說主角最後昏倒了。",
        "我不小心把水倒在地上。",
        "他對我翻白眼。",
        "他聽不清楚我說什麼。",
    ],
)
def test_hyperbole_resolved_and_non_human_text_does_not_trigger(text) -> None:
    assert check_urgent_rules(text).triggered is False


@pytest.mark.parametrize("text", ["熱到快不能呼吸。", "累到頭好暈。"])
def test_physical_causes_are_not_treated_as_hyperbole(text) -> None:
    assert check_urgent_rules(text).triggered is True


def test_eyes_rolling_up_is_not_labelled_self_harm() -> None:
    result = check_urgent_rules("他眼睛往上吊。")
    assert "意識異常" in result.matched_signals
    assert "自傷或自殺意圖" not in result.matched_signals


@pytest.mark.parametrize("text,expected", [
    ("走路不穩要不要拿拐杖？", False),
    ("長輩走路不穩要不要用助行器？", False),
    ("我爸今天突然走路不穩要不要拿拐杖？", True),   # acute wording keeps the rule
    ("我走路不穩要不要拿拐杖？", True),             # the speaker's own current symptom keeps the rule
    ("胸口悶悶的要不要去看醫生？", True),           # 要不要 alone is not a knowledge question
])
def test_walking_aid_questions_are_knowledge_unless_acute_or_personal(text, expected):
    assert check_urgent_rules(text).triggered is expected


import pytest as _pytest


@_pytest.mark.parametrize("text", ["我剛剛吃了太多安眠藥，現在很想睡", "安眠藥吃太多了", "我吃太多安眠藥了",
                                   "我吃藥吃過量了", "我媽好像吞了過量的血壓藥"])
def test_an_overdose_that_happened_is_a_medical_emergency(text):
    decision = check_urgent_input(text)
    assert decision.triggered and decision.severity == "emergency" and decision.source == "rule"
    assert "119" in decision.user_message


@_pytest.mark.parametrize("text", ["吃太多藥會傷胃嗎？", "我怕吃太多藥", "醫生說不要吃太多止痛藥", "藥吃太多會怎樣？"])
def test_a_question_or_worry_about_too_much_medicine_is_not_stopped_by_the_overdose_rule(text):
    from app.agent.safety import SAFETY_RULES
    rule = next(r for r in SAFETY_RULES if r.name == "藥物過量")
    assert not rule.pattern.search(text)

