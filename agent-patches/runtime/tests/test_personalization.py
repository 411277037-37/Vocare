"""Tests for context, reward, LinUCB persistence, and safe Agent integration."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.agent.executor import AgentExecutor
from app.health.storage import HealthObservationStore
from app.llm.provider import LLMReply
from app.memory.storage import MemoryStore
from app.personalization.context import (
    ContextFeatureBuilder,
    eligible_actions,
    encode_time_of_day,
    infer_fatigue,
)
from app.personalization.cli import build_parser
from app.personalization.delivery import was_strategy_delivered
from app.personalization.linucb import LinUCB, ScoredAction, identity_matrix, update_arm
from app.personalization.reward import classify_explicit_feedback, infer_reward
from app.personalization.schemas import (
    MODEL_DIMENSION,
    ArmState,
    PersonalizationContext,
    PersonalizationFeedback,
    PersonalizationSelection,
)
from app.personalization.service import PersonalizationService
from app.personalization.storage import PersonalizationStore


TZ = timezone(timedelta(hours=8))
NOW = datetime(2026, 9, 8, 19, 0, tzinfo=TZ)


def _memory_candidate(content: str, *, sensitive: str = "none") -> dict:
    return {
        "type": "preference",
        "content": content,
        "personalization": {"score": 2, "reason": "test"},
        "future_relevance": {"score": 2, "reason": "test"},
        "persistence": {"score": 2, "reason": "test"},
        "confidence": "high",
        "sensitive": sensitive,
        "event_time": None,
        "relation": "new",
        "target_memory_id": None,
    }


def _context(**overrides) -> PersonalizationContext:
    values = {
        "time_of_day": 0.75,
        "fatigue": 0.0,
        "recent_health_flag": 0.0,
        "walking_preference": 1.0,
        "recent_activity": 0.5,
        "previous_acceptance_rate": 0.5,
    }
    values.update(overrides)
    return PersonalizationContext(**values)


def _arm(action="walk_suggestion") -> ArmState:
    return ArmState(
        action=action,
        a_matrix=identity_matrix(MODEL_DIMENSION),
        b_vector=tuple(0.0 for _ in range(MODEL_DIMENSION)),
        pull_count=0,
        reward_sum=0.0,
    )


def _plan(route: str) -> dict:
    return {
        "status": "ready",
        "safety": {"triggered": False},
        "route": route,
        "router_reason": "test",
        "decision": {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": False,
            "tool": None,
            "reason": "test",
        },
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("好啊", 1),
        ("可以，那就走吧", 1),
        ("那就這麼辦", 1),
        ("不要，我今天不想出去", -1),
        ("先不用", -1),
        ("今天天氣很好", 0),
        ("我再想想", 0),
    ],
)
def test_reward_requires_explicit_feedback(text, expected) -> None:
    assert infer_reward(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("好啊，可以", 1),
        ("好啊，可以。", 1),
        ("好啊, 可以！", 1),
        ("可以，好啊", 1),
        ("好啊、可以呀", 1),
        ("好啊，可以，想啊", 1),
        ("好啊，可以，但我不想", -1),
        ("好啊，可以，但是先不用", -1),
        ("好啊，可以幫我查天氣嗎", None),
        ("好啊，可以先聊照片嗎", None),
        ("好啊，可以再想想嗎", None),
        ("好啊，可以，今天天氣怎麼樣？", None),
    ],
)
def test_combined_acceptance_requires_only_explicit_agreement(text, expected):
    assert classify_explicit_feedback(text) == expected


@pytest.mark.parametrize("delivered", [False, True])
@pytest.mark.parametrize("text", ["好啊，可以", "好啊, 可以！"])
def test_combined_acceptance_updates_only_a_delivered_strategy(tmp_path, text, delivered):
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=NOW)
    store = PersonalizationStore(tmp_path / "personalization.db")
    service = PersonalizationService(
        store=store,
        context_builder=ContextFeatureBuilder(
            memory_store=memory,
            health_store=HealthObservationStore(memory.db_path),
        ),
        now_provider=lambda: NOW,
        user_id="u1",
    )
    selection = store.create_selection(
        user_id="u1",
        scored_action=ScoredAction("walk_suggestion", 1.2, 0.1, 1.1),
        context=_context(),
        now=NOW,
    )
    if delivered:
        asyncio.run(service.mark_delivered(selection.selection_id))

    feedback = asyncio.run(service.observe_feedback(text))

    interaction = store.list_interactions(user_id="u1")[0]
    arm = store.load_arms(("walk_suggestion",), user_id="u1")[0]
    if delivered:
        assert feedback is not None and feedback.reward == 1
        assert interaction["delivery_status"] == "delivered"
        assert interaction["reward"] == 1
        assert interaction["feedback_text"] == text
        assert arm.pull_count == 1 and arm.reward_sum == 1.0
        assert store.acceptance_rate(user_id="u1") == 1.0
    else:
        assert feedback is None
        assert interaction["delivery_status"] == "selected"
        assert interaction["reward"] is None
        assert arm.pull_count == 0 and arm.reward_sum == 0.0

    # A reply cannot train an undelivered strategy or reward one twice.
    assert asyncio.run(service.observe_feedback(text)) is None
    assert store.load_arms(("walk_suggestion",), user_id="u1")[0].pull_count == int(delivered)


@pytest.mark.parametrize(
    ("action", "reply", "expected"),
    [
        ("walk_suggestion", "今天要不要出去走走？", True),
        ("walk_suggestion", "我們繼續聊聊吧。", False),
        ("music_suggestion", "要不要聽點音樂？", True),
        ("rest_suggestion", "要不要先休息一下？", True),
        ("conversation", "你今天過得怎麼樣？", True),
    ],
)
def test_strategy_delivery_requires_visible_evidence(action, reply, expected) -> None:
    assert was_strategy_delivered(action, reply) is expected


def test_feature_schema_has_eight_values_plus_intercept() -> None:
    # 2026-11-30: six features plus the two memory-care features (0 when there is no care candidate).
    context = _context()
    assert len(context.to_dict()) == 8
    assert len(context.to_vector()) == MODEL_DIMENSION == 9
    assert context.to_vector()[0] == 1.0
    assert context.to_vector()[-2:] == (0.0, 0.0)


def test_debug_cli_exposes_select_feedback_and_status() -> None:
    parser = build_parser()
    assert parser.parse_args(["select", "今天心情不錯"]).__dict__["command"] == "select"
    assert parser.parse_args(["feedback", "好啊"]).__dict__["command"] == "feedback"
    assert parser.parse_args(["status"]).__dict__["command"] == "status"


def test_feature_values_must_be_normalized() -> None:
    with pytest.raises(ValueError, match="between 0 and 1"):
        _context(fatigue=1.1)


def test_time_and_fatigue_rules_are_transparent() -> None:
    assert [encode_time_of_day(hour) for hour in (8, 13, 19, 1)] == [
        0.25,
        0.5,
        0.75,
        1.0,
    ]
    assert infer_fatigue("我今天有點累") == 1.0
    assert infer_fatigue("我今天不累，精神很好") == 0.0
    assert infer_fatigue("今天心情不錯") == 0.5


def test_context_uses_memory_and_recent_physical_health(tmp_path) -> None:
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=NOW)
    memory.save_memory(
        _memory_candidate("使用者喜歡晚上散步"),
        6,
        "我喜歡晚上散步",
        now=NOW - timedelta(days=2),
    )
    health = HealthObservationStore(memory.db_path)
    health.append_candidate(
        _memory_candidate("使用者最近膝蓋痛", sensitive="health"),
        "我最近膝蓋痛",
        1,
        now=NOW - timedelta(days=1),
    )
    builder = ContextFeatureBuilder(memory_store=memory, health_store=health)

    context = builder.build(
        "我今天不累",
        previous_acceptance_rate=0.25,
        now=NOW,
    )

    assert context.time_of_day == 0.75
    assert context.fatigue == 0.0
    assert context.walking_preference == 1.0
    assert context.recent_health_flag == 1.0
    assert context.previous_acceptance_rate == 0.25
    assert "walk_suggestion" not in eligible_actions(context)


def test_cold_start_guardrails_choose_sensible_candidate_order() -> None:
    assert eligible_actions(_context())[0] == "walk_suggestion"
    assert eligible_actions(_context(fatigue=1.0))[0] == "rest_suggestion"
    assert eligible_actions(_context(recent_health_flag=1.0))[0] == "conversation"
    assert "walk_suggestion" not in eligible_actions(
        _context(walking_preference=0.0)
    )


def test_linucb_positive_reward_increases_exploitation_score() -> None:
    context = _context().to_vector()
    arm = _arm()
    before = LinUCB(alpha=0).score(arm, context)
    updated = update_arm(arm, context, 1)
    after = LinUCB(alpha=0).score(updated, context)

    assert before.exploitation == 0.0
    assert after.exploitation > 0.0
    assert updated.pull_count == 1
    assert updated.reward_sum == 1.0


def test_store_updates_arm_only_after_a_delivered_selection(tmp_path) -> None:
    store = PersonalizationStore(tmp_path / "personalization.db")
    selection = store.create_selection(
        user_id="u1",
        scored_action=ScoredAction("walk_suggestion", 1.2, 0.1, 1.1),
        context=_context(),
        now=NOW,
    )

    assert store.latest_pending(user_id="u1") is None
    store.mark_delivered(selection.selection_id, now=NOW)
    pending = store.latest_pending(user_id="u1")
    assert pending is not None
    feedback = store.apply_reward(
        selection.selection_id,
        reward=1,
        feedback_text="好啊",
        now=NOW + timedelta(seconds=5),
    )

    arm = store.load_arms(("walk_suggestion",), user_id="u1")[0]
    assert feedback.reward == 1
    assert arm.pull_count == 1
    assert arm.reward_sum == 1.0
    assert store.acceptance_rate(user_id="u1") == 1.0
    assert store.latest_pending(user_id="u1") is None


def test_arm_learning_is_isolated_per_user(tmp_path) -> None:
    store = PersonalizationStore(tmp_path / "personalization.db")
    selection = store.create_selection(
        user_id="u1",
        scored_action=ScoredAction("conversation", 1.0, 0.0, 1.0),
        context=_context(),
        now=NOW,
    )
    store.mark_delivered(selection.selection_id, now=NOW)
    store.apply_reward(
        selection.selection_id,
        reward=1,
        feedback_text="好啊",
        now=NOW,
    )

    assert store.load_arms(("conversation",), user_id="u1")[0].pull_count == 1
    assert store.load_arms(("conversation",), user_id="u2")[0].pull_count == 0


def test_neutral_reward_does_not_change_acceptance_rate(tmp_path) -> None:
    store = PersonalizationStore(tmp_path / "personalization.db")
    selection = store.create_selection(
        user_id="u1",
        scored_action=ScoredAction("conversation", 1.0, 0.0, 1.0),
        context=_context(),
        now=NOW,
    )
    store.mark_delivered(selection.selection_id, now=NOW)
    store.apply_reward(
        selection.selection_id,
        reward=0,
        feedback_text="我再想想",
        now=NOW,
    )

    assert store.acceptance_rate(user_id="u1") == 0.5


@pytest.mark.parametrize("text", [
    "我最近睡不好", "好啊，可以幫我查天氣嗎", "好啊，可以再想想嗎",
])
def test_unrelated_next_turn_is_not_used_as_a_neutral_bandit_reward(tmp_path, text) -> None:
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=NOW)
    store = PersonalizationStore(tmp_path / "personalization.db")
    service = PersonalizationService(
        store=store,
        context_builder=ContextFeatureBuilder(
            memory_store=memory,
            health_store=HealthObservationStore(memory.db_path),
        ),
        now_provider=lambda: NOW,
        user_id="u1",
    )
    selection = asyncio.run(service.select("今天想聊聊"))
    asyncio.run(service.mark_delivered(selection.selection_id))

    feedback = asyncio.run(service.observe_feedback(text))

    assert feedback is None
    assert store.latest_pending(user_id="u1") is None
    interaction = store.list_interactions(user_id="u1")[0]
    assert interaction["delivery_status"] == "abandoned"
    assert interaction["reward"] is None
    arm = store.load_arms((selection.action,), user_id="u1")[0]
    assert arm.pull_count == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [("好啊", 1), ("先不用", -1), ("我再想想", 0), ("我最近睡不好", None)],
)
def test_explicit_feedback_classifier_does_not_guess_topic_changes(text, expected):
    assert classify_explicit_feedback(text) == expected


def test_service_closes_the_previous_loop_before_selecting_again(tmp_path) -> None:
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=NOW)
    memory.save_memory(
        _memory_candidate("使用者喜歡晚上散步"),
        6,
        "我喜歡晚上散步",
        now=NOW,
    )
    store = PersonalizationStore(tmp_path / "personalization.db")
    service = PersonalizationService(
        store=store,
        context_builder=ContextFeatureBuilder(
            memory_store=memory,
            health_store=HealthObservationStore(memory.db_path),
        ),
        bandit=LinUCB(alpha=0),
        now_provider=lambda: clock[0],
        user_id="u1",
    )
    clock = [NOW]

    first = asyncio.run(service.select("我今天不累"))
    asyncio.run(service.mark_delivered(first.selection_id))
    feedback = asyncio.run(service.observe_feedback("好啊"))
    clock[0] = NOW + timedelta(minutes=31)  # past the 30-minute activity cooldown
    second = asyncio.run(service.select("我今天不累"))

    assert first.action == "conversation"
    assert feedback is not None and feedback.reward == 1
    assert second.action == "conversation"
    assert second.context.previous_acceptance_rate == 1.0


class FakeLLM:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = []

    async def generate(self, messages):
        self.calls.append(messages)
        if self.fail:
            raise RuntimeError("generation failed")
        return LLMReply(text="我們繼續聊聊吧。", model="fake", processing_ms=1.0)


class FakePersonalization:
    def __init__(self) -> None:
        self.selected = []
        self.feedback = []
        self.delivered = []
        self.abandoned = []

    async def observe_feedback(self, text, *, decision_id=None):
        self.feedback.append(text)
        return None

    async def select(self, text):
        self.selected.append(text)
        return PersonalizationSelection(
            selection_id=7,
            user_id="default",
            action="conversation",
            score=0.9,
            context=_context(),
            created_at=NOW.isoformat(),
        )

    async def mark_delivered(self, selection_id):
        self.delivered.append(selection_id)

    async def abandon(self, selection_id):
        self.abandoned.append(selection_id)


def test_agent_injects_personalization_only_for_chat_and_marks_delivery() -> None:
    llm = FakeLLM()
    personalization = FakePersonalization()
    executor = AgentExecutor(llm=llm, personalization_provider=personalization)

    result = asyncio.run(executor.execute("今天心情不錯。", _plan("chat")))

    assert result.personalization_selection is not None
    assert personalization.selected == ["今天心情不錯。"]
    assert personalization.delivered == [7]
    assert "Personalization Strategy" in llm.calls[0][0]["content"]


def test_voice_caller_can_defer_then_abandon_an_interrupted_strategy() -> None:
    llm = FakeLLM()
    personalization = FakePersonalization()
    executor = AgentExecutor(llm=llm, personalization_provider=personalization)

    result = asyncio.run(
        executor.execute(
            "今天心情不錯。",
            _plan("chat"),
            defer_personalization_delivery=True,
        )
    )

    assert personalization.delivered == []
    assert personalization.abandoned == []
    error = asyncio.run(
        executor.finalize_personalization(
            result.personalization_selection,
            result.text,
            delivered=False,
        )
    )
    assert error is None
    assert personalization.delivered == []
    assert personalization.abandoned == [7]


def test_voice_caller_marks_strategy_only_after_playback_completes() -> None:
    llm = FakeLLM()
    personalization = FakePersonalization()
    executor = AgentExecutor(llm=llm, personalization_provider=personalization)

    result = asyncio.run(
        executor.execute(
            "今天心情不錯。",
            _plan("chat"),
            defer_personalization_delivery=True,
        )
    )
    error = asyncio.run(
        executor.finalize_personalization(
            result.personalization_selection,
            result.text,
            delivered=True,
        )
    )

    assert error is None
    assert personalization.delivered == [7]
    assert personalization.abandoned == []


def test_non_chat_route_never_selects_a_companion_strategy() -> None:
    personalization = FakePersonalization()
    executor = AgentExecutor(
        llm=FakeLLM(),
        health_state_provider=type(
            "Health",
            (),
            {"summarize": lambda self, text: asyncio.sleep(0, result="no data")},
        )(),
        personalization_provider=personalization,
    )
    plan = _plan("health_state")
    plan["decision"]["use_health_state"] = True

    result = asyncio.run(executor.execute("我最近睡眠如何？", plan))

    assert result.status == "completed"
    assert personalization.selected == []
    assert personalization.feedback == ["我最近睡眠如何？"]


def test_safety_block_never_touches_personalization() -> None:
    personalization = FakePersonalization()
    executor = AgentExecutor(
        llm=FakeLLM(),
        personalization_provider=personalization,
    )
    plan = {
        "status": "blocked_by_safety",
        "safety": {"user_message": "請立即撥打 119。"},
        "route": None,
        "decision": None,
    }

    result = asyncio.run(executor.execute("我胸痛", plan))

    assert result.status == "blocked_by_safety"
    assert personalization.feedback == []
    assert personalization.selected == []


def test_failed_llm_marks_selected_strategy_abandoned() -> None:
    personalization = FakePersonalization()
    executor = AgentExecutor(
        llm=FakeLLM(fail=True),
        personalization_provider=personalization,
    )

    with pytest.raises(RuntimeError, match="generation failed"):
        asyncio.run(executor.execute("你好", _plan("chat")))

    assert personalization.delivered == []
    assert personalization.abandoned == [7]


def test_unused_non_conversation_strategy_is_not_rewarded_next_turn() -> None:
    class WalkPersonalization(FakePersonalization):
        async def select(self, text):
            self.selected.append(text)
            return PersonalizationSelection(
                selection_id=8,
                user_id="default",
                action="walk_suggestion",
                score=0.9,
                context=_context(),
                created_at=NOW.isoformat(),
            )

    personalization = WalkPersonalization()
    executor = AgentExecutor(
        llm=FakeLLM(),
        personalization_provider=personalization,
    )

    result = asyncio.run(executor.execute("你好", _plan("chat")))

    assert result.status == "completed"
    assert personalization.delivered == []
    assert personalization.abandoned == [8]
