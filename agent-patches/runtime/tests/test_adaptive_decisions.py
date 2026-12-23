"""Adaptive decisions (2026-12-01): wellbeing features from VoCare's context signals, feature schema versions and the
shadow model, reward rule v2, decision-bound feedback, selection sources and the decision trace.

Synthetic data only. NOW is Thursday 2026-12-03 10:00 in Taipei.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from app.agent.executor import AgentExecutor
from app.care.config import DEFAULT_CARE_CONFIG
from app.care.service import MemoryCareService
from app.decision_trace.schemas import DecisionTrace
from app.decision_trace.storage import DecisionTraceStore
from app.health.storage import HealthObservationStore
from app.llm.provider import LLMReply
from app.memory.storage import MemoryStore
from app.memory.temporal import TAIPEI
from app.personalization.context import ContextFeatureBuilder
from app.personalization.linucb import identity_matrix
from app.personalization.reward import classify_explicit_feedback, classify_strategy_feedback
from app.personalization.schemas import (
    FEATURE_SCHEMAS, LEGACY_MODEL_DIMENSION, MODEL_DIMENSION, model_version, schema_dimension, shadow_user_id,
)
from app.personalization.service import PersonalizationService
from app.personalization.storage import PersonalizationStore
from app.personalization.wellbeing import TurnContextSignals, wellbeing_features
from tests.test_memory_care import CareAwareLLM, _candidate, _plan, _save

NOW = datetime(2026, 12, 3, 10, 0, tzinfo=TAIPEI)


def _signals(**overrides):
    signals = {
        "schema": "vocare-context-signals/1", "generated_at": NOW.isoformat(), "errors": [],
        "apple_health": {"consent": "companion_summary", "sync_age_hours": 1.0,
                         "sleep": {"shared": True, "hours": 5.0, "baseline_hours": 7.0, "ended_hours_ago": 4.0},
                         "steps": {"shared": True, "today_so_far": 400, "baseline_same_time": 1000}},
        "daily_report": {"hydration_ml": 300, "hydration_goal_ml": 1500, "day_fraction": 0.5, "meals_reported": 1,
                         "sleep_hours_reported": None, "discomfort_level": 2, "last_updated_at": NOW.isoformat()},
    }
    signals.update(overrides)
    return signals


# --- wellbeing features -----------------------------------------------------------------------------------------------

def test_wellbeing_features_compare_with_the_persons_own_baseline_and_the_time_of_day():
    features = wellbeing_features(_signals())
    assert features.sleep_shortfall == pytest.approx(2 / 7, abs=1e-4)
    assert features.activity_shortfall == 0.6
    assert features.hydration_shortfall == pytest.approx(0.5 - 300 / 1500)
    assert features.reported_discomfort == 0.2 and features.wellbeing_data_coverage == 1.0
    assert features.quality["sleep"] == "apple_health" and features.quality["apple_health"] == "ok"


def test_missing_data_is_never_a_shortfall():
    features = wellbeing_features(_signals(apple_health=None, daily_report={
        "hydration_ml": None, "hydration_goal_ml": 1500, "day_fraction": 0.9, "meals_reported": None,
        "sleep_hours_reported": None, "discomfort_level": None, "last_updated_at": None}))
    assert features.values() == (0.0, 0.0, 0.0, 0.0, 0.0)  # no water record is not "drank nothing"
    assert features.quality["apple_health"] == "no_consent" and features.quality["hydration"] == "missing"
    assert wellbeing_features(None).values() == (0.0,) * 5
    assert wellbeing_features({"schema": "something-else/9"}).quality["status"] == "no_signals"


def test_stale_or_implausible_data_is_dropped():
    stale = wellbeing_features(_signals(apple_health={**_signals()["apple_health"], "sync_age_hours": 80}))
    assert stale.sleep_shortfall == 0 and stale.activity_shortfall == 0 and stale.quality["apple_health"] == "stale"
    late_evening = _signals()["apple_health"] | {"sleep": {"hours": 5.0, "baseline_hours": 7.0, "ended_hours_ago": 20.1}}
    assert wellbeing_features(_signals(apple_health=late_evening)).quality["sleep"] == "apple_health"
    old_night = _signals()["apple_health"] | {"sleep": {"hours": 5.0, "baseline_hours": 7.0, "ended_hours_ago": 31}}
    assert wellbeing_features(_signals(apple_health=old_night)).sleep_shortfall == 0
    weird = _signals()["apple_health"] | {"steps": {"today_so_far": -5, "baseline_same_time": 1000}}
    assert wellbeing_features(_signals(apple_health=weird)).quality["activity"] == "missing"
    tiny = _signals()["apple_health"] | {"steps": {"today_so_far": 10, "baseline_same_time": 100}}
    assert wellbeing_features(_signals(apple_health=tiny)).activity_shortfall == 0


def test_turn_signals_are_cleared_between_turns():
    holder = TurnContextSignals()
    holder.set_turn(_signals())
    assert holder.features().wellbeing_data_coverage == 1.0
    holder.set_turn(None)
    assert holder.current() is None and holder.features().values() == (0.0,) * 5


# --- reward rule v2 ---------------------------------------------------------------------------------------------------

def test_reward_v1_is_unchanged_and_v2_separates_care_and_topic_answers():
    assert classify_explicit_feedback("不想談這個") == -1                  # v1, as the paper's simulation used it
    assert classify_strategy_feedback("不想談這個") == (None, "topic_refusal_not_strategy_feedback")
    assert classify_strategy_feedback("好啊", care_question_asked=True) == (None, "care_answer_not_strategy_feedback")
    assert classify_strategy_feedback("好啊") == (1, "explicit_feedback")
    assert classify_strategy_feedback("不要，我不想去散步") == (-1, "explicit_feedback")
    assert classify_strategy_feedback("今天天氣很好") == (None, "no_explicit_feedback")


# --- selection, shadow model and feedback -----------------------------------------------------------------------------

def _service(tmp_path, clock):
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=NOW - timedelta(days=30))
    store = PersonalizationStore(tmp_path / "personalization.db")
    builder = ContextFeatureBuilder(memory_store=memory, health_store=HealthObservationStore(memory.db_path))
    return PersonalizationService(store=store, context_builder=builder, now_provider=lambda: clock[0]), store


def test_decisions_record_schema_scores_exclusions_source_and_a_shadow_that_never_chooses(tmp_path):
    clock = [NOW]
    service, store = _service(tmp_path, clock)
    selection = asyncio.run(service.select_with_care(
        "今天天氣不錯", care_need=0.0, care_receptivity=0.0, care_triggered=False,
        wellbeing=wellbeing_features(_signals())))
    decision = service.last_decision
    assert decision["decision_id"] == selection.selection_id
    assert decision["feature_schema_version"] == "v2" and decision["model_version"] == "linucb-v2-d9-a0.7"
    assert decision["selection_source"] == "default" and decision["cold_start"] is True
    allowed = [row for row in decision["scores"] if row["allowed"]]
    assert {row["action"] for row in allowed} == set(decision["allowed_actions"])
    assert all(row["ucb"] == pytest.approx(row["expected_reward"] + row["exploration"], abs=1e-3) for row in allowed)
    assert decision["excluded_actions"].get("rest_suggestion") == "not_late_evening"
    assert decision["shadow"]["used_for_selection"] is False
    assert decision["shadow"]["model_version"] == "linucb-v3-d14-a0.7"
    [row] = store.list_interactions()
    assert row["feature_schema_version"] == "v2" and row["selection_source"] == "default"
    assert len(json.loads(row["shadow_context_vector_json"])) == schema_dimension("v3") == 14

    care = asyncio.run(service.select_with_care("早安", care_need=0.8, care_receptivity=0.5, care_triggered=True))
    assert care.action == "conversation" and service.last_decision["selection_source"] == "care_rule"
    assert service.last_decision["excluded_actions"]["walk_suggestion"] == "care_question_this_turn"


def test_feedback_updates_both_models_with_decision_time_context_once(tmp_path):
    decided = NOW.replace(hour=11, minute=45)
    clock = [decided]
    service, store = _service(tmp_path, clock)
    selection = asyncio.run(service.select_with_care(
        "今天天氣不錯", care_need=0.0, care_receptivity=0.0, care_triggered=False,
        wellbeing=wellbeing_features(_signals())))
    store.mark_delivered(selection.selection_id, now=decided)
    stored_context = json.loads(store.list_interactions()[0]["context_vector_json"])
    # 20 minutes later (inside the feedback window) and now afternoon, not morning: the stored context is what counts.
    clock[0] = decided + timedelta(minutes=20)
    feedback = asyncio.run(service.observe_feedback("好啊"))
    assert feedback.reward == 1 and service.last_feedback["model_updated"] is True
    assert service.last_feedback["shadow_updated"] is True and service.last_feedback["reward_version"] == "v2"
    [arm] = store.load_arms((selection.action,), user_id="default")
    assert arm.pull_count == 1 and arm.b_vector == tuple(float(value) for value in stored_context)
    [shadow] = store.load_arms((selection.action,), user_id=shadow_user_id("default"), dimension=14)
    assert shadow.pull_count == 1 and len(shadow.b_vector) == 14
    # The same reply again (a retried request): nothing is pending, nothing is learned twice.
    assert asyncio.run(service.observe_feedback("好啊")) is None
    assert store.load_arms((selection.action,), user_id="default")[0].pull_count == 1
    with pytest.raises(ValueError):
        store.apply_reward(selection.selection_id, reward=1, feedback_text="好啊", now=NOW)


def test_no_explicit_feedback_and_care_answers_never_update(tmp_path):
    clock = [NOW]
    service, store = _service(tmp_path, clock)
    first = asyncio.run(service.select_with_care("今天天氣不錯", care_need=0.0, care_receptivity=0.0,
                                                 care_triggered=False))
    store.mark_delivered(first.selection_id, now=NOW)
    assert asyncio.run(service.observe_feedback("我等一下要去市場")) is None
    assert service.last_feedback == {**service.last_feedback, "model_updated": False, "outcome": "no_explicit_feedback"}
    care = asyncio.run(service.select_with_care("早安", care_need=0.8, care_receptivity=0.5, care_triggered=True))
    store.mark_delivered(care.selection_id, now=NOW)
    assert asyncio.run(service.observe_feedback("不要再問了")) is None
    assert service.last_feedback["outcome"] == "care_answer_not_strategy_feedback"
    assert all(arm.pull_count == 0 for arm in store.load_arms(user_id="default"))
    rows = store.list_interactions()
    assert [row["model_updated"] for row in rows] == [0, 0] and rows[1]["care_question"] == 1


def test_an_old_database_gains_the_columns_and_keeps_its_seven_dimension_arms(tmp_path):
    path = tmp_path / "old.db"
    from app.personalization.storage import SCHEMA
    with sqlite3.connect(path) as connection:
        connection.executescript(SCHEMA)
        matrix = [[float(r == c) + (0.25 if r == c == 0 else 0.0) for c in range(7)] for r in range(7)]
        connection.execute("INSERT INTO linucb_arms VALUES ('default','conversation',?,?,1,1.0,'2026-11-01')",
                           (json.dumps(matrix), json.dumps([0.5] + [0.0] * 6)))
    store = PersonalizationStore(path)
    store.initialize(now=NOW)
    columns = {row[1] for row in sqlite3.connect(path).execute("PRAGMA table_info(personalization_interactions)")}
    assert {"feature_schema_version", "model_version", "shadow_context_vector_json", "model_updated"} <= columns
    [arm] = store.load_arms(("conversation",), user_id="default")
    assert len(arm.b_vector) == MODEL_DIMENSION and arm.b_vector[0] == 0.5 and arm.pull_count == 1
    stored = sqlite3.connect(path).execute("SELECT b_vector_json FROM linucb_arms").fetchone()[0]
    assert len(json.loads(stored)) == LEGACY_MODEL_DIMENSION   # reading never rewrites the stored arm


def test_feature_schemas_are_versioned_and_append_only():
    assert FEATURE_SCHEMAS["v2"][:6] == FEATURE_SCHEMAS["v1"] and FEATURE_SCHEMAS["v3"][:8] == FEATURE_SCHEMAS["v2"]
    assert model_version("v1", 0.7) == "linucb-v1-d7-a0.7" and identity_matrix(14)[13][13] == 1.0


# --- executor and decision trace ----------------------------------------------------------------------------------------

def _executor(tmp_path, clock, signals=None):
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=NOW - timedelta(days=30))
    said = NOW - timedelta(days=2)
    _save(memory, _candidate("使用者最近晚上睡不好", sensitive="health", said=said), at=said)
    store = PersonalizationStore(tmp_path / "personalization.db")
    service = PersonalizationService(
        store=store, now_provider=lambda: clock[0],
        context_builder=ContextFeatureBuilder(memory_store=memory, health_store=HealthObservationStore(memory.db_path)))
    holder = TurnContextSignals()
    holder.set_turn(signals)
    llm = CareAwareLLM()
    executor = AgentExecutor(llm=llm, memory_store=memory, personalization_provider=service,
                             memory_care=MemoryCareService(memory, now_provider=lambda: clock[0]),
                             context_signals=holder)
    return executor, llm, store, memory


def test_the_trace_shows_sources_scores_and_a_care_question_counted_only_after_display(tmp_path):
    clock = [NOW]
    executor, llm, store, memory = _executor(tmp_path, clock, _signals())
    result = asyncio.run(executor.execute("早安", _plan(), defer_personalization_delivery=True))
    assert "記憶關懷" in llm.calls[0][0]["content"]
    adaptive = result.adaptive
    assert adaptive["linucb"]["selection_source"] == "care_rule" and adaptive["simulated"] is False
    assert adaptive["data_sources"]["sleep"] == "apple_health"
    assert result.memory_care["candidates"][0]["health_signal"] == "apple_health"
    assert "早安" not in json.dumps(adaptive, ensure_ascii=False) and "睡不好" not in json.dumps(adaptive, ensure_ascii=False)
    care = MemoryCareService(memory)
    assert care.states() == {}                                       # not counted before the reply was shown
    assert asyncio.run(executor.finalize_care(result, delivered=True)) is True
    assert list(care.states().values())[0].followup_status == "followed_up"
    assert result.memory_care["decision"]["delivered"] is True
    traces = DecisionTraceStore(tmp_path / "traces.db")
    traces.insert(DecisionTrace("a1", "c", "t1", NOW.isoformat(), NOW.isoformat(),
                                memory_care=result.memory_care, adaptive=adaptive))
    assert traces.get("a1").adaptive["linucb"]["scores"] == adaptive["linucb"]["scores"]


def test_an_interrupted_reply_leaves_the_care_question_uncounted(tmp_path):
    clock = [NOW]
    executor, _, _, memory = _executor(tmp_path, clock)
    result = asyncio.run(executor.execute("早安", _plan(), defer_personalization_delivery=True))
    assert asyncio.run(executor.finalize_care(result, delivered=False)) is False
    assert MemoryCareService(memory).states() == {}
    assert result.memory_care["decision"]["delivered"] is False


def test_a_tool_turn_still_records_the_previous_decisions_feedback(tmp_path):
    from app.agent.executor import ToolResult
    clock = [NOW]
    executor, _, store, _ = _executor(tmp_path, clock)
    first = asyncio.run(executor.execute("今天天氣不錯", _plan()))
    if store.list_interactions()[-1]["delivery_status"] == "selected":   # the executor marks a visible strategy itself
        store.mark_delivered(first.personalization_selection.selection_id, now=NOW)

    async def set_reminder(text):
        return ToolResult(tool="set_reminder", success=True, message="已設定提醒。", final=True)

    executor.tools["set_reminder"] = set_reminder
    plan = _plan("action")
    plan["decision"]["tool"] = "set_reminder"
    second = asyncio.run(executor.execute("好啊，那提醒我明天八點吃藥", plan))
    assert second.adaptive["linucb"] is None and second.adaptive["linucb_skipped_reason"] == "not_chat_route"
    feedback = second.adaptive["feedback"]
    assert feedback["decision_id"] == first.personalization_selection.selection_id
    # 「今天天氣不錯」 was a greeting that raised the sleep question, so this answer teaches LinUCB nothing.
    assert feedback["outcome"] == "care_answer_not_strategy_feedback" and feedback["model_updated"] is False


def test_the_analysis_page_reports_only_what_was_recorded(tmp_path):
    from app.personalization.insights import adaptive_insights
    clock = [NOW]
    executor, _, store, memory = _executor(tmp_path, clock, _signals())
    traces = DecisionTraceStore(tmp_path / "traces.db")
    empty = adaptive_insights(memory_store=memory, personalization_store=store, trace_store=traces)
    assert empty["learning"]["decisions"] == 0 and empty["care"] is None and empty["linucb"] is None
    assert empty["learning"]["positive_rate"] is None and empty["decisions"] == []   # no invented numbers
    result = asyncio.run(executor.execute("早安", _plan()))
    traces.insert(DecisionTrace("i1", "c", "t1", NOW.isoformat(), NOW.isoformat(),
                                memory_care=result.memory_care, adaptive=result.adaptive))
    # The page's own clock is the test's: against the real date the memory expired on 2026-12-17 and this failed.
    data = adaptive_insights(memory_store=memory, personalization_store=store, trace_store=traces, now=NOW)
    assert data["record_kind"] == "實際紀錄" and data["decisions"][0]["simulated"] is False
    assert data["care"]["decision"]["triggered"] is True and data["care"]["threshold"] == DEFAULT_CARE_CONFIG.threshold
    assert data["care"]["candidates"][0]["content"] == "使用者最近晚上睡不好"     # the owner's own memory
    assert data["linucb"]["source"] == "care_rule" and data["learning"]["decisions"] == 1
    assert data["context"]["active_by_layer"] == {"contextual": 1}


def test_an_interrupted_reply_takes_back_the_care_count_and_learns_nothing(tmp_path):
    # Voice barge-in after delivery (2026-12-01): the question was not heard to the end.
    clock = [NOW]
    executor, _, store, memory = _executor(tmp_path, clock)
    result = asyncio.run(executor.execute("早安", _plan(), defer_personalization_delivery=True))
    asyncio.run(executor.finalize_care(result, delivered=True))
    asyncio.run(executor.finalize_personalization(result.personalization_selection, result.text, delivered=True))
    care = MemoryCareService(memory)
    assert list(care.states().values())[0].followup_status == "followed_up"
    assert care.revert_delivery(result.care_decision) is True
    assert care.states() == {}                                     # as before: it may be asked again later
    assert store.close_unheard(result.personalization_selection.selection_id, now=NOW) is True
    clock[0] = NOW + timedelta(seconds=5)
    executor.personalization_provider.now_provider = lambda: clock[0]
    assert asyncio.run(executor.personalization_provider.observe_feedback("不要")) is None   # nothing pending
    [row] = store.list_interactions()
    assert row["feedback_outcome"] == "interrupted_before_heard" and row["model_updated"] == 0 and row["reward"] is None
    assert all(arm.pull_count == 0 for arm in store.load_arms(user_id="default"))


def test_nothing_is_taken_back_once_the_person_answered(tmp_path):
    clock = [NOW]
    executor, _, store, memory = _executor(tmp_path, clock)
    result = asyncio.run(executor.execute("早安", _plan(), defer_personalization_delivery=True))
    asyncio.run(executor.finalize_care(result, delivered=True))
    care = MemoryCareService(memory, now_provider=lambda: NOW + timedelta(minutes=1))
    care.observe("好多了", now=NOW + timedelta(minutes=1))
    assert care.revert_delivery(result.care_decision) is False
    assert list(care.states().values())[0].followup_status == "resolved"


def test_old_decision_traces_are_marked_legacy_and_get_no_invented_scores(tmp_path):
    from app.personalization.insights import adaptive_insights
    clock = [NOW]
    executor, _, store, memory = _executor(tmp_path, clock)
    traces = DecisionTraceStore(tmp_path / "traces.db")
    traces.insert(DecisionTrace("old", "c", "t-old", "2026-11-20T01:00:00+00:00", "2026-11-20T01:00:00+00:00",
                                final_route="chat", turn_status="completed"))
    data = adaptive_insights(memory_store=memory, personalization_store=store, trace_store=traces)
    [old] = data["decisions"]
    assert old["legacy"] is True and old["linucb"]["scores"] == [] and old["care"]["score"] is None
    assert data["linucb"] is None and data["care"] is None


def test_the_shadow_learns_only_the_action_production_took_never_its_own_pick(tmp_path):
    from app.personalization.linucb import update_arm
    import json as _json
    clock = [NOW]
    service, store = _service(tmp_path, clock)
    features = wellbeing_features(_signals())
    # Make the shadow model clearly prefer music, so its pick differs from production's cold-start conversation.
    shadow_vector = tuple([1.0] * 9) + features.values()
    for arm in store.load_arms(user_id=shadow_user_id("default"), dimension=14):
        for _ in range(5):
            arm = update_arm(arm, shadow_vector, 1 if arm.action == "music_suggestion" else -1)
        with store._connect() as connection:
            connection.execute("UPDATE linucb_arms SET a_matrix_json=?, b_vector_json=?, pull_count=? WHERE user_id=? AND action=?",
                               (_json.dumps(arm.a_matrix), _json.dumps(arm.b_vector), arm.pull_count,
                                shadow_user_id("default"), arm.action))
    selection = asyncio.run(service.select_with_care("今天天氣不錯", care_need=0.0, care_receptivity=0.0,
                                                     care_triggered=False, wellbeing=features))
    decision = service.last_decision
    assert decision["shadow"]["would_select"] == "music_suggestion" and selection.action == "conversation"
    store.mark_delivered(selection.selection_id, now=NOW)
    asyncio.run(service.observe_feedback("好啊"))
    counts = store.arm_counts(user_id=shadow_user_id("default"))
    assert counts["conversation"] == 6          # 5 seeded + what production did and was rewarded for
    assert counts["music_suggestion"] == 5      # the shadow's own pick gets nothing it was not shown
    assert store.arm_counts(user_id="default")["conversation"] == 1


def test_production_stays_on_v2_and_the_shadow_never_chooses(monkeypatch):
    # Final integration (2026-12-01): v3 is not promoted until a reviewed decision says so.
    from app.personalization import schemas
    from app.agent.service import memory_care_enabled
    assert schemas.ACTIVE_FEATURE_SCHEMA == "v2" and schemas.SHADOW_FEATURE_SCHEMA == "v3"
    assert schemas.MODEL_DIMENSION == schemas.schema_dimension("v2") == 9
    monkeypatch.setenv("VOCARE_MEMORY_CARE", "off")
    assert memory_care_enabled() is False
    monkeypatch.delenv("VOCARE_MEMORY_CARE")
    assert memory_care_enabled() is True
