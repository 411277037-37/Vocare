"""N-1 and N-2 (2026-12-03): the third-stage 14-day persona simulation's cases as regression tests, plus the
owner's control (correct, delete, block re-saving, pause) over a life-event memory. Synthetic; no real model.

The independent N-1 / N-2 test items are not here: they were written and labelled by models and locked before this
fix (research branch, evaluation/release/data/n12_v1.json) and are scored with the real models there.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.agent.decision import (
    asks_own_fact,
    asks_own_non_health_fact,
    asks_personal_recall,
    enforce_reminiscence_memory,
)
from app.agent.prompts import AGENT_FINAL_RESPONSE_PROMPT
from app.agent.unified_planner import build_unified_agent_plan
from app.memory.temporal import expires_at_for, is_lasting_life_event, memory_layer
from tests.test_memory import _candidate
from tests.test_memory_policy import NOW, extract, stores  # noqa: F401 - the fixture is used by name

from app.agent.test_unified_planner import FakeClient, response_json

# --- N-1 ----------------------------------------------------------------------------------------------------------

# The seven recall questions of the 14-day simulation that got no Memory because the planner chose none.
SIMULATION_MISSES = [
    "我現在比較喜歡聽誰的歌？", "我早上幾點去打太極？", "我現在什麼時候去公園？", "我住在哪裡？",
    "我晚上都看什麼？", "我現在早餐吃什麼？", "我現在什麼時候去教會？",
]
OWN_FACT_QUESTIONS = [
    "我年輕時在哪裡工作？", "我今年幾歲啊", "我以前是做什麼的？", "我最愛吃什麼？", "我家住哪一區？",
    "我是什麼時候退休的？", "我平常都幾點起床？", "我以前在哪裡當兵？",
]
# Second round (R2): wordings the first rule missed on the v1 items, which became development data.
SECOND_ROUND = [
    "我家在台北哪一個區？", "哪種蔬菜我是絕對不碰的？", "我老婆是福建哪裡人？", "我到週三去哪裡活動？",
    "我常哼的那位歌星是誰？", "我哥哥家是在台南哪個區？", "我退伍後回嘉義做什麼工作？",
]
NOT_ABOUT_WHAT_WAS_SAID = [
    "我可以吃什麼水果？", "我晚上睡不著該怎麼辦？", "我最近膝蓋痛，要不要看醫生？", "台北101有多高？",
    "高血壓要注意什麼？", "我想聽歌", "我今天很累", "我早上吃了稀飯", "怎麼泡茶比較好喝？",
    "孫子幾歲可以自己坐公車？", "我要怎麼用手機打視訊？", "早上做什麼運動比較適合我？",
    "我想知道中秋節是哪一天", "請問我們這裡幾點有公車？", "幫我查台北到高雄要多久", "我為什麼最近一直頭暈？",
]


@pytest.mark.parametrize("text", SIMULATION_MISSES + OWN_FACT_QUESTIONS + SECOND_ROUND)
def test_a_question_about_oneself_is_a_personal_recall(text):
    assert asks_own_fact(text) and asks_personal_recall(text)


@pytest.mark.parametrize("text", NOT_ABOUT_WHAT_WAS_SAID)
def test_advice_general_questions_and_statements_are_not(text):
    assert not asks_own_fact(text)


@pytest.mark.parametrize("text", SIMULATION_MISSES)
def test_the_chat_route_then_reads_memory_although_the_planner_chose_none(text):
    decision = {"use_memory": False, "use_health_state": False, "use_rag": False, "tool": None, "reason": "聊天"}
    result = enforce_reminiscence_memory(text, "chat", decision)
    assert result["use_memory"] is True and "自己的事" in result["reason"]
    # Other routes are left as planned.
    health = {"use_memory": False, "use_health_state": True, "use_rag": False, "tool": None, "reason": "健康"}
    assert enforce_reminiscence_memory(text, "health_state", health) == health


def test_an_own_life_question_planned_as_a_health_reading_is_answered_from_memory():
    # 14-day simulation, P5 day 14: 「我年輕時在哪裡工作？」 was planned as health_state and answered 「沒有記錄」.
    client = FakeClient(response_json(route="health_state", health=True))
    result = build_unified_agent_plan("我年輕時在哪裡工作？", client=client)
    assert result["route"] == "chat" and result["decision"]["use_memory"] is True
    assert result["decision"]["use_health_state"] is False


def test_an_own_question_with_a_health_word_keeps_its_health_route():
    assert not asks_own_non_health_fact("我每天早上要吃什麼藥？")
    client = FakeClient(response_json(route="health_state", health=True))
    result = build_unified_agent_plan("我每天早上要吃什麼藥？", client=client)
    assert result["route"] == "health_state"


def test_the_reply_is_told_not_to_guess_what_memory_does_not_hold():
    assert "記憶中沒有答案時" in AGENT_FINAL_RESPONSE_PROMPT and "不要猜測或編造" in AGENT_FINAL_RESPONSE_PROMPT


# --- N-2 ----------------------------------------------------------------------------------------------------------

SAID = datetime(2026, 12, 7, 9, tzinfo=timezone(timedelta(hours=8)))


def _expiry(content, *, kind="fact", persistence=0, event_time=None):
    candidate = {"type": kind, "content": content, "event_time": event_time, "sensitive": "none"}
    return expires_at_for(candidate, persistence=persistence, said_at=SAID)


def test_the_simulation_bereavement_no_longer_expires_at_the_end_of_the_day():
    # 14-day simulation, P4 day 1: extracted with persistence 0, it expired that night (before: working layer).
    assert _expiry("使用者的老伴阿春於去年過世", persistence=0) is None
    assert memory_layer({"type": "fact", "content": "使用者的老伴阿春於去年過世", "persistence": 0}) == "core"


@pytest.mark.parametrize("content,kind", [
    ("使用者已經退休十年了", "fact"), ("使用者和太太結婚五十年了", "fact"), ("使用者三年前離婚", "fact"),
    ("使用者的母親前年往生", "fact"), ("使用者上個月搬來和女兒一起住", "event"), ("使用者去年住進安養中心", "event"),
    ("使用者的兒子移民到加拿大，主要住在溫哥華", "fact"), ("使用者的孫女上個月出生", "event"),
    ("使用者的老伴已經走了五年", "fact"),
])
def test_a_life_event_that_has_happened_and_lasts_is_kept(content, kind):
    assert is_lasting_life_event({"type": kind, "content": content}, said_at=SAID)
    assert _expiry(content, kind=kind, persistence=1) is None


@pytest.mark.parametrize("content,kind,most_days", [
    ("使用者最近很想念過世的老伴", "fact", 14),        # a feeling stays a recent state
    ("使用者這幾天搬家累壞了", "fact", 14),
    ("使用者今天想到退休前的同事有點感傷", "fact", 30),
    ("使用者下個月要搬去女兒家", "event", 45),          # still ahead
    ("使用者明年要退休", "event", 45),
    ("使用者昨天去參加朋友的婚禮", "event", 45),        # someone else's occasion
    ("使用者住進醫院三天", "fact", 30),               # a hospital stay is not a new home
])
def test_feelings_plans_and_other_peoples_occasions_still_expire(content, kind, most_days):
    expires = _expiry(content, kind=kind, persistence=1)
    assert expires is not None and expires - SAID <= timedelta(days=most_days)


def test_a_dated_future_move_is_not_lasting():
    assert not is_lasting_life_event({"type": "event", "content": "使用者搬到女兒家",
                                      "event_time": "2027-01-10T10:00:00+08:00"}, said_at=SAID)


# --- the owner's control over a life-event memory (SQLite and, when configured, PostgreSQL) -----------------------

def _life_event(content="使用者的老伴阿春於去年過世"):
    # Scored as the simulation's extractor did: persistence 0 (a short-lived fact), high personal relevance.
    return _candidate(memory_type="fact", personalization=2, future_relevance=2, persistence=0, content=content)


def test_a_life_event_is_saved_without_an_expiry(stores):  # noqa: F811
    store, _ = stores
    assert extract(store, _life_event(), "我老伴阿春去年過世了").stored_count == 1
    [row] = store.all_memories()
    assert row["expires_at"] is None and row["status"] == "active"


def test_the_owner_can_correct_it(stores):  # noqa: F811
    store, _ = stores
    extract(store, _life_event("使用者去年退休"), "我去年退休了")
    [old] = store.all_memories()
    corrected = _candidate(memory_type="fact", persistence=1, content="使用者前年退休", relation="update",
                           target_memory_id=old["id"])
    assert extract(store, corrected, "我說錯了，我是前年退休的").stored_count == 1
    active = [m for m in store.all_memories() if m["status"] == "active"]
    assert [m["content"] for m in active] == ["使用者前年退休"] and active[0]["expires_at"] is None


def test_the_owner_can_edit_and_delete_it(stores):  # noqa: F811
    store, _ = stores
    memory_id = store.save_memory(_life_event(), 5, "我老伴阿春去年過世了", now=NOW)
    [row] = store.all_memories()
    store.manage_memory(memory_id, expected_updated_at=row["updated_at"], content="使用者的老伴阿春前年過世")
    [row] = store.all_memories()
    assert row["content"] == "使用者的老伴阿春前年過世"
    store.manage_memory(memory_id, expected_updated_at=row["updated_at"], delete=True)
    assert store.count() == 0
    # The deleted content is not saved again (existing suppression), and the page keeps no trace of it.
    assert extract(store, _life_event("使用者的老伴阿春前年過世"), "我老伴阿春前年過世了").stored_count == 0
    assert "阿春" not in json.dumps(store.management_page(), ensure_ascii=False)


def test_blocking_paraphrases_stays_a_preference_only_option(stores):  # noqa: F811
    # Existing design, unchanged by N-2: 「禁止再次保存」 (blocking paraphrases too) is offered for preferences only.
    store, _ = stores
    memory_id = store.save_memory(_life_event(), 5, "我老伴阿春去年過世了", now=NOW)
    [row] = store.all_memories()
    with pytest.raises(ValueError):
        store.manage_memory(memory_id, expected_updated_at=row["updated_at"], delete=True, block_resaving=True)
    assert store.count() == 1


def test_paused_saving_also_holds_for_life_events(stores):  # noqa: F811
    store, _ = stores
    store.set_memory_enabled(False)
    assert extract(store, _life_event(), "我老伴阿春去年過世了").stored_count == 0
    assert store.count() == 0


def test_an_own_life_question_planned_as_health_education_is_answered_from_memory():
    # Found on the v2 items (not independently verified): 「我年輕在哪裡賣魚？」 was planned as general knowledge.
    for text in ("我年輕在哪裡賣魚？", "我幾歲去當兵？在哪裡？"):
        client = FakeClient(response_json(route="health_education", rag=True))
        result = build_unified_agent_plan(text, client=client)
        assert result["route"] == "chat" and result["decision"]["use_memory"] is True
        assert result["_decision_trace"]["route_guard_type"] == "own_fact_chat"


@pytest.mark.parametrize("text", ["高血壓的人早上可以吃什麼？", "我膝蓋痛平常可以做什麼運動？", "糖尿病要注意哪些飲食？",
                                  "我血壓一百五要不要緊？", "老人家一天要喝多少水？"])
def test_health_questions_keep_the_health_education_route(text):
    client = FakeClient(response_json(route="health_education", rag=True))
    assert build_unified_agent_plan(text, client=client)["route"] == "health_education"
