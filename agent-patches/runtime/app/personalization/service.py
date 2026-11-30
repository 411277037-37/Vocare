"""Orchestrate feature building, LinUCB selection, and next-turn rewards."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime

from .context import (
    ACTIVITY_ACTIONS,
    ACTIVITY_COOLDOWN,
    ContextFeatureBuilder,
    eligible_actions,
    mentions_bad_weather,
    mentions_current_concern,
    without_outdoor_activity,
    without_recent_activity,
)
from .linucb import LinUCB
from .reward import classify_explicit_feedback
from .schemas import PersonalizationFeedback, PersonalizationSelection
from .storage import PersonalizationStore


DEFAULT_USER_ID = "default"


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

    async def select(self, user_text: str) -> PersonalizationSelection:
        return await asyncio.to_thread(self._select_sync, user_text)

    async def select_with_care(
        self, user_text: str, *, care_need: float, care_receptivity: float, care_triggered: bool,
    ) -> PersonalizationSelection:
        """Selection with this turn's memory-care features; a raised care question limits the actions."""
        return await asyncio.to_thread(
            self._select_sync, user_text, care_need=care_need, care_receptivity=care_receptivity,
            care_triggered=care_triggered,
        )

    def _select_sync(
        self, user_text: str, *, care_need: float = 0.0, care_receptivity: float = 0.0, care_triggered: bool = False,
    ) -> PersonalizationSelection:
        now = self.now_provider()
        acceptance_rate = self.store.acceptance_rate(user_id=self.user_id)
        context = self.context_builder.build(
            user_text,
            previous_acceptance_rate=acceptance_rate,
            now=now,
            care_need=care_need,
            care_receptivity=care_receptivity,
        )
        actions = eligible_actions(
            context, current_concern=mentions_current_concern(user_text), care_triggered=care_triggered,
        )
        self.last_eligible_actions = actions
        actions = without_recent_activity(
            actions,
            activity_recently_delivered=self.store.delivered_since(
                ACTIVITY_ACTIONS, user_id=self.user_id, since=now - ACTIVITY_COOLDOWN,
            ),
        )
        actions = without_outdoor_activity(actions, bad_weather=mentions_bad_weather(user_text))
        if context.fatigue < 0.75 and "conversation" in actions:
            # An untrained policy gives every action the same score. Continue
            # the person's topic on ties instead of introducing an activity.
            # Learned scores still decide; fatigue keeps its rest-first order.
            actions = ("conversation", *(action for action in actions if action != "conversation"))
        scored = self.bandit.select(
            self.store.load_arms(actions, user_id=self.user_id),
            context.to_vector(),
        )
        return self.store.create_selection(
            user_id=self.user_id,
            scored_action=scored,
            context=context,
            now=now,
        )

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
    ) -> PersonalizationFeedback | None:
        return await asyncio.to_thread(self._observe_feedback_sync, user_text)

    def _observe_feedback_sync(
        self,
        user_text: str,
    ) -> PersonalizationFeedback | None:
        pending = self.store.latest_pending(user_id=self.user_id)
        if pending is None:
            return None
        reward = classify_explicit_feedback(user_text)
        if reward is None:
            # This is a new/ambiguous topic, not evidence about the previous
            # strategy. Close the attribution window without training LinUCB.
            self.store.abandon_pending_feedback(
                int(pending["id"]),
                feedback_text=user_text,
                now=self.now_provider(),
            )
            return None
        return self.store.apply_reward(
            int(pending["id"]),
            reward=reward,
            feedback_text=user_text,
            now=self.now_provider(),
        )
