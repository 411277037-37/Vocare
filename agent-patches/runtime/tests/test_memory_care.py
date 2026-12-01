"""Memory-driven adaptive care (2026-11-30): time-aware layers, care candidates, CareScore, cooldowns, feedback,
safety-first gating, LinUCB features, the decision trace and the person's controls.

Fixed fixture: NOW is Thursday 2026-12-03 10:00 in Taipei. Every memory is synthetic.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.agent.executor import AgentExecutor
from app.care.config import DEFAULT_CARE_CONFIG, CareConfig, CareWeights
from app.care.rules import classify_answer, context_suitability
from app.care.service import MemoryCareService, care_kind_of
from app.decision_trace.schemas import DecisionTrace
from app.decision_trace.storage import DecisionTraceStore
from app.llm.provider import LLMReply
from app.memory.context import build_memory_context
from app.memory.storage import MemoryStore
from app.memory.temporal import TAIPEI, event_phase, event_reference_time, expires_at_for, memory_layer
from app.personalization.context import eligible_actions
from app.personalization.evaluation import fixed_evaluation_context
from app.personalization.linucb import LinUCB, identity_matrix, pad_model
from app.personalization.schemas import LEGACY_MODEL_DIMENSION, MODEL_DIMENSION, ArmState

NOW = datetime(2026, 12, 3, 10, 0, tzinfo=TAIPEI)


def _candidate(content, *, kind="fact", persistence=1, sensitive="none", event_time=None, said=None):
    candidate = {
        "type": kind, "content": content,
        "personalization": {"score": 2, "reason": "r"}, "future_relevance": {"score": 2, "reason": "r"},
        "persistence": {"score": persistence, "reason": "r"}, "confidence": "high", "sensitive": sensitive,
        "event_time": event_time, "relation": "new", "target_memory_id": None,
    }
    if said is not None:
        candidate["observed_at"] = said.astimezone(timezone.utc).isoformat()
    return candidate


def _store(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW - timedelta(days=30))
    return store


def _save(store, candidate, *, at):
    return store.save_memory(candidate, 5, candidate["content"].replace("使用者", "我"), now=at)


def _sleep(store, *, said=NOW - timedelta(days=2, hours=-11)):
    return _save(store, _candidate("使用者最近晚上睡不好", sensitive="health", said=said), at=said)


def _care(store, clock=None):
    return MemoryCareService(store, now_provider=(lambda: clock[0]) if clock else (lambda: NOW))


# --- 1. time-aware memory -----------------------------------------------------------------------------------------

def test_a_transient_memory_is_not_expired_the_moment_it_is_saved(tmp_path):
    store = _store(tmp_path)
    _save(store, _candidate("使用者今天有點累", persistence=0, sensitive="health"), at=NOW)
    [row] = store.all_memories()
    assert row["expires_at"] == "2026-12-03T16:00:00+00:00"  # end of that day in Taipei
    assert [item["id"] for item in store.retrieve_active(now=NOW + timedelta(hours=5))] == [row["id"]]
    assert store.retrieve_active(now=datetime(2026, 12, 4, 0, 1, tzinfo=TAIPEI)) == []


def test_lifetimes_differ_by_layer_and_start_when_it_was_said():
    said = datetime(2026, 12, 1, 21, 0, tzinfo=TAIPEI)
    cases = [
        (_candidate("使用者的女兒叫小美", kind="relationship", persistence=2), None),            # core: kept
        (_candidate("使用者有高血壓", persistence=2, sensitive="health"), None),                # chronic: core
        (_candidate("使用者最近晚上睡不好", sensitive="health"), said + timedelta(days=14)),     # recent symptom
        (_candidate("使用者最近在學書法"), said + timedelta(days=30)),                           # recent change
        (_candidate("使用者現在在門口等車", persistence=0), said + timedelta(hours=3)),           # this moment
    ]
    for candidate, expected in cases:
        persistence = candidate["persistence"]["score"]
        assert expires_at_for(candidate, persistence=persistence, said_at=said) == expected, candidate["content"]
    assert [memory_layer({**c, "persistence": c["persistence"]["score"]}) for c, _ in cases] == [
        "core", "core", "contextual", "contextual", "working"]


def test_a_past_event_is_not_done_and_a_fuzzy_one_gets_no_invented_date(tmp_path):
    store = _store(tmp_path)
    _save(store, _candidate("使用者 12 月 2 日下午兩點要回診", kind="event", persistence=2,
                            event_time="2026-12-02T14:00:00+08:00"), at=NOW - timedelta(days=5))
    _save(store, _candidate("使用者下個月左右可能會去看醫生", kind="event"), at=NOW - timedelta(days=5))
    dated, fuzzy = store.all_memories()
    assert dated["expires_at"] == "2026-12-09T06:00:00+00:00"          # a week after, not the day after
    assert event_phase(dated, now=NOW) == "past_unconfirmed"
    assert "預定時間已過，尚未確認是否完成或結果如何" in build_memory_context([dated], now=NOW)
    assert event_reference_time(fuzzy) is None and event_phase(fuzzy, now=NOW) == "undated"
    assert care_kind_of(fuzzy, now=NOW)[0] is None                      # no date, so no "how did it go"


def test_a_named_day_without_an_hour_is_today_on_that_day(tmp_path):
    from app.memory.service import _named_day_until
    store = _store(tmp_path)
    said = datetime(2026, 11, 28, 9, 0, tzinfo=TAIPEI)  # Saturday; 下週四 is 12-03
    candidate = _candidate("使用者下週四要回診", kind="event", persistence=2, said=said)
    until = _named_day_until(candidate, "下週四要回診", said)
    with store.transaction() as connection:
        connection.execute("BEGIN IMMEDIATE")
        store.apply_candidate(candidate, 6, "下週四要回診", connection=connection, now=said, named_day_until=until)
    [row] = store.all_memories()
    assert event_reference_time(row).astimezone(TAIPEI).date().isoformat() == "2026-12-03"
    assert event_phase(row, now=NOW) == "today"
    assert event_phase(row, now=NOW + timedelta(days=1)) == "past_unconfirmed"


# --- 2. candidates and CareScore -----------------------------------------------------------------------------------

def test_candidates_cover_health_sleep_emotion_events_and_people(tmp_path):
    store = _store(tmp_path)
    two_days = NOW - timedelta(days=2)
    _save(store, _candidate("使用者最近晚上睡不好", sensitive="health", said=two_days), at=two_days)
    _save(store, _candidate("使用者最近膝蓋痠痛", sensitive="health", said=two_days), at=two_days)
    _save(store, _candidate("使用者最近心情有點低落", said=two_days), at=two_days)
    _save(store, _candidate("使用者最近常覺得一個人在家很孤單", said=two_days), at=two_days)
    _save(store, _candidate("使用者後天要和朋友聚餐", kind="event", persistence=2,
                            event_time="2026-12-05T12:00:00+08:00"), at=two_days)
    _save(store, _candidate("使用者昨天下午兩點回診", kind="event", persistence=2,
                            event_time="2026-12-02T14:00:00+08:00"), at=two_days)
    _save(store, _candidate("使用者的女兒住在台北", kind="relationship", persistence=2), at=two_days)
    _save(store, _candidate("使用者喜歡喝烏龍茶", kind="preference", persistence=2), at=two_days)
    decision = _care(store).evaluate("早安", now=NOW, route="chat")
    kinds = {item.memory["content"]: item.kind for item in decision.candidates}
    assert kinds == {
        "使用者最近晚上睡不好": "sleep_issue", "使用者最近膝蓋痠痛": "health_state",
        "使用者最近心情有點低落": "emotional_distress", "使用者最近常覺得一個人在家很孤單": "companionship",
        "使用者後天要和朋友聚餐": "upcoming_event", "使用者昨天下午兩點回診": "event_outcome",
        "使用者的女兒住在台北": "important_person",
    }
    assert all(0.0 <= item.score <= 1.0 for item in decision.candidates)
    assert decision.triggered and decision.candidate.kind in {"sleep_issue", "health_state", "event_outcome"}
    assert "important_person" != decision.candidate.kind  # an unrelated person is not raised out of nowhere


def test_care_score_is_normalized_and_weights_live_in_config():
    with pytest.raises(ValueError):
        CareWeights(relevance=0.5)  # positive weights must sum to 1
    weights = DEFAULT_CARE_CONFIG.weights
    assert abs(sum((weights.relevance, weights.importance, weights.temporal_urgency, weights.followup_need,
                    weights.confidence, weights.recency, weights.user_preference,
                    weights.context_suitability)) - 1.0) < 1e-9


def test_a_concern_said_today_is_not_asked_back_the_same_day(tmp_path):
    store = _store(tmp_path)
    _sleep(store, said=NOW - timedelta(hours=1))
    decision = _care(store).evaluate("早安", now=NOW, route="chat")
    assert not decision.triggered and decision.candidates[0].reason == "mentioned_today"


# --- 3. when not to ask ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,reason", [
    ("可以提醒我明天八點吃藥嗎？", "context_not_suitable"),            # the person's own request first
    ("我孫子昨天考上大學了，全家都很開心，我們晚上一起去吃了火鍋慶祝", "context_not_suitable"),  # do not interrupt
])
def test_questions_requests_and_other_topics_are_not_interrupted(tmp_path, text, reason):
    store = _store(tmp_path)
    _sleep(store)
    decision = _care(store).evaluate(text, now=NOW, route="chat")
    assert not decision.triggered and decision.reason == reason


def test_other_routes_and_executor_blocks_never_trigger(tmp_path):
    store = _store(tmp_path)
    _sleep(store)
    care = _care(store)
    assert care.evaluate("早安", now=NOW, route="health_education").reason == "not_chat_route"
    assert care.evaluate("早安", now=NOW, route="chat", blocked_reason="current_concern").reason == "current_concern"
    assert care.evaluate("早安", now=NOW, route="chat").triggered


def test_preferences_and_paused_saving_are_respected(tmp_path):
    store = _store(tmp_path)
    _sleep(store)
    care = _care(store)
    care.set_preferences(health=False)
    decision = care.evaluate("早安", now=NOW, route="chat")
    assert not decision.triggered and decision.candidates[0].reason == "preference_health_off"
    care.set_preferences(health=True)
    store.set_memory_enabled(False)
    assert care.evaluate("早安", now=NOW, route="chat").reason == "memory_paused"
    assert care.observe("好多了", now=NOW) is None and care.states() == {}  # nothing written while paused


def test_low_frequency_raises_the_bar_and_allows_one_a_day():
    low = DEFAULT_CARE_CONFIG.for_frequency("low")
    assert low.max_per_day == 1 and low.threshold > DEFAULT_CARE_CONFIG.threshold
    assert low.no_answer_cooldown == DEFAULT_CARE_CONFIG.no_answer_cooldown * 2


# --- 4. follow-up, feedback and cooldown ----------------------------------------------------------------------------

def _ask(care, *, at):
    decision = care.evaluate("早安", now=at, route="chat")
    assert decision.triggered, decision.reason
    assert care.mark_delivered(decision, "早安！你之前說晚上睡不好，最近睡得怎麼樣？", now=at)
    return decision


def test_improvement_resolves_and_stops_the_follow_up(tmp_path):
    store = _store(tmp_path)
    memory_id = _sleep(store)
    care = _care(store)
    _ask(care, at=NOW)
    feedback = care.observe("好多了，昨晚睡得很好", now=NOW + timedelta(minutes=1))
    assert feedback == {"updates": [{"memory_id": memory_id, "feedback": "improved", "status": "resolved",
                                     "source": "answer"}]}
    later = NOW + timedelta(days=3)
    decision = care.evaluate("早安", now=later, route="chat")
    assert not decision.triggered and decision.candidates[0].reason == "resolved"


def test_no_answer_is_not_recovery_and_is_not_asked_again_right_away(tmp_path):
    store = _store(tmp_path)
    memory_id = _sleep(store)
    care = _care(store)
    _ask(care, at=NOW)
    care.observe("我等一下要去市場買菜", now=NOW + timedelta(minutes=1))
    state = care.states()[memory_id]
    assert state.followup_status == "followed_up" and state.user_feedback == "no_answer"
    for later in (NOW + timedelta(hours=1), NOW + timedelta(days=1)):
        assert care.evaluate("早安", now=later, route="chat").reason in {"global_cooldown", "no_eligible_candidate"}
    assert care.evaluate("早安", now=NOW + timedelta(days=2, hours=1), route="chat").triggered


def test_declining_dismisses_this_memory_and_its_topic(tmp_path):
    store = _store(tmp_path)
    memory_id = _sleep(store)
    care = _care(store)
    _ask(care, at=NOW)
    care.observe("不想談這個", now=NOW + timedelta(minutes=1))
    assert care.states()[memory_id].followup_status == "dismissed"
    newer = NOW + timedelta(days=3)
    _save(store, _candidate("使用者這幾天半夜醒來好幾次", sensitive="health", said=newer - timedelta(days=1)),
          at=newer - timedelta(days=1))
    decision = care.evaluate("早安", now=newer, route="chat")
    assert not decision.triggered
    assert {item.reason for item in decision.candidates} == {"user_declined", "user_declined_topic"}


def test_not_improved_is_asked_again_later_not_now(tmp_path):
    store = _store(tmp_path)
    memory_id = _sleep(store)
    care = _care(store)
    _ask(care, at=NOW)
    care.observe("還是一樣，半夜一直醒", now=NOW + timedelta(minutes=1))
    state = care.states()[memory_id]
    assert state.followup_status == "pending" and state.user_feedback == "not_improved"
    assert care.evaluate("早安", now=NOW + timedelta(days=1), route="chat").candidates[0].reason == "cooldown"
    assert care.evaluate("早安", now=NOW + timedelta(days=2, hours=1), route="chat").triggered


def test_saying_it_is_better_unprompted_also_closes_it(tmp_path):
    store = _store(tmp_path)
    memory_id = _sleep(store)
    care = _care(store)
    care.observe("我這兩天睡得很好", now=NOW)
    assert care.states()[memory_id].followup_status == "resolved"


def test_an_older_report_extracted_late_cannot_reopen_a_resolved_concern(tmp_path):
    store = _store(tmp_path)
    _sleep(store)
    care = _care(store)
    _ask(care, at=NOW)
    care.observe("好多了", now=NOW + timedelta(minutes=1))
    # A background batch finishes later with a sentence said BEFORE the person said it got better.
    stale = NOW - timedelta(days=1)
    _save(store, _candidate("使用者最近常常睡不著", sensitive="health", said=stale), at=NOW + timedelta(minutes=5))
    decision = care.evaluate("早安", now=NOW + timedelta(days=3), route="chat")
    assert not decision.triggered
    assert "resolved_by_later_feedback" in {item.reason for item in decision.candidates}
    # Said again AFTER that: a new report, which may be followed up.
    fresh = NOW + timedelta(days=2)
    _save(store, _candidate("使用者這兩天又睡不著了", sensitive="health", said=fresh), at=fresh)
    assert care.evaluate("早安", now=NOW + timedelta(days=4), route="chat").triggered


def test_the_answer_rules():
    assert classify_answer("好多了", kind="sleep_issue") == "improved"
    assert classify_answer("還是沒有好一點", kind="sleep_issue") == "not_improved"
    assert classify_answer("別再問了", kind="health_state") == "declined"
    assert classify_answer("之後再說", kind="health_state") == "deferred"
    assert classify_answer("我要去市場", kind="sleep_issue") == "no_answer"
    assert classify_answer("去過了，很順利", kind="event_outcome") == "event_done"
    assert classify_answer("後來改期了", kind="event_outcome") == "event_not_done"
    assert context_suitability("早安", opening=False, relevance=0.0) == 1.0
    assert context_suitability("幫我設定提醒", opening=True, relevance=1.0) == 0.0


def test_delivery_counts_only_when_the_reply_really_asked(tmp_path):
    store = _store(tmp_path)
    memory_id = _sleep(store)
    care = _care(store)
    decision = care.evaluate("早安", now=NOW, route="chat")
    assert not care.mark_delivered(decision, "早安！今天想做什麼呢？", now=NOW)
    assert memory_id not in care.states()
    assert care.mark_delivered(decision, "早安！最近睡得好嗎？", now=NOW)
    assert care.states()[memory_id].followup_count == 1


# --- 5. user control ------------------------------------------------------------------------------------------------

def test_delete_and_correct_reach_the_care_state(tmp_path):
    store = _store(tmp_path)
    memory_id = _sleep(store)
    care = _care(store)
    _ask(care, at=NOW)
    row = store.all_memories()[0]
    store.manage_memory(memory_id, expected_updated_at=row["updated_at"], content="使用者最近晚上睡不太好")
    assert care.states()[memory_id].followup_status == "pending"       # restarts from the corrected content
    row = store.all_memories()[0]
    store.manage_memory(memory_id, expected_updated_at=row["updated_at"], delete=True)
    assert care.states() == {}
    assert care.evaluate("早安", now=NOW + timedelta(days=3), route="chat").candidates == ()


def test_the_person_can_stop_and_resume_one_memory(tmp_path):
    store = _store(tmp_path)
    memory_id = _sleep(store)
    care = _care(store)
    care.set_memory_care(memory_id, dismissed=True, now=NOW)
    assert not care.evaluate("早安", now=NOW, route="chat").triggered
    page = store.management_page()
    assert page["entries"][0]["care_status"] == "dismissed"
    assert page["care_preferences"] == {"health": True, "events": True, "frequency": "normal"}
    care.set_memory_care(memory_id, dismissed=False, now=NOW)
    assert care.evaluate("早安", now=NOW, route="chat").triggered


# --- 6. LinUCB ------------------------------------------------------------------------------------------------------

def test_care_features_are_zero_without_care_so_the_simulation_is_unchanged():
    from app.personalization.linucb import dot, solve_linear_system, update_arm
    context = fixed_evaluation_context()
    vector9 = context.to_vector()
    assert vector9[-2:] == (0.0, 0.0) and len(vector9) == MODEL_DIMENSION
    vector7 = vector9[:LEGACY_MODEL_DIMENSION]
    arm9 = ArmState("conversation", identity_matrix(MODEL_DIMENSION), (0.0,) * MODEL_DIMENSION, 0, 0.0)
    matrix7, b7 = identity_matrix(LEGACY_MODEL_DIMENSION), (0.0,) * LEGACY_MODEL_DIMENSION
    for reward in (1, -1, 1, 1, 0):
        arm9 = update_arm(arm9, vector9, reward)
        matrix7 = tuple(tuple(matrix7[r][c] + vector7[r] * vector7[c] for c in range(7)) for r in range(7))
        b7 = tuple(b7[i] + reward * vector7[i] for i in range(7))
    scored = LinUCB().score(arm9, vector9)
    assert scored.exploitation == pytest.approx(dot(solve_linear_system(matrix7, b7), vector7))
    exploration7 = LinUCB().alpha * dot(vector7, solve_linear_system(matrix7, vector7)) ** 0.5
    assert scored.exploration == pytest.approx(exploration7)


def test_an_arm_saved_with_seven_dimensions_keeps_its_learning():
    from app.personalization.linucb import update_arm
    context7 = (1.0, 0.75, 0.0, 0.0, 1.0, 0.0, 0.5)
    matrix, vector = identity_matrix(LEGACY_MODEL_DIMENSION), (0.0,) * LEGACY_MODEL_DIMENSION
    for _ in range(3):
        matrix = tuple(tuple(matrix[r][c] + context7[r] * context7[c] for c in range(7)) for r in range(7))
        vector = tuple(vector[i] + 1 * context7[i] for i in range(7))
    padded_matrix, padded_vector = pad_model(matrix, vector, MODEL_DIMENSION)
    arm = ArmState("conversation", padded_matrix, padded_vector, 3, 3.0)
    score9 = LinUCB().score(arm, (*context7, 0.0, 0.0))
    from app.personalization.linucb import solve_linear_system, dot
    theta7 = solve_linear_system(matrix, vector)
    assert score9.exploitation == pytest.approx(dot(theta7, context7))
    assert update_arm(arm, (*context7, 0.4, 0.5), 1).pull_count == 4


def test_a_raised_care_question_limits_strategies_to_conversation():
    context = fixed_evaluation_context()
    assert eligible_actions(context, care_triggered=True) == ("conversation",)
    assert "walk_suggestion" in eligible_actions(context)


# --- 7. executor, closed loop and the decision trace ----------------------------------------------------------------

class CareAwareLLM:
    def __init__(self):
        self.calls = []

    async def generate(self, messages):
        self.calls.append(messages)
        system = messages[0]["content"]
        text = ("早安！你之前提到晚上睡不好，最近睡得怎麼樣？" if "記憶關懷" in system else "早安！今天想做什麼呢？")
        return LLMReply(text=text, model="fake", processing_ms=1.0)


def _plan(route="chat"):
    return {"status": "ready", "safety": {"triggered": False}, "route": route, "router_reason": "t",
            "decision": {"use_memory": False, "use_health_state": False, "use_rag": False, "tool": None, "reason": "t"}}


def test_closed_loop_sleep_followup_then_improvement_ends_care(tmp_path):
    store = _store(tmp_path)
    memory_id = _sleep(store)
    clock = [NOW]
    llm = CareAwareLLM()
    executor = AgentExecutor(llm=llm, memory_store=store, memory_care=_care(store, clock))

    first = asyncio.run(executor.execute("早安", _plan()))
    assert "記憶關懷" in llm.calls[0][0]["content"] and "最近晚上睡不好" in llm.calls[0][0]["content"]
    assert first.memory_care["decision"]["triggered"] is True
    assert first.memory_care["decision"]["delivered"] is True
    assert first.memory_care["decision"]["memory_id"] == memory_id
    assert first.memory_care["linucb"]["care_constrained"] is True

    clock[0] = NOW + timedelta(minutes=1)
    second = asyncio.run(executor.execute("好多了，昨晚睡得很好", _plan()))
    assert second.memory_care["feedback"]["updates"][0]["feedback"] == "improved"
    assert second.memory_care["decision"]["triggered"] is False

    clock[0] = NOW + timedelta(days=3)
    third = asyncio.run(executor.execute("早安", _plan()))
    assert "記憶關懷" not in llm.calls[-1][0]["content"]
    assert third.memory_care["candidates"][0]["reason"] == "resolved"


def test_safety_blocked_turn_never_consults_care(tmp_path):
    store = _store(tmp_path)
    _sleep(store)
    executor = AgentExecutor(llm=CareAwareLLM(), memory_store=store, memory_care=_care(store))
    plan = {"status": "blocked_by_safety", "safety": {"triggered": True, "user_message": "請立即撥打 119。"}}
    result = asyncio.run(executor.execute("我胸口好痛喘不過氣", plan))
    assert result.memory_care == {"safety": {"blocked_by_safety": True},
                                  "decision": {"triggered": False, "reason": "safety_first"}}
    assert _care(store).states() == {}


def test_current_concern_turn_follows_the_person_not_the_memory(tmp_path):
    store = _store(tmp_path)
    _sleep(store)
    llm = CareAwareLLM()
    executor = AgentExecutor(llm=llm, memory_store=store, memory_care=_care(store))
    result = asyncio.run(executor.execute("我今天膝蓋有點痠", _plan()))
    assert result.memory_care["decision"]["reason"] == "current_concern"
    assert "記憶關懷" not in llm.calls[0][0]["content"]


def test_decision_trace_keeps_ids_and_scores_but_no_memory_text(tmp_path):
    store = _store(tmp_path)
    _sleep(store)
    executor = AgentExecutor(llm=CareAwareLLM(), memory_store=store, memory_care=_care(store))
    result = asyncio.run(executor.execute("早安", _plan()))
    serialized = json.dumps(result.memory_care, ensure_ascii=False)
    assert "睡不好" not in serialized and "早安" not in serialized
    trace = DecisionTrace("t1", "c1", "turn1", NOW.isoformat(), NOW.isoformat(), memory_care=result.memory_care)
    traces = DecisionTraceStore(tmp_path / "traces.db")
    traces.insert(trace)
    assert traces.get("t1").memory_care == result.memory_care
    candidate = result.memory_care["candidates"][0]
    assert set(candidate["components"]) == {"relevance", "importance", "temporal_urgency", "followup_need",
                                            "confidence", "recency", "user_preference", "context_suitability",
                                            "repetition_penalty"}


def test_an_existing_trace_database_gets_the_care_column(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    from app.decision_trace.storage import CREATE_DECISION_TRACES_TABLE
    with sqlite3.connect(path) as connection:
        old_table = CREATE_DECISION_TRACES_TABLE.replace(",\n    memory_care_json TEXT NOT NULL DEFAULT '{}'", "")
        old_table = old_table.replace(",\n    adaptive_json TEXT NOT NULL DEFAULT '{}'", "")
        assert "memory_care_json" not in old_table and "adaptive_json" not in old_table
        connection.execute(old_table)
    store = DecisionTraceStore(path)
    store.insert(DecisionTrace("t2", "c", "turn2", NOW.isoformat(), NOW.isoformat()))
    assert store.get("t2").memory_care == {} and store.get("t2").adaptive == {}


def test_config_can_be_swapped_for_experiments(tmp_path):
    store = _store(tmp_path)
    _sleep(store)
    strict = CareConfig(threshold=0.99)
    decision = MemoryCareService(store, config=strict).evaluate("早安", now=NOW, route="chat")
    assert not decision.triggered and decision.reason == "below_threshold"


# --- 8. found on the real-stack demo (2026-11-30) ------------------------------------------------------------------

def test_an_unrelated_concern_does_not_interrupt_a_short_statement(tmp_path):
    store = _store(tmp_path)
    _sleep(store)
    decision = _care(store).evaluate("我女兒昨天打電話給我", now=NOW, route="chat")
    assert not decision.triggered and decision.reason == "context_not_suitable"


def test_declining_anything_or_answering_a_concern_starts_no_new_care_question(tmp_path):
    from app.agent.executor import care_block_reason
    assert care_block_reason("不想談這個") == "user_declined_now"
    assert care_block_reason("我女兒昨天打電話給我") is None
    assert care_block_reason("打電話給我女兒") == "user_question_or_request"
    store = _store(tmp_path)
    _sleep(store)
    _save(store, _candidate("使用者昨天下午兩點回診", kind="event", persistence=2,
                            event_time="2026-12-02T14:00:00+08:00"), at=NOW - timedelta(days=3))
    clock = [NOW]
    llm = CareAwareLLM()
    executor = AgentExecutor(llm=llm, memory_store=store, memory_care=_care(store, clock))
    asyncio.run(executor.execute("早安", _plan()))
    clock[0] = NOW + timedelta(hours=1)  # past the global cooldown
    second = asyncio.run(executor.execute("好多了，這兩天睡得不錯", _plan()))
    assert second.memory_care["decision"]["reason"] == "just_answered_care"


def test_an_early_tool_result_still_carries_the_care_trace(tmp_path):
    from app.agent.executor import ToolResult
    store = _store(tmp_path)
    _sleep(store)

    async def set_reminder(text):
        return ToolResult(tool="set_reminder", success=True, message="已設定提醒。", final=True)

    executor = AgentExecutor(llm=CareAwareLLM(), memory_store=store, memory_care=_care(store),
                             tools={"set_reminder": set_reminder})
    plan = _plan("action")
    plan["decision"]["tool"] = "set_reminder"
    result = asyncio.run(executor.execute("提醒我明天八點吃藥", plan))
    assert result.model == "tool-confirmation"
    assert result.memory_care["decision"] == {**result.memory_care["decision"], "triggered": False,
                                              "reason": "not_chat_route"}


def test_the_ab_script_runs_and_c_never_misuses_or_repeats(tmp_path):
    from evaluation.memory_care_ab import evaluate
    _, summary = evaluate(output_root=tmp_path)
    c = summary["results"]["C_memory_driven_care"]
    assert c["stale_memory_misuse_rate"]["value"] == 0 and c["repeated_care_rate"]["value"] == 0
    assert summary["results"]["A_no_care"]["care_recall"]["value"] == 0


def test_preferences_routines_and_conditional_patterns_are_not_current_states(tmp_path):
    # Found on the demo account's 176 memories (2026-11-30).
    store = _store(tmp_path)
    said = NOW - timedelta(days=2)
    for content, kind in (("使用者在心情不好的時候希望有人陪說話", "preference"),
                          ("使用者天氣變冷時關節容易痛", "fact"), ("使用者爬樓梯時膝蓋會不舒服", "fact"),
                          ("使用者每天早上散步", "routine")):
        _save(store, _candidate(content, kind=kind, sensitive="health", said=said), at=said)
    _save(store, _candidate("使用者這幾天時常頭痛", sensitive="health", said=said), at=said)
    decision = _care(store).evaluate("早安", now=NOW, route="chat")
    assert [item.memory["content"] for item in decision.candidates] == ["使用者這幾天時常頭痛"]


def test_a_reply_that_asks_something_else_gets_the_fixed_care_question(tmp_path):
    # 2026-12-01 E2E: the model mentioned sleep but asked about something else, twice for a low-mood memory.
    store = _store(tmp_path)
    said = NOW - timedelta(days=3)
    _save(store, _candidate("使用者最近心情有點低落", said=said), at=said)

    class Elsewhere(CareAwareLLM):
        async def generate(self, messages):
            self.calls.append(messages)
            return LLMReply(text="早安！你最近睡得好，真讓人開心。今天有什麼計畫嗎？", model="fake", processing_ms=1.0)

    executor = AgentExecutor(llm=Elsewhere(), memory_store=store, memory_care=_care(store))
    result = asyncio.run(executor.execute("早安", _plan()))
    assert result.text == "早安！你最近睡得好，真讓人開心。你3天前提到最近心情有點低落，這幾天心情有好一點嗎？"
    assert result.memory_care["decision"]["fallback_question"] is True
    assert result.memory_care["decision"]["delivered"] is True


def test_mentioning_the_topic_outside_the_question_is_not_asking_it():
    from app.care.service import CareCandidate, asks_about
    sleep = CareCandidate(1, "sleep_issue", "sleep", "contextual", None, None, memory={"content": "使用者最近晚上睡不好"})
    assert not asks_about(sleep, "你最近睡得好，真讓人開心。有什麼讓你放鬆的事嗎？")
    assert asks_about(sleep, "嗨！你前幾天說晚上睡不好，這兩天有睡得比較好嗎？")


def test_a_lasting_habit_that_names_a_symptom_as_its_reason_stays_core():
    # 2026-12-01 migration review: 「晚上很少喝茶，因怕睡不著」 (routine, persistence 2) had been given 14 days.
    habit = _candidate("使用者晚上很少喝茶，因怕睡不著", kind="routine", persistence=2, sensitive="health")
    assert memory_layer({**habit, "persistence": 2}) == "core"
    assert expires_at_for(habit, persistence=2, said_at=NOW) is None
    symptom = _candidate("使用者最近晚上睡不好", persistence=2, sensitive="health")
    assert memory_layer({**symptom, "persistence": 2}) == "contextual"   # a reported current state still is
