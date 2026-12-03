"""The adaptive care engine's final fixes (2026-12-02), after the acceptance report.

1. Strategy feedback answers the reply that carried the decision: only the very next turn of the same Agent may
   answer it, within 30 minutes. Another turn in between or a restart closes it without learning.
2. A refused activity rests 24 hours from proactive suggestions, but the person's own request is answered (and lifts
   the pause, without being learned). A long-term dislike in memory keeps the activity out for as long as the memory
   is active.
3. Missing health data is told apart from normal health in what the reply model sees and in the decision trace.
No model or network is used; LinUCB itself is unchanged.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from app.agent.executor import AgentExecutor
from app.health.storage import HealthObservationStore
from app.llm.provider import LLMReply
from app.memory.storage import MemoryStore
from app.personalization.context import ContextFeatureBuilder, requested_activity
from app.personalization.linucb import LinUCB, ScoredAction
from app.personalization.service import PersonalizationService
from app.personalization.storage import PersonalizationStore

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=timezone(timedelta(hours=8)))
CHAT = {"status": "ready", "safety": {"triggered": False}, "route": "chat", "router_reason": "t",
        "decision": {"use_memory": False, "use_health_state": False, "use_rag": False, "tool": None, "reason": "t"}}


def run(coroutine):
    return asyncio.run(coroutine)


class Prefer(LinUCB):
    """A policy that has 'learned' one action is best, so the rules are what decides."""

    def __init__(self, action):
        super().__init__(alpha=0.0)
        self.action = action

    def score_all(self, arms, context):
        return [ScoredAction(a.action, 9.0 if a.action == self.action else 0.0, 0.0, 0.0) for a in arms]


class Reply:
    def __init__(self, text):
        self.text = text

    async def generate(self, messages):
        return LLMReply(text=self.text, model="fake", processing_ms=1.0)


def preference(content):
    return {"type": "preference", "content": content, "personalization": {"score": 2, "reason": "t"},
            "future_relevance": {"score": 2, "reason": "t"}, "persistence": {"score": 2, "reason": "t"},
            "confidence": "high", "sensitive": "none", "event_time": None, "relation": "new", "target_memory_id": None}


def setup(tmp_path, clock, *, prefer="walk_suggestion", memories=("使用者喜歡散步",)):
    memory = MemoryStore(tmp_path / "m.db")
    memory.initialize(now=NOW)
    for content in memories:
        memory.save_memory(preference(content), 6, content, now=NOW)
    service = PersonalizationService(
        store=PersonalizationStore(tmp_path / "p.db"), bandit=Prefer(prefer), user_id="u1",
        now_provider=lambda: clock[0],
        context_builder=ContextFeatureBuilder(memory_store=memory, health_store=HealthObservationStore(memory.db_path)))
    return service, memory


def last(service):
    return service.store.list_interactions(user_id="u1")[-1]  # oldest first


# --- 1. Feedback is tied to the decision its reply carried ---------------------------------------------------------

def test_the_next_turn_answers_the_decision_its_reply_carried(tmp_path):
    clock = [NOW]
    service, memory = setup(tmp_path, clock)
    executor = AgentExecutor(llm=Reply("天氣不錯，要不要出去散步走走？"), memory_store=memory, personalization_provider=service)
    first = run(executor.execute("今天天氣不錯", CHAT))
    assert first.personalization_selection.action == "walk_suggestion"
    run(executor.execute("好啊，走吧", CHAT))
    row = next(r for r in service.store.list_interactions(user_id="u1") if r["id"] == first.personalization_selection.selection_id)
    assert row["reward"] == 1


def test_after_a_restart_an_open_decision_is_closed_not_learned(tmp_path):
    """Within 30 minutes, but the new Agent did not deliver it: time alone is not enough."""
    clock = [NOW]
    service, memory = setup(tmp_path, clock)
    first = AgentExecutor(llm=Reply("要不要出去散步走走？"), memory_store=memory, personalization_provider=service)
    decision = run(first.execute("今天天氣不錯", CHAT)).personalization_selection.selection_id
    clock[0] = NOW + timedelta(minutes=5)
    restarted = AgentExecutor(llm=Reply("好喔。"), memory_store=memory, personalization_provider=service)
    run(restarted.execute("好啊", CHAT))
    row = next(r for r in service.store.list_interactions(user_id="u1") if r["id"] == decision)
    assert row["reward"] is None and row["feedback_outcome"] == "not_reply_to_decision"
    assert service.store.arm_counts(user_id="u1")["walk_suggestion"] == 0


def test_a_turn_in_between_closes_the_decision(tmp_path):
    """The reply carrying the walk, then a turn that never reads feedback (a declined proposal), then 「好啊」."""
    clock = [NOW]
    service, memory = setup(tmp_path, clock)
    executor = AgentExecutor(llm=Reply("要不要出去散步走走？"), memory_store=memory, personalization_provider=service)
    decision = run(executor.execute("今天天氣不錯", CHAT)).personalization_selection.selection_id
    executor._proposed_question = ("高血壓要注意什麼？", __import__("time").monotonic())
    declined = run(executor.execute("不用了", CHAT))
    assert declined.model == "none"                                   # returned before any feedback was read
    run(executor.execute("好啊", CHAT))
    row = next(r for r in service.store.list_interactions(user_id="u1") if r["id"] == decision)
    assert row["reward"] is None and row["feedback_outcome"] == "not_reply_to_decision"


def test_the_service_learns_only_the_named_decision(tmp_path):
    clock = [NOW]
    service, _ = setup(tmp_path, clock)
    selection = run(service.select("今天天氣不錯"))
    run(service.mark_delivered(selection.selection_id))
    assert run(service.observe_feedback("好啊", decision_id=selection.selection_id + 1)) is None
    assert last(service)["feedback_outcome"] == "not_reply_to_decision"
    selection = run(service.select("今天天氣不錯"))
    run(service.mark_delivered(selection.selection_id))
    assert run(service.observe_feedback("好啊", decision_id=None)) is None
    clock[0] = NOW + timedelta(hours=1)
    selection = run(service.select("今天天氣不錯"))
    run(service.mark_delivered(selection.selection_id))
    clock[0] += timedelta(minutes=29)
    assert run(service.observe_feedback("好啊", decision_id=selection.selection_id)).reward == 1


# --- 2. A refusal, the person's own request, and a long-term dislike -----------------------------------------------

def refuse_walk(service, clock):
    walk = run(service.select("今天精神不錯"))
    assert walk.action == "walk_suggestion"
    run(service.mark_delivered(walk.selection_id))
    assert run(service.observe_feedback("不要，我不想散步", decision_id=walk.selection_id)).reward == -1


def test_the_persons_own_request_is_answered_during_the_pause_and_lifts_it_without_learning(tmp_path):
    clock = [NOW]
    service, _ = setup(tmp_path, clock)
    refuse_walk(service, clock)
    clock[0] = NOW + timedelta(hours=2)
    assert run(service.select("今天精神不錯")).action != "walk_suggestion"          # paused: not offered
    asked = run(service.select("我想去散步"))
    assert asked.action == "walk_suggestion" and service.last_decision["selection_source"] == "user_request"
    excluded = service.last_decision["excluded_actions"]
    assert "walk_suggestion" not in excluded and excluded["conversation"] == "user_requested_other_activity"
    run(service.mark_delivered(asked.selection_id))
    assert run(service.observe_feedback("好", decision_id=asked.selection_id)) is None
    assert last(service)["feedback_outcome"] == "user_request_not_learned"
    assert service.store.arm_counts(user_id="u1")["walk_suggestion"] == 1          # only the refusal was learned
    clock[0] = NOW + timedelta(hours=3)                                             # past the 30-minute cooldown
    assert run(service.select("今天精神不錯")).action == "walk_suggestion"         # the pause is lifted


def test_a_request_inside_the_cooldown_is_answered(tmp_path):
    clock = [NOW]
    service, _ = setup(tmp_path, clock)
    walk = run(service.select("今天精神不錯"))
    run(service.mark_delivered(walk.selection_id))
    clock[0] = NOW + timedelta(minutes=5)
    assert run(service.select("陪我去走走")).action == "walk_suggestion"


def test_a_request_does_not_override_health_weather_or_a_care_question(tmp_path):
    clock = [NOW]
    service, _ = setup(tmp_path, clock)
    assert run(service.select("我膝蓋好痛，可是想去散步")).action != "walk_suggestion"
    assert run(service.select("外面下大雨，我想去散步")).action != "walk_suggestion"
    selection = run(service.select_with_care("我想去散步", care_need=0.8, care_receptivity=0.8, care_triggered=True))
    assert selection.action == "conversation"


def test_negated_or_asked_activities_are_not_requests():
    assert requested_activity("我想去散步") == "walk_suggestion"
    assert requested_activity("放首歌給我聽") == "music_suggestion"
    assert requested_activity("我想休息一下") == "rest_suggestion"
    for text in ("不想去散步", "要不要去散步", "我現在不想聽音樂", "我剛剛去散步了", "我想到以前去散步"):
        assert requested_activity(text) is None, text


def test_a_long_term_dislike_keeps_music_out_beyond_24_hours_until_the_memory_goes(tmp_path):
    clock = [NOW + timedelta(days=3)]
    service, memory = setup(tmp_path, clock, prefer="music_suggestion", memories=("使用者不喜歡聽音樂",))
    selection = run(service.select("今天精神不錯"))
    assert selection.action != "music_suggestion"
    assert service.last_decision["excluded_actions"]["music_suggestion"] == "long_term_dislike"
    row = next(r for r in memory.retrieve_active() if "音樂" in r["content"])
    memory.manage_memory(row["id"], expected_updated_at=row["updated_at"], delete=True)
    assert run(service.select("今天精神不錯")).action == "music_suggestion"          # deleted: no longer used


def test_disliking_singing_is_not_disliking_music(tmp_path):
    clock = [NOW]
    service, _ = setup(tmp_path, clock, prefer="music_suggestion", memories=("使用者不喜歡唱歌，但喜歡聽音樂",))
    assert run(service.select("今天精神不錯")).action == "music_suggestion"


# --- 3. Missing health data is not normal --------------------------------------------------------------------------

def test_missing_health_data_is_named_as_unknown_not_normal(tmp_path):
    clock = [NOW]
    service, memory = setup(tmp_path, clock)
    selection = run(service.select("今天精神不錯"))
    assert selection.context.recent_health_flag == 0.0                               # the frozen v2 feature
    assert "不代表身體正常" in selection.to_dict()["health_data"]
    assert service.last_decision["health_data"] == "missing"
    HealthObservationStore(memory.db_path).append_candidate(
        {"type": "fact", "content": "使用者今天睡不好", "confidence": "high", "sensitive": "health"}, "合成文字", 1, now=NOW)
    recorded = run(service.select("今天精神不錯"))
    assert recorded.to_dict()["health_data"] == "近 7 天有健康紀錄" and service.last_decision["health_data"] == "recorded"
