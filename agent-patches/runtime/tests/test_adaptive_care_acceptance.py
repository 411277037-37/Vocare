"""Engineering acceptance of the adaptive care decision engine (2026-12-02).

Phase 2: LinUCB mathematics with hand-computed cases and an independent numpy reference.
Phase 3: what the context really reads (memory confidence, deletion, expiry, a refused activity).
Phase 4: safety and care limits before any bandit score.
No model or network is used.
"""
from __future__ import annotations

import asyncio
import math
import random
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from app.agent.executor import AgentExecutor
from app.health.storage import HealthObservationStore
from app.llm.provider import LLMReply
from app.memory.storage import MemoryStore
from app.personalization.context import ContextFeatureBuilder, eligible_actions
from app.personalization.linucb import LinUCB, ScoredAction, identity_matrix, pad_model, solve_linear_system, update_arm
from app.personalization.schemas import ACTIONS, MODEL_DIMENSION, ArmState, PersonalizationContext
from app.personalization.service import PersonalizationService
from app.personalization.storage import PersonalizationStore

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=timezone(timedelta(hours=8)))
D = MODEL_DIMENSION  # 9: intercept + 8 features


def arm(action="walk_suggestion", dimension=D) -> ArmState:
    return ArmState(action, identity_matrix(dimension), tuple(0.0 for _ in range(dimension)), 0, 0.0)


def x_of(*head: float) -> tuple[float, ...]:
    return (*head, *(0.0 for _ in range(D - len(head))))


# --- Phase 2: mathematics ---------------------------------------------------------------------------------------

def test_cold_start_scores_only_exploration_equal_to_alpha_times_the_context_norm():
    x = x_of(1.0, 0.5, 0.5)  # ||x||² = 1.5
    for alpha in (0.0, 0.7, 2.0):
        scored = LinUCB(alpha=alpha).score(arm(), x)
        assert scored.exploitation == 0.0
        assert scored.exploration == pytest.approx(alpha * math.sqrt(1.5))


def test_one_reward_matches_the_hand_computed_sherman_morrison_result():
    # A = I + xxᵀ, b = r·x  ⇒  θ = r·x / (1 + ||x||²);  xᵀA⁻¹x = ||x||² − ||x||⁴ / (1 + ||x||²).
    x = x_of(1.0, 1.0)  # ||x||² = 2
    for reward, expected_theta in ((1, 1 / 3), (-1, -1 / 3), (0, 0.0)):
        updated = update_arm(arm(), x, reward)
        theta = solve_linear_system(updated.a_matrix, updated.b_vector)
        assert theta[:2] == pytest.approx((expected_theta, expected_theta)) and all(v == 0 for v in theta[2:])
        scored = LinUCB(alpha=0.7).score(updated, x)
        assert scored.exploitation == pytest.approx(2 * expected_theta)
        assert scored.exploration == pytest.approx(0.7 * math.sqrt(2 - 4 / 3))
        assert updated.pull_count == 1 and updated.reward_sum == reward


def test_alpha_changes_only_the_exploration_bonus():
    trained = update_arm(update_arm(arm(), x_of(1.0, 1.0), 1), x_of(1.0, 0.0, 1.0), -1)
    x = x_of(1.0, 0.5, 0.5)
    low, high = LinUCB(alpha=0.1).score(trained, x), LinUCB(alpha=1.0).score(trained, x)
    assert low.exploitation == pytest.approx(high.exploitation)
    assert high.exploration == pytest.approx(10 * low.exploration)


def test_scores_match_an_independent_numpy_reference_after_random_updates():
    rng = random.Random(20261202)
    state = arm()
    A, b = np.eye(D), np.zeros(D)
    for _ in range(300):
        x = (1.0, *(rng.random() for _ in range(D - 1)))
        r = rng.choice((-1, 0, 1))
        state = update_arm(state, x, r)
        A += np.outer(x, x)
        b += r * np.array(x)
    probe = (1.0, *(rng.random() for _ in range(D - 1)))
    theta = np.linalg.solve(A, b)
    scored = LinUCB(alpha=0.7).score(state, probe)
    assert scored.exploitation == pytest.approx(float(theta @ probe), abs=1e-9)
    assert scored.exploration == pytest.approx(0.7 * math.sqrt(float(np.array(probe) @ np.linalg.solve(A, probe))), abs=1e-9)


def test_many_identical_updates_stay_numerically_stable():
    x = x_of(1.0, 1.0, 1.0, 0.5)
    state = arm()
    for _ in range(5000):
        state = update_arm(state, x, 1)
    scored = LinUCB(alpha=0.7).score(state, x)
    norm2 = sum(v * v for v in x)
    n = 5000
    # Closed form for n identical updates: θ = n·x/(1+n||x||²), xᵀA⁻¹x = ||x||²/(1+n||x||²).
    assert scored.exploitation == pytest.approx(n * norm2 / (1 + n * norm2), rel=1e-9)
    assert scored.exploration == pytest.approx(0.7 * math.sqrt(norm2 / (1 + n * norm2)), rel=1e-6)
    assert all(math.isfinite(value) for row in state.a_matrix for value in row)
    eigenvalues = np.linalg.eigvalsh(np.array(state.a_matrix))
    assert eigenvalues.min() >= 1.0 - 1e-9  # A = I + Σxxᵀ stays symmetric positive definite


@pytest.mark.parametrize("bad", [
    lambda: update_arm(arm(), x_of(1.0), 2),                     # reward outside {-1, 0, 1}
    lambda: update_arm(arm(), (1.0, 0.5), 1),                    # wrong dimension
    lambda: LinUCB(alpha=0.7).score(arm(), (1.0, 0.5)),
    lambda: LinUCB(alpha=-0.1),                                  # negative alpha
    lambda: PersonalizationContext(0.5, float("nan"), 0, 0, 0, 0.5),  # missing value as NaN
    lambda: PersonalizationContext(0.5, 1.5, 0, 0, 0, 0.5),            # out of range
])
def test_invalid_numbers_are_refused_not_learned(bad):
    with pytest.raises((ValueError, TypeError)):
        bad()


def test_an_arm_from_the_seven_feature_era_is_extended_as_if_the_new_features_were_zero():
    old = update_arm(arm(dimension=7), (1.0, 0.25, 0.5, 0.0, 1.0, 0.5, 0.5), 1)
    padded = ArmState(old.action, *pad_model(old.a_matrix, old.b_vector, D), old.pull_count, old.reward_sum)
    reference = update_arm(arm(), (1.0, 0.25, 0.5, 0.0, 1.0, 0.5, 0.5, 0.0, 0.0), 1)
    assert padded.a_matrix == reference.a_matrix and padded.b_vector == reference.b_vector


def test_ties_keep_the_first_allowed_action():
    arms = [arm(action) for action in ("conversation", "walk_suggestion", "music_suggestion")]
    assert LinUCB(alpha=0.7).select(arms, x_of(1.0, 0.5)).action == "conversation"


# --- Phase 2: persistence of learning ----------------------------------------------------------------------------

def service(tmp_path, clock, *, user_id="u1", bandit=None, memory=None):
    memory = memory or MemoryStore(tmp_path / f"memory-{user_id}.db")
    memory.initialize(now=NOW)
    return PersonalizationService(
        store=PersonalizationStore(tmp_path / "personalization.db"),
        context_builder=ContextFeatureBuilder(memory_store=memory, health_store=HealthObservationStore(memory.db_path)),
        bandit=bandit or LinUCB(alpha=0.7), now_provider=lambda: clock[0], user_id=user_id,
    ), memory


def test_one_decision_is_learned_once(tmp_path):
    clock = [NOW]
    svc, _ = service(tmp_path, clock)
    selection = asyncio.run(svc.select("我今天精神不錯"))
    asyncio.run(svc.mark_delivered(selection.selection_id))
    assert asyncio.run(svc.observe_feedback("好啊")).reward == 1
    assert asyncio.run(svc.observe_feedback("好啊")) is None          # the window is closed
    with pytest.raises(ValueError):
        svc.store.apply_reward(selection.selection_id, reward=1, feedback_text="好啊", now=NOW)
    with pytest.raises(ValueError):
        svc.store.mark_delivered(selection.selection_id, now=NOW)
    assert svc.store.arm_counts(user_id="u1")[selection.action] == 1


def test_two_accounts_never_share_parameters(tmp_path):
    clock = [NOW]
    first, _ = service(tmp_path, clock, user_id="senior-a")
    second, _ = service(tmp_path, clock, user_id="senior-b")
    selection = asyncio.run(first.select("我今天精神不錯"))
    asyncio.run(first.mark_delivered(selection.selection_id))
    asyncio.run(first.observe_feedback("好啊"))
    a_arms = {a.action: a for a in first.store.load_arms(ACTIONS, user_id="senior-a")}
    b_arms = {a.action: a for a in second.store.load_arms(ACTIONS, user_id="senior-b")}
    assert a_arms[selection.action].pull_count == 1
    assert all(item.pull_count == 0 and item.b_vector == arm(item.action).b_vector for item in b_arms.values())
    assert second.store.acceptance_rate(user_id="senior-b") == 0.5


# --- Phase 3: what the context reads -----------------------------------------------------------------------------

def preference(content, *, confidence="high"):
    return {"type": "preference", "content": content, "personalization": {"score": 2, "reason": "t"},
            "future_relevance": {"score": 2, "reason": "t"}, "persistence": {"score": 2, "reason": "t"},
            "confidence": confidence, "sensitive": "none", "event_time": None, "relation": "new", "target_memory_id": None}


def walking(memory, text="今天精神不錯"):
    builder = ContextFeatureBuilder(memory_store=memory, health_store=HealthObservationStore(memory.db_path))
    return builder.build(text, previous_acceptance_rate=0.5, now=NOW).walking_preference


def test_only_confirmed_live_walking_preferences_reach_the_features(tmp_path):
    memory = MemoryStore(tmp_path / "m.db")
    memory.initialize(now=NOW)
    assert walking(memory) == 0.5                                     # nothing known: neutral, not "likes"
    low = memory.save_memory(preference("使用者好像喜歡散步", confidence="low"), 6, "可能吧", now=NOW)
    assert walking(memory) == 0.5                                     # an unconfirmed guess is not used
    sure = memory.save_memory(preference("使用者喜歡晚上散步"), 6, "我喜歡晚上散步", now=NOW)
    assert walking(memory) == 1.0
    row = next(r for r in memory.retrieve_active() if r["id"] == sure)
    memory.manage_memory(sure, expected_updated_at=row["updated_at"], delete=True)
    assert walking(memory) == 0.5                                     # deleted: no longer used
    assert low  # kept only to show the low-confidence row stays unused


def test_a_refused_activity_in_memory_removes_the_walk(tmp_path):
    memory = MemoryStore(tmp_path / "m.db")
    memory.initialize(now=NOW)
    memory.save_memory(preference("使用者不喜歡散步"), 6, "我不喜歡散步", now=NOW)
    builder = ContextFeatureBuilder(memory_store=memory, health_store=HealthObservationStore(memory.db_path))
    context = builder.build("今天精神不錯", previous_acceptance_rate=0.5, now=NOW)
    assert context.walking_preference == 0.0 and "walk_suggestion" not in eligible_actions(context)


# --- Phase 4: safety and care limits come first -------------------------------------------------------------------

class PreferWalk(LinUCB):
    """A policy that has 'learned' walking is best, to show the guardrails still decide."""

    def score_all(self, arms, context):
        return [ScoredAction(a.action, 9.0 if a.action == "walk_suggestion" else 0.0, 0.0, 0.0) for a in arms]


@pytest.mark.parametrize("text", ["我今天好累", "我膝蓋好痛", "最近睡不好", "我很難過"])
def test_a_high_scored_walk_is_never_offered_when_tired_unwell_or_upset(tmp_path, text):
    clock = [NOW]
    memory = MemoryStore(tmp_path / "m.db")
    memory.initialize(now=NOW)
    memory.save_memory(preference("使用者喜歡散步"), 6, "我喜歡散步", now=NOW)
    svc, _ = service(tmp_path, clock, bandit=PreferWalk(), memory=memory)
    assert asyncio.run(svc.select(text)).action != "walk_suggestion"


def test_an_activity_is_not_offered_again_within_thirty_minutes(tmp_path):
    clock = [NOW]
    memory = MemoryStore(tmp_path / "m.db")
    memory.initialize(now=NOW)
    memory.save_memory(preference("使用者喜歡散步"), 6, "我喜歡散步", now=NOW)
    svc, _ = service(tmp_path, clock, bandit=PreferWalk(), memory=memory)
    first = asyncio.run(svc.select("今天天氣不錯"))
    asyncio.run(svc.mark_delivered(first.selection_id))
    asyncio.run(svc.observe_feedback("嗯"))
    clock[0] = NOW + timedelta(minutes=10)
    assert first.action == "walk_suggestion" and asyncio.run(svc.select("今天天氣不錯")).action == "conversation"
    clock[0] = NOW + timedelta(minutes=31)
    assert asyncio.run(svc.select("今天天氣不錯")).action == "walk_suggestion"


def test_an_explicit_refusal_turns_the_same_activity_down_after_the_cooldown(tmp_path):
    clock = [NOW]
    memory = MemoryStore(tmp_path / "m.db")
    memory.initialize(now=NOW)
    memory.save_memory(preference("使用者喜歡散步"), 6, "我喜歡散步", now=NOW)
    svc, _ = service(tmp_path, clock, bandit=LinUCB(alpha=0.0), memory=memory)
    # The walk is chosen first only because it was trained once; then the person refuses it.
    trained = svc.store.create_selection(user_id="u1", scored_action=ScoredAction("walk_suggestion", 0, 0, 0),
                                          context=svc.context_builder.build("今天精神不錯", previous_acceptance_rate=0.5, now=NOW),
                                          now=NOW)
    svc.store.mark_delivered(trained.selection_id, now=NOW)
    svc.store.apply_reward(trained.selection_id, reward=1, feedback_text="好啊", now=NOW)
    clock[0] = NOW + timedelta(hours=1)
    walk = asyncio.run(svc.select("今天精神不錯"))
    asyncio.run(svc.mark_delivered(walk.selection_id))
    assert walk.action == "walk_suggestion"
    assert asyncio.run(svc.observe_feedback("不要，我不想散步")).reward == -1
    clock[0] = NOW + timedelta(hours=2)
    assert asyncio.run(svc.select("今天精神不錯")).action != "walk_suggestion"


class Reply:
    def __init__(self, text):
        self.text = text

    async def generate(self, messages):
        return LLMReply(text=self.text, model="fake", processing_ms=1.0)


CHAT = {"status": "ready", "safety": {"triggered": False}, "route": "chat", "router_reason": "t",
        "decision": {"use_memory": False, "use_health_state": False, "use_rag": False, "tool": None, "reason": "t"}}
BLOCKED = {"status": "blocked_by_safety", "route": None,
           "safety": {"triggered": True, "severity": "emergency", "user_message": "請立即撥打 119。"}}


def test_a_safety_event_closes_the_open_strategy_without_learning(tmp_path):
    """Found 2026-12-02: a stopped turn returned before the open strategy was closed, so the sentence after the
    emergency (「好」 to 「請立即撥打 119」) was learned as accepting the walk suggested before it."""
    clock = [NOW]
    memory = MemoryStore(tmp_path / "m.db")
    memory.initialize(now=NOW)
    memory.save_memory(preference("使用者喜歡散步"), 6, "我喜歡散步", now=NOW)
    svc, _ = service(tmp_path, clock, bandit=PreferWalk(), memory=memory)
    executor = AgentExecutor(llm=Reply("天氣不錯，要不要出去散步走走？"), personalization_provider=svc)
    first = asyncio.run(executor.execute("今天天氣不錯", CHAT))
    assert first.personalization_selection.action == "walk_suggestion"
    blocked = asyncio.run(executor.execute("我胸口好痛喘不過氣", BLOCKED))
    assert blocked.status == "blocked_by_safety" and blocked.personalization_selection is None
    asyncio.run(executor.execute("好", CHAT))
    rows = svc.store.list_interactions(user_id="u1")
    assert rows[0]["reward"] is None and rows[0]["model_updated"] in (0, None)
    assert svc.store.arm_counts(user_id="u1")["walk_suggestion"] == 0


def test_a_late_reply_is_not_feedback_on_an_old_strategy(tmp_path):
    """Found 2026-12-02: the attribution window had no time limit, so the next day's first 「好啊」 rewarded
    yesterday's suggestion. Silence is neither a refusal nor an acceptance."""
    clock = [NOW]
    svc, _ = service(tmp_path, clock)
    selection = asyncio.run(svc.select("我今天精神不錯"))
    asyncio.run(svc.mark_delivered(selection.selection_id))
    clock[0] = NOW + timedelta(days=1)
    assert asyncio.run(svc.observe_feedback("好啊")) is None
    assert svc.store.arm_counts(user_id="u1")[selection.action] == 0
    row = svc.store.list_interactions(user_id="u1")[0]
    assert row["reward"] is None and row["feedback_outcome"] == "feedback_window_expired"


def test_the_analysis_page_counts_the_new_reasons_nothing_was_learned(tmp_path):
    from app.decision_trace.storage import DecisionTraceStore
    from app.personalization.insights import adaptive_insights
    clock = [NOW]
    svc, memory = service(tmp_path, clock)
    late = asyncio.run(svc.select("我今天精神不錯"))
    asyncio.run(svc.mark_delivered(late.selection_id))
    clock[0] = NOW + timedelta(hours=2)
    asyncio.run(svc.observe_feedback("好啊"))                         # too late
    safety = asyncio.run(svc.select("我今天精神不錯"))
    asyncio.run(svc.mark_delivered(safety.selection_id))
    asyncio.run(svc.close_pending_for_safety())                       # an emergency came next
    data = adaptive_insights(memory_store=memory, personalization_store=svc.store,
                             trace_store=DecisionTraceStore(tmp_path / "traces.db"), user_id="u1")
    outcomes = data["learning"]["no_update_outcomes"]
    assert outcomes["feedback_window_expired"] == 1 and outcomes["safety_event_not_strategy_feedback"] == 1
    assert data["learning"]["model_updates"] == 0
    assert "（安全事件" in svc.store.list_interactions(user_id="u1")[1]["feedback_text"]  # the emergency words are not kept
