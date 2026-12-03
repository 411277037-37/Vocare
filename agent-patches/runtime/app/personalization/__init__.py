"""Companion-interaction personalization with a local disjoint LinUCB model."""

from .context import ContextFeatureBuilder, eligible_actions
from .delivery import was_strategy_delivered
from .linucb import DEFAULT_ALPHA, LinUCB
from .reward import classify_explicit_feedback, infer_reward
from .schemas import (
    ACTIONS,
    ACTION_INSTRUCTIONS,
    FEATURE_NAMES,
    PersonalizationContext,
    PersonalizationFeedback,
    PersonalizationSelection,
    StrategyAction,
)
from .service import PersonalizationService
from .storage import PersonalizationStore

__all__ = [
    "ACTIONS",
    "ACTION_INSTRUCTIONS",
    "DEFAULT_ALPHA",
    "FEATURE_NAMES",
    "ContextFeatureBuilder",
    "LinUCB",
    "PersonalizationContext",
    "PersonalizationFeedback",
    "PersonalizationSelection",
    "PersonalizationService",
    "PersonalizationStore",
    "StrategyAction",
    "eligible_actions",
    "classify_explicit_feedback",
    "infer_reward",
    "was_strategy_delivered",
]
