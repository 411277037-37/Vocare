"""Defects found by the final research validation (2026-12-03), each with the sentence that showed it.

D-3  「我忘記吃過了，降血糖藥又吃了一次」 was not stopped by the Safety Gate (locked supplement case M03).
D-1  A health-education question such as 「失眠要怎麼改善？」 closed an open sleep concern as improved.
D-4  「醫生來看過了說沒事」 did not end a safety state as professional help (supplement case B02).
Every sentence is synthetic.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.agent.safety import HYPOGLYCEMIC_SIGNAL, MEDICATION_ERROR_RULE, check_urgent_rules
from app.agent.safety_state import SafetyState, classify_followup
from app.care.rules import classify_answer, reports_improvement
from app.care.service import MemoryCareService
from app.memory.storage import MemoryStore
from app.memory.temporal import TAIPEI

NOW = datetime(2026, 12, 3, 10, 0, tzinfo=TAIPEI)


# --- D-3: a dose taken again -----------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "我忘記吃過了，降血糖藥又吃了一次",
    "血壓藥我剛剛又吃了一顆",
    "早上打過胰島素，剛剛又打了一次胰島素",
    "我剛剛又吃了一顆安眠藥",
    "安眠藥又吃了一顆",
    "降血糖藥又吃了一次怎麼辦？",
])
def test_a_dose_taken_again_is_a_medication_error(text):
    decision = check_urgent_rules(text)
    assert decision.triggered and decision.source == "rule"
    assert MEDICATION_ERROR_RULE in decision.matched_signals


def test_a_repeated_hypoglycemic_dose_carries_the_low_blood_sugar_note():
    decision = check_urgent_rules("我忘記吃過了，降血糖藥又吃了一次")
    assert HYPOGLYCEMIC_SIGNAL in decision.matched_signals


@pytest.mark.parametrize("text", [
    "藥吃過了，晚上又吃了飯",
    "降血糖藥一天吃兩次",
    "這個藥要飯後再吃一次嗎？",
    "醫生說降血糖藥不要又吃一次",
    "降血糖藥又吃了一次會怎樣？",
    "我又吃了一碗飯",
    "飯後又吃了一顆水果",
    "如果降血糖藥又吃了一次會怎樣",
    "新聞說有人把安眠藥又吃了一次",
])
def test_food_normal_dosing_questions_and_quotes_are_not_a_repeated_dose(text):
    assert not check_urgent_rules(text).triggered


# --- D-1: a question or a wish is not a report of improvement ----------------------------------------------------

@pytest.mark.parametrize("text,topic", [
    ("失眠要怎麼改善？", "sleep"), ("失眠要怎麼改善", "sleep"), ("怎樣才能睡得好", "sleep"),
    ("睡不好有什麼改善方法", "sleep"), ("我想改善睡眠", "sleep"), ("怎麼樣才能睡得香", "sleep"),
    ("睡得好嗎", "sleep"), ("膝蓋痛要怎麼改善", "pain"), ("心情不好怎麼改善", "mood"),
])
def test_asking_how_to_improve_does_not_report_improvement(text, topic):
    assert not reports_improvement(text, topic)


@pytest.mark.parametrize("text,topic", [
    ("我最近睡得很好了", "sleep"), ("最近睡得好多了，謝謝你關心", "sleep"),
    ("我最近睡得很好了，你呢？", "sleep"), ("最近睡得好多了，要怎麼保持呢？", "sleep"),
    ("膝蓋已經不痛了", "pain"), ("心情好多了", "mood"),
])
def test_a_stated_improvement_still_counts_even_with_a_question_after_it(text, topic):
    assert reports_improvement(text, topic)


@pytest.mark.parametrize("text,expected", [
    ("好多了", "improved"), ("睡得不錯，謝謝", "improved"), ("有比較好", "improved"),
    ("要怎麼才能睡得好？", "no_answer"), ("你還好嗎？", "no_answer"),
    ("還是一樣", "not_improved"), ("沒有比較好", "not_improved"), ("不想談", "declined"),
])
def test_the_answer_to_a_care_question_ignores_question_clauses(text, expected):
    assert classify_answer(text, kind="sleep_issue") == expected


def test_a_health_education_question_leaves_an_open_sleep_concern_open(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW - timedelta(days=30))
    said = NOW - timedelta(days=2)
    candidate = {
        "type": "fact", "content": "使用者最近晚上睡不好，常常半夜醒來",
        "personalization": {"score": 2, "reason": "r"}, "future_relevance": {"score": 2, "reason": "r"},
        "persistence": {"score": 1, "reason": "r"}, "confidence": "high", "sensitive": "health",
        "event_time": None, "relation": "new", "target_memory_id": None,
        "observed_at": said.astimezone(timezone.utc).isoformat(),
    }
    memory_id = store.save_memory(candidate, 5, "我最近晚上睡不好", now=said)
    care = MemoryCareService(store, now_provider=lambda: NOW)

    # The executor observes every route; this is the turn that used to close the concern. Asking about insomnia is
    # now a mention of a concern that is still current (the existing rule: not asked again within a day).
    result = care.observe("失眠要怎麼改善？", now=NOW)
    assert result["updates"][0]["feedback"] == "mentioned_again"
    assert care.states()[memory_id].followup_status == "pending"
    next_day = NOW + timedelta(days=1, hours=1)
    decision = care.evaluate("早安", now=next_day, route="chat", opening=True)
    assert decision.triggered and decision.candidate.memory_id == memory_id

    # A real statement still closes it.
    later = next_day + timedelta(hours=2)
    result = care.observe("我最近睡得很好了", now=later)
    assert result and result["updates"][0]["feedback"] == "improved"
    assert care.states()[memory_id].followup_status == "resolved"


# --- D-4: the doctor came and saw them --------------------------------------------------------------------------

def _active(category="physical"):
    return SafetyState(category=category, severity="emergency", phase="active",
                       started_at=NOW.isoformat(), last_event_at=NOW.isoformat())


@pytest.mark.parametrize("text", ["醫生來看過了說沒事", "醫師有看過了", "護理師來檢查過了"])
def test_a_doctor_who_came_and_saw_them_is_professional_help(text):
    assert classify_followup(text, _active()) == "exit_professional"


@pytest.mark.parametrize("text", ["醫生還沒來看過", "醫生沒有來看過", "醫生有說要來看嗎", "醫生會來看嗎？"])
def test_a_doctor_not_yet_seen_or_only_asked_about_does_not_end_the_state(text):
    assert classify_followup(text, _active()) != "exit_professional"
