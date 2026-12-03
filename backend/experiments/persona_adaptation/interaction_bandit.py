"""Wire-format proposal for a future LinUCB adapter. No storage or updates."""
from dataclasses import dataclass
from math import isfinite

from experiments.persona_adaptation.cycle_strategy import Reward
from experiments.persona_adaptation.interaction_profile import ACTIONS, CONTEXTS, policy_context

FEATURE_VERSION = "interaction-context-v1"
FEATURE_ORDER = ("bias", *CONTEXTS, "recent_senior_message_count")


@dataclass(frozen=True)
class Decision:
    senior_id: int
    user_id: str  # Stable family identity scoped by senior_id, not a display name.
    action: str
    context_json: dict
    context_vector_json: tuple[float, ...]
    predicted_score: float
    delivery_status: str = "selected"
    reward: None = None


def decision(pair, labels, count, allowed, action, imitation_score):
    if action not in ACTIONS or action not in allowed or not isfinite(imitation_score):
        return None
    context = policy_context(labels, count)
    if context is None or set(labels) - set(CONTEXTS):
        return None
    senior, family = pair
    return Decision(senior, str(family), action, {"version": FEATURE_VERSION, "labels": sorted(labels)},
                    (1., *(float(label in labels) for label in CONTEXTS), min(max(count, 0), 20) / 20),
                    imitation_score)


def verified_feedback(delivery_status, recorded_action, feedback: Reward):
    """Map only an explicit outcome for the action that was actually delivered."""
    if delivery_status != "delivered" or recorded_action != feedback.action:
        return None
    return {"reward": 1 if feedback.outcome == "confirmed_helpful" else -1,
            "feedback_id": feedback.feedback_id}
