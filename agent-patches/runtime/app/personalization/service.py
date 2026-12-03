"""Orchestrate feature building, LinUCB selection, and next-turn rewards."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace as dataclass_replace
from collections.abc import Callable
from datetime import datetime
from typing import Any

from .context import (
    ACTIVITY_ACTIONS,
    ACTIVITY_COOLDOWN,
    ContextFeatureBuilder,
    eligible_actions,
    exclusion_reason,
    mentions_bad_weather,
    mentions_current_concern,
    requested_activity,
    without_outdoor_activity,
    without_recent_activity,
)
from datetime import timedelta

from .linucb import LinUCB
from .reward import REWARD_VERSION, classify_strategy_feedback
from .schemas import (
    ACTIONS,
    ACTIVE_FEATURE_SCHEMA,
    FEATURE_SCHEMAS,
    SHADOW_FEATURE_SCHEMA,
    PersonalizationFeedback,
    PersonalizationSelection,
    model_version,
    schema_dimension,
    shadow_user_id,
)
from .storage import PersonalizationStore
from .wellbeing import NO_SIGNALS, WellbeingFeatures


DEFAULT_USER_ID = "default"
# Feedback is the person's answer to a suggestion they just heard: only a sentence within this time of delivery is read
# as feedback (the same window memory care uses for its answers). A later sentence closes the window without learning,
# so silence is neither a refusal nor an acceptance (2026-12-02: the next day's 「好啊」 rewarded yesterday's walk).
FEEDBACK_WINDOW = timedelta(minutes=30)
# An activity the person explicitly refused is not suggested again for this long (2026-12-02: one refusal could be
# outweighed and the same walk offered again after the 30-minute cooldown). A hand-chosen, conservative value; not tuned.
REFUSED_ACTIVITY_COOLDOWN = timedelta(hours=24)
REFUSABLE_ACTIONS = ("walk_suggestion", "music_suggestion", "rest_suggestion")
SAFETY_EVENT_TEXT = "（安全事件：不作為策略回饋）"  # stored instead of the person's emergency words
# The person asked for the activity themselves (「我想去散步」): the two rules that keep the Agent from nagging (the
# 30-minute cooldown and the 24-hour pause after a refusal) do not hide it, and the turn's strategy is that activity.
# Nothing is learned from it (the person chose, not LinUCB), and the record lifts an earlier refusal's pause.
USER_REQUEST_SOURCE = "user_request"
# observe_feedback without a decision id: the latest delivered decision (CLI, simulations and older callers).
# The Agent always names the decision its previous reply carried (2026-12-02 final fixes).
ANY_PENDING: Any = object()


class PersonalizationService:
    def __init__(
        self,
        *,
        store: PersonalizationStore,
        context_builder: ContextFeatureBuilder,
        bandit: LinUCB | None = None,
        now_provider: Callable[[], datetime] | None = None,
        user_id: str = DEFAULT_USER_ID,
    ) -> None:
        if not user_id.strip():
            raise ValueError("user_id cannot be blank")
        self.store = store
        self.context_builder = context_builder
        self.bandit = bandit or LinUCB()
        self.now_provider = now_provider or (lambda: datetime.now().astimezone())
        self.user_id = user_id.strip()
        self.last_eligible_actions: tuple[str, ...] = ()  # for the decision trace
        self.last_decision: dict[str, Any] | None = None  # this turn's LinUCB decision, for the decision trace
        self.last_feedback: dict[str, Any] | None = None  # what this turn's sentence did to the previous decision

    async def select(self, user_text: str) -> PersonalizationSelection:
        return await asyncio.to_thread(self._select_sync, user_text)

    async def select_with_care(
        self, user_text: str, *, care_need: float, care_receptivity: float, care_triggered: bool,
        wellbeing: WellbeingFeatures | None = None,
    ) -> PersonalizationSelection:
        """Selection with this turn's memory-care features; a raised care question limits the actions.
        `wellbeing` feeds only the shadow model (feature schema v3) until it is promoted."""
        return await asyncio.to_thread(
            self._select_sync, user_text, care_need=care_need, care_receptivity=care_receptivity,
            care_triggered=care_triggered, wellbeing=wellbeing,
        )

    def _select_sync(
        self, user_text: str, *, care_need: float = 0.0, care_receptivity: float = 0.0, care_triggered: bool = False,
        wellbeing: WellbeingFeatures | None = None,
    ) -> PersonalizationSelection:
        started = time.perf_counter()
        self.last_decision = None
        now = self.now_provider()
        acceptance_rate = self.store.acceptance_rate(user_id=self.user_id)
        context = self.context_builder.build(
            user_text,
            previous_acceptance_rate=acceptance_rate,
            now=now,
            care_need=care_need,
            care_receptivity=care_receptivity,
        )
        concern = mentions_current_concern(user_text)
        actions = eligible_actions(context, current_concern=concern, care_triggered=care_triggered)
        # Why each action is not a candidate this turn (rules decide this, never LinUCB).
        excluded = {action: exclusion_reason(context, action, current_concern=concern, care_triggered=care_triggered)
                    for action in ACTIONS if action not in actions}
        # A long-term dislike in memory (「我不喜歡聽音樂」) stays a reason for as long as the memory is active, not
        # 24 hours; deleting or changing the memory brings the activity back (walking already works this way through
        # walking_preference).
        disliked = set(getattr(self.context_builder, "last_disliked_activities", ()) or ())
        if disliked & set(actions):
            before = actions
            actions = tuple(action for action in actions if action not in disliked) or ("conversation",)
            excluded.update({action: "long_term_dislike" for action in before if action not in actions})
        requested = requested_activity(user_text)
        if requested not in actions or (requested == "walk_suggestion" and mentions_bad_weather(user_text)):
            requested = None  # a rule (concern, care question, tiredness, memory, weather) still keeps it out
        before = actions
        actions = without_recent_activity(
            actions,
            activity_recently_delivered=self.store.delivered_since(
                ACTIVITY_ACTIONS, user_id=self.user_id, since=now - ACTIVITY_COOLDOWN,
            ),
        )
        excluded.update({action: "activity_cooldown_30min" for action in before if action not in actions})
        refused = self.store.refused_since(REFUSABLE_ACTIONS, user_id=self.user_id, since=now - REFUSED_ACTIVITY_COOLDOWN)
        if requested is not None:
            # The cooldown and the refusal pause only stop the Agent from offering again; the person's own request
            # is answered, and nothing else is offered on top of it.
            actions = (requested,)
            for action in ACTIONS:
                if action != requested:
                    excluded.setdefault(action, "user_requested_other_activity")
            refused = set()
        if refused:
            before = actions
            actions = tuple(action for action in actions if action not in refused) or ("conversation",)
            excluded.update({action: "refused_within_24h" for action in before if action not in actions})
        before = actions
        actions = without_outdoor_activity(actions, bad_weather=mentions_bad_weather(user_text))
        excluded.update({action: "bad_weather" for action in before if action not in actions})
        for action in actions:
            excluded.pop(action, None)  # a fallback may restore conversation
        if context.fatigue < 0.75 and "conversation" in actions:
            # An untrained policy gives every action the same score. Continue
            # the person's topic on ties instead of introducing an activity.
            # Learned scores still decide; fatigue keeps its rest-first order.
            actions = ("conversation", *(action for action in actions if action != "conversation"))
        self.last_eligible_actions = actions
        arms = self.store.load_arms(actions, user_id=self.user_id)
        vector = context.to_vector()
        score_all = getattr(self.bandit, "score_all", None)
        if callable(score_all):
            scores = score_all(arms, vector)
            scored = max(scores, key=lambda item: item.score)  # max() keeps the first action on ties, as select() does
        else:  # a policy that only selects (test doubles): the chosen action's score is all there is
            scored = self.bandit.select(arms, vector)
            scores = [scored]
        if requested is not None:
            source = USER_REQUEST_SOURCE
        elif len(actions) == 1:
            source = "care_rule" if care_triggered else "concern_rule" if concern else "single_allowed"
        elif all(arm.pull_count == 0 for arm in arms):
            source = "default"  # cold start: nothing learned yet, the tie keeps the safe first action
        else:
            source = "linucb"

        # Shadow model (feature schema v3): scored and stored beside production, never chooses.
        features = wellbeing or NO_SIGNALS
        shadow_vector = (*vector, *features.values())
        shadow_arms = self.store.load_arms(actions, user_id=shadow_user_id(self.user_id),
                                           dimension=schema_dimension(SHADOW_FEATURE_SCHEMA))
        shadow_scores = (score_all(shadow_arms, shadow_vector) if callable(score_all)
                         else [self.bandit.select(shadow_arms, shadow_vector)])
        shadow_pick = max(shadow_scores, key=lambda item: item.score)
        round4 = lambda value: round(float(value), 4)
        score_rows = [{"action": item.action, "expected_reward": round4(item.exploitation),
                       "exploration": round4(item.exploration), "ucb": round4(item.score), "allowed": True,
                       "selected": item.action == scored.action} for item in scores]
        score_rows += [{"action": action, "allowed": False, "excluded_reason": reason, "selected": False}
                       for action, reason in excluded.items()]
        alpha = float(getattr(self.bandit, "alpha", float("nan")))
        production_version = model_version(ACTIVE_FEATURE_SCHEMA, alpha)
        shadow_version = model_version(SHADOW_FEATURE_SCHEMA, alpha)
        selection = self.store.create_selection(
            user_id=self.user_id,
            scored_action=scored,
            context=context,
            now=now,
            decision={
                "feature_schema_version": ACTIVE_FEATURE_SCHEMA, "model_version": production_version,
                "selection_source": source,
                "scores": [row for row in score_rows if row["allowed"]],
                "shadow_context_vector": shadow_vector, "shadow_model_version": shadow_version,
                "care_question": care_triggered,
            },
        )
        records = getattr(self.context_builder, "last_health_record_count", None)
        health_data = None if records is None else ("recorded" if records else "missing")
        if health_data is not None:
            selection = dataclass_replace(selection, health_data=health_data)
        self.last_decision = {
            "decision_id": selection.selection_id,
            "health_data": health_data,
            "feature_schema_version": ACTIVE_FEATURE_SCHEMA, "model_version": production_version,
            "feature_names": list(FEATURE_SCHEMAS[ACTIVE_FEATURE_SCHEMA]),
            "context": {name: round4(value) for name, value in context.to_dict().items()},
            "allowed_actions": list(actions), "excluded_actions": excluded,
            "scores": score_rows, "selected": scored.action, "selection_source": source,
            "cold_start": all(arm.pull_count == 0 for arm in arms),
            "pull_counts": {arm.action: arm.pull_count for arm in arms},
            "shadow": {
                "feature_schema_version": SHADOW_FEATURE_SCHEMA, "model_version": shadow_version,
                "wellbeing": features.to_dict(), "data_quality": features.quality,
                "scores": [{"action": item.action, "ucb": round4(item.score)} for item in shadow_scores],
                "would_select": shadow_pick.action, "used_for_selection": False,
            },
            "simulated": False,
            "linucb_ms": round((time.perf_counter() - started) * 1000, 2),
        }
        return selection

    async def close_pending_for_safety(self) -> bool:
        """A safety event ends the open strategy's feedback window; nothing is learned and the words are not kept."""
        return await asyncio.to_thread(self._close_pending_for_safety_sync)

    def _close_pending_for_safety_sync(self) -> bool:
        pending = self.store.latest_pending(user_id=self.user_id)
        if pending is None:
            return False
        self.store.abandon_pending_feedback(int(pending["id"]), feedback_text=SAFETY_EVENT_TEXT, now=self.now_provider(),
                                            outcome="safety_event_not_strategy_feedback", reward_version=REWARD_VERSION)
        return True

    async def mark_delivered(self, selection_id: int) -> None:
        await asyncio.to_thread(
            self.store.mark_delivered,
            selection_id,
            now=self.now_provider(),
        )

    async def abandon(self, selection_id: int) -> None:
        await asyncio.to_thread(self.store.abandon, selection_id)

    async def observe_feedback(
        self,
        user_text: str,
        *,
        decision_id: Any = ANY_PENDING,
    ) -> PersonalizationFeedback | None:
        """Read this sentence as the answer to a delivered strategy.

        `decision_id` is the decision the previous reply carried (None when it carried none); any other open decision
        is closed without learning, however recent it is. Feedback is tied to the reply it answers, not only to time.
        """
        return await asyncio.to_thread(self._observe_feedback_sync, user_text, decision_id)

    def _observe_feedback_sync(
        self,
        user_text: str,
        decision_id: Any = ANY_PENDING,
    ) -> PersonalizationFeedback | None:
        self.last_feedback = None
        pending = self.store.latest_pending(user_id=self.user_id)
        if pending is None:
            return None
        now = self.now_provider()
        closing = None
        if decision_id is not ANY_PENDING and (decision_id is None or int(pending["id"]) != int(decision_id)):
            # Another turn came between, the Agent restarted, or the previous reply was not this decision's.
            closing = "not_reply_to_decision"
        elif pending.get("selection_source") == USER_REQUEST_SOURCE:
            closing = "user_request_not_learned"
        if closing is not None:
            self.store.abandon_pending_feedback(int(pending["id"]), feedback_text=user_text, now=now,
                                                outcome=closing, reward_version=REWARD_VERSION)
            self.last_feedback = {"decision_id": int(pending["id"]), "action": pending["action"], "reward": None,
                                  "model_updated": False, "outcome": closing, "reward_version": REWARD_VERSION}
            return None
        delivered_at = _parse_time(pending.get("delivered_at"))
        if delivered_at is not None and now - delivered_at > FEEDBACK_WINDOW:
            self.store.abandon_pending_feedback(int(pending["id"]), feedback_text=user_text, now=now,
                                                outcome="feedback_window_expired", reward_version=REWARD_VERSION)
            self.last_feedback = {"decision_id": int(pending["id"]), "action": pending["action"], "reward": None,
                                  "model_updated": False, "outcome": "feedback_window_expired",
                                  "reward_version": REWARD_VERSION}
            return None
        # Reward rule v2: an answer to a memory-care question or a refused topic teaches nothing (see reward.py).
        reward, outcome = classify_strategy_feedback(user_text, care_question_asked=bool(pending.get("care_question")))
        record = {"decision_id": int(pending["id"]), "action": pending["action"], "reward_version": REWARD_VERSION,
                  "model_version": pending.get("model_version"), "selection_source": pending.get("selection_source"),
                  "outcome": outcome}
        if reward is None:
            # This is a new/ambiguous topic, not evidence about the previous
            # strategy. Close the attribution window without training LinUCB.
            self.store.abandon_pending_feedback(
                int(pending["id"]),
                feedback_text=user_text,
                now=self.now_provider(),
                outcome=outcome,
                reward_version=REWARD_VERSION,
            )
            self.last_feedback = {**record, "reward": None, "model_updated": False}
            return None
        feedback = self.store.apply_reward(
            int(pending["id"]),
            reward=reward,
            feedback_text=user_text,
            now=self.now_provider(),
            reward_version=REWARD_VERSION,
        )
        self.last_feedback = {**record, "reward": reward, "model_updated": True,
                              "shadow_updated": bool(pending.get("shadow_context_vector_json"))}
        return feedback


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None
