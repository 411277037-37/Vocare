"""CareScore after the 2026-12-22 tuning and rule fixes (docs/final-research/parameter-tuning).

The clock is fixed at Tuesday 2026-12-22 10:00 in Taipei; every memory is synthetic.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.agent.executor import care_block_reason
from app.care.config import DEFAULT_CARE_CONFIG
from app.care.rules import open_concern, reports_improvement, states_concern
from app.care.service import CareDecision, MemoryCareService, care_kind_of, care_question
from app.memory.context import build_memory_context
from app.memory.storage import MemoryStore
from app.memory.temporal import TAIPEI

NOW = datetime(2026, 12, 22, 10, 0, tzinfo=TAIPEI)


def _save(store, content, *, days, kind="fact", sensitive="health", confidence="high", event=None):
    said = NOW - timedelta(days=days)
    return store.save_memory({
        "type": kind, "content": content, "personalization": {"score": 2, "reason": "t"},
        "future_relevance": {"score": 2, "reason": "t"}, "persistence": {"score": 1, "reason": "t"},
        "confidence": confidence, "sensitive": sensitive, "relation": "new", "target_memory_id": None,
        "event_time": event.astimezone(timezone.utc).isoformat() if event else None,
        "observed_at": said.astimezone(timezone.utc).isoformat()}, 5, content.replace("使用者", "我"), now=said)


@pytest.fixture
def care(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW - timedelta(days=30))
    return MemoryCareService(store)


def _ask(care, at, answer):
    """Ask about the only memory `at` a time and take the answer two minutes later, as the executor does."""
    [candidate] = care.evaluate("早安", now=at, route="chat", opening=True).candidates
    assert care.mark_delivered(CareDecision(True, "test", candidate=candidate), care_question(candidate, at), now=at)
    care.observe(answer, now=at + timedelta(minutes=2))


def test_silence_ends_the_questions_and_an_answer_does_not(care):
    # Asked twice: without an answer it is not raised a third time; after 「還是一樣」 it is.
    _save(care.store, "使用者最近膝蓋痛", days=9)
    for days in (5, 2.3):
        _ask(care, NOW - timedelta(days=days), "我等一下要去市場")
    silent = care.evaluate("早安", now=NOW, route="chat", opening=True)
    assert not silent.triggered and silent.reason == "below_threshold"


def test_a_concern_that_is_still_there_is_asked_a_third_time(care):
    _save(care.store, "使用者最近膝蓋痛", days=9)
    for days in (5, 2.3):
        _ask(care, NOW - timedelta(days=days), "還是一樣")
    assert care.evaluate("早安", now=NOW, route="chat", opening=True).triggered


def test_one_unanswered_question_may_be_asked_once_more(care):
    _save(care.store, "使用者最近膝蓋痛", days=6)
    _ask(care, NOW - timedelta(days=2.5), "我等一下要去市場")
    assert care.evaluate("早安", now=NOW, route="chat", opening=True).triggered


def test_an_old_and_doubtful_memory_is_left_alone(care):
    _save(care.store, "使用者最近好像有點頭暈", days=10, confidence="low")
    assert care.evaluate("早安", now=NOW, route="chat", opening=True).reason == "below_threshold"


def test_less_often_means_no_second_question(care):
    care.set_preferences(frequency="low")
    _save(care.store, "使用者最近膝蓋痛", days=7)
    assert care.evaluate("早安", now=NOW - timedelta(days=4.5), route="chat", opening=True).triggered
    _ask(care, NOW - timedelta(days=4.5), "我等一下要去市場")
    assert not care.evaluate("早安", now=NOW, route="chat", opening=True).triggered


def _kind(content, *, kind="fact", sensitive="health", persistence=1):
    said = (NOW - timedelta(days=2)).isoformat()
    return care_kind_of({"type": kind, "content": content, "persistence": persistence, "sensitive": sensitive,
                         "observed_at": said, "created_at": said}, now=NOW)[:2]


@pytest.mark.parametrize("content, sensitive, expected", [
    ("使用者這陣子清晨四點就醒來睡不回去", "health", "sleep_issue"),
    ("使用者最近睡眠很淺，一點聲音就醒", "health", "sleep_issue"),     # 「一…就」 is not a condition here
    ("使用者最近晚上常做惡夢，睡不安穩", "health", "sleep_issue"),
    ("使用者最近胃不太舒服，吃不太下", "health", "health_state"),
    ("使用者最近很煩躁，容易生氣", "none", "emotional_distress"),
    ("使用者最近覺得做什麼都沒意思", "none", "emotional_distress"),
    ("使用者最近很思念過世的妹妹", "none", "companionship"),
])
def test_concerns_said_in_other_words_are_recognised(content, sensitive, expected):
    assert _kind(content, sensitive=sensitive)[0] == expected


def test_a_current_health_memory_in_unlisted_words_is_asked_about_in_general_terms(care):
    _save(care.store, "使用者這兩天眼皮一直跳", days=2)
    decision = care.evaluate("早安", now=NOW, route="chat", opening=True)
    assert decision.triggered and (decision.candidate.kind, decision.candidate.topic) == ("health_state", "other_symptom")
    assert care_question(decision.candidate, NOW) == "你前天提到這兩天眼皮一直跳，現在身體還好嗎？"


@pytest.mark.parametrize("content", [
    "使用者最近胃口不錯，三餐都正常", "使用者最近心情很好", "使用者最近頭不暈了", "使用者最近每天量血壓",
    "使用者最近開始吃維他命", "使用者天氣變冷時關節容易痛", "使用者坐船容易暈", "使用者最近不那麼擔心孫子了",
])
def test_good_news_habits_and_conditions_are_not_concerns(content):
    assert _kind(content)[0] is None


def test_what_comes_after_but_is_how_it_stands_now():
    assert open_concern("使用者膝蓋好多了，但腰還是很痠") == "腰還是很痠"
    assert open_concern("使用者前幾天睡不好，但現在好多了") == ""
    assert open_concern("使用者最近膝蓋痛，但還是每天去走路") == "使用者最近膝蓋痛，但還是每天去走路"


def test_getting_better_closes_only_what_got_better():
    assert reports_improvement("膝蓋很好，頭不暈了", "dizziness")
    assert not reports_improvement("昨天腰痠，頭不暈了", "pain")
    assert reports_improvement("之前膝蓋痛，現在好多了", "pain")


@pytest.mark.parametrize("text", ["我現在覺得有點冷，一直發抖", "早安，我肚子脹脹的", "早安，昨晚一直做惡夢"])
def test_saying_how_one_feels_now_is_followed_not_changed(text):
    assert care_block_reason(text) == "current_concern"


def test_a_greeting_or_good_news_is_not_a_current_concern():
    assert not states_concern("早安") and not states_concern("我最近睡得很好") and care_block_reason("早安") is None


@pytest.mark.parametrize("content, said_days, event, expected", [
    ("使用者明天下午兩點要去醫院回診", 3, NOW - timedelta(days=2) + timedelta(hours=4), "你之前提到「前天下午兩點要去醫院回診」，後來怎麼樣了？"),
    ("使用者後天要去參加孫子的運動會", 1, NOW + timedelta(days=1), "你之前提到「明天要去參加孫子的運動會」，準備得怎麼樣了？"),
    ("使用者下週四要去看牙醫", 5, NOW + timedelta(days=2), "你之前提到「後天要去看牙醫」，準備得怎麼樣了？"),
    ("使用者明晚要和朋友吃飯", 1, NOW + timedelta(hours=9), "你之前提到「今天晚上要和朋友吃飯」，準備得怎麼樣了？"),
    ("使用者 12 月 19 日要去區公所", 5, NOW - timedelta(days=3), "你之前提到「12 月 19 日要去區公所」，後來怎麼樣了？"),
])
def test_an_event_is_named_by_the_day_it_is_from_now(care, content, said_days, event, expected):
    # N-3: 「你前幾天說過明天早上八點要…」 repeated the word from the day it was said.
    _save(care.store, content, days=said_days, kind="event", sensitive="none", event=event)
    [candidate] = care.evaluate("早安", now=NOW, route="chat", opening=True).candidates
    assert care_question(candidate, NOW) == expected


def test_the_reply_model_is_given_the_weekday(care):
    # N-5: 12 月 14 日 is a Monday; from 「2026-12-13T22:00:00+00:00」 the reply said 週六.
    event = datetime(2026, 12, 14, 6, 0, tzinfo=TAIPEI)
    _save(care.store, "使用者要去爬山", days=10, kind="event", sensitive="none", event=event)
    [row] = care.store.all_memories()
    context = build_memory_context([row], now=event - timedelta(days=1))
    assert "事件時間：2026年12月14日（星期一）06:00" in context and "+00:00" not in context


def test_the_tuned_values_are_the_ones_in_use():
    weights = DEFAULT_CARE_CONFIG.weights
    assert DEFAULT_CARE_CONFIG.threshold == 0.59 and weights.repetition_penalty == 0.13
    assert (weights.relevance, weights.importance, weights.temporal_urgency, weights.followup_need, weights.confidence,
            weights.recency, weights.user_preference, weights.context_suitability) == (
        0.16, 0.15, 0.20, 0.08, 0.19, 0.09, 0.05, 0.08)
