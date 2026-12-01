"""Memory-driven care: weights, thresholds and cooldowns, kept in one place.

These are initial values chosen by hand to be conservative (ask rarely, never right after the person said it,
never again after 「不想談」). They have NOT been tuned or validated against data and are not claimed to be optimal;
`evaluation/memory_care_ab.py` only compares configurations on a fixed, synthetic script.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import timedelta


@dataclass(frozen=True, slots=True)
class CareWeights:
    """CareScore = Σ weight·component − repetition·RepetitionPenalty, clipped to [0, 1].

    Every component is in [0, 1] and the positive weights sum to 1, so the score is already normalized.
    """

    relevance: float = 0.20
    importance: float = 0.15
    temporal_urgency: float = 0.15
    followup_need: float = 0.15
    confidence: float = 0.10
    recency: float = 0.10
    user_preference: float = 0.05
    context_suitability: float = 0.10
    repetition_penalty: float = 0.30

    def __post_init__(self) -> None:
        positive = (self.relevance + self.importance + self.temporal_urgency + self.followup_need
                    + self.confidence + self.recency + self.user_preference + self.context_suitability)
        if abs(positive - 1.0) > 1e-6:
            raise ValueError("CareScore positive weights must sum to 1")
        if any(value < 0 for value in (self.relevance, self.importance, self.temporal_urgency, self.followup_need,
                                       self.confidence, self.recency, self.user_preference,
                                       self.context_suitability, self.repetition_penalty)):
            raise ValueError("CareScore weights cannot be negative")


@dataclass(frozen=True, slots=True)
class CareConfig:
    weights: CareWeights = field(default_factory=CareWeights)
    threshold: float = 0.55                     # trigger only above this CareScore
    min_context_suitability: float = 0.5        # below it the moment is never used (question, request, distress)
    max_followups: int = 3                      # per memory; then it is not raised again
    no_answer_cooldown: timedelta = timedelta(days=2)      # asked, no answer: not again for two days
    not_improved_cooldown: timedelta = timedelta(days=2)   # 「還是一樣」: ask again later, not now
    deferred_cooldown: timedelta = timedelta(days=3)       # 「之後再說」
    mentioned_cooldown: timedelta = timedelta(days=1)      # the person brought it up themself
    global_cooldown: timedelta = timedelta(minutes=30)     # one care question at a time across all memories
    max_per_day: int = 2
    response_window: timedelta = timedelta(minutes=30)     # the next turn within this is the answer
    recency_half_life_days: float = 7.0
    # multilingual-E5 puts even unrelated sentences near 0.82–0.84 (measured on the 2026-11-30 demo: 「你好」 against
    # three memories gave 0.82–0.84; 「我女兒昨天打電話給我」 against the daughter memory 0.91), so similarity is
    # rescaled from this floor over this span.
    semantic_floor: float = 0.85
    semantic_span: float = 0.07
    # Phase 5.2 (2026-12-01): a sleep concern the person mentioned counts as this relevant when last night's sleep
    # (Apple 健康 with consent, or the 生活回報) is at least this short against their own usual.
    health_signal_min_shortfall: float = 0.15
    health_signal_relevance: float = 0.5
    upcoming_window: timedelta = timedelta(days=3)
    outcome_window: timedelta = timedelta(days=5)
    low_frequency_factor: float = 2.0           # 「降低頻率」 multiplies cooldowns, and allows one a day

    def for_frequency(self, frequency: str) -> "CareConfig":
        if frequency != "low":
            return self
        factor = self.low_frequency_factor
        return replace(
            self,
            no_answer_cooldown=self.no_answer_cooldown * factor,
            not_improved_cooldown=self.not_improved_cooldown * factor,
            deferred_cooldown=self.deferred_cooldown * factor,
            global_cooldown=max(self.global_cooldown * factor, timedelta(hours=6)),
            max_per_day=1,
            threshold=min(0.95, self.threshold + 0.1),
        )


DEFAULT_CARE_CONFIG = CareConfig()
# A/B/C experiment (evaluation/memory_care_ab.py): B = memory in context but no care, C = this configuration.
