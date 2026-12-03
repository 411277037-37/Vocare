"""Offline contract for optional future strategy learning. No learner or dispatch."""
from dataclasses import dataclass
from typing import Literal, Protocol

Action = Literal["acknowledge", "answer_briefly", "ask_one_followup"]


@dataclass(frozen=True)
class Context:
    interaction: str
    senior_message_count: int


@dataclass(frozen=True)
class Reward:
    """An explicit, confirmed outcome attributable to a completed action."""
    action: Action
    feedback_id: str
    outcome: Literal["confirmed_helpful", "confirmed_unhelpful"]

    def __post_init__(self):
        if not self.feedback_id or self.outcome not in {"confirmed_helpful", "confirmed_unhelpful"}:
            raise ValueError("explicit feedback required")


class StrategyPolicy(Protocol):
    def choose(self, context: Context, allowed_actions: tuple[Action, ...]) -> Action | None: ...
    def observe(self, context: Context, reward: Reward) -> None: ...


def select_allowed_action(policy: StrategyPolicy, context: Context, allowed_actions: tuple[Action, ...]) -> Action | None:
    """Select from an externally approved set without granting authority to send."""
    if not allowed_actions:
        return None
    decision = policy.choose(context, allowed_actions)
    return decision if decision in allowed_actions else None
