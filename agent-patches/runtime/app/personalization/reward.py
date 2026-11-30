"""Conservative deterministic reward labels for next-turn feedback."""

from __future__ import annotations

import re

from .schemas import RewardValue


_REJECTION = re.compile(
    r"(?:不要|不想|不用了?|先不用|沒興趣|別了?|不太想|算了)"
)
_ACCEPTANCE_PHRASE = (
    r"(?:好(?:啊|呀|喔|耶)?|可以(?:啊|呀)?|行(?:啊)?|走吧|來吧|想啊|願意)"
)
# A combined reply must consist entirely of explicit agreements. An agreeing
# prefix before a new request (「好啊，可以幫我查天氣嗎」) is not feedback.
_ACCEPTANCE = re.compile(
    rf"^{_ACCEPTANCE_PHRASE}(?:\s*[，,、]\s*{_ACCEPTANCE_PHRASE})*[!！。.]*$"
    r"|(?:好|可以)[，,]那|(?:那就|就這麼辦)"
)
_EXPLICIT_NEUTRAL = re.compile(
    r"(?:我)?(?:再想想|想一下|不確定|還不確定|都可以|隨便|"
    r"還好|普通|沒意見)"
)


def classify_explicit_feedback(user_text: str) -> RewardValue | None:
    """Classify only text that clearly responds to the delivered strategy.

    ``None`` means the utterance may simply start another topic. It must not be
    converted into a neutral bandit update, because doing that teaches from a
    response whose attribution is unknown.
    """
    text = user_text.strip()
    if not text:
        return None
    if _REJECTION.search(text):
        return -1
    if _ACCEPTANCE.search(text):
        return 1
    if _EXPLICIT_NEUTRAL.fullmatch(text.strip(" ，,。.!！")):
        return 0
    return None


def infer_reward(user_text: str) -> RewardValue:
    """Return -1/0/+1 only for explicit rejection, ambiguity, or acceptance."""
    reward = classify_explicit_feedback(user_text)
    return 0 if reward is None else reward


# Reward rule v2 (2026-12-01). v1 above is unchanged and is what the simulation and the paper's results used.
# v2 only adds two cases where an utterance is NOT feedback on the companion strategy, so nothing is learned:
# - the reply asked a memory-care question (「最近睡得好嗎？」): 「好多了」「不想談」 answer that question, and are
#   handled as care feedback (app/care), not as liking or disliking the conversation strategy;
# - refusing a topic (「不想談這個」「換個話題」) is about the topic, not about being kept company.
REWARD_VERSION = "v2"
_TOPIC_REFUSAL = re.compile(
    r"不想(?:談|聊|說|講|提|回答)|不要(?:再)?(?:問|提|講)|別(?:再)?(?:問|提)|換個話題|之後再說|以後再說|下次再說"
)


def classify_strategy_feedback(user_text: str, *, care_question_asked: bool = False) -> tuple[RewardValue | None, str]:
    """(reward, outcome) under rule v2; outcome names why nothing was learned when reward is None."""
    if care_question_asked:
        return None, "care_answer_not_strategy_feedback"
    if _TOPIC_REFUSAL.search(user_text):
        return None, "topic_refusal_not_strategy_feedback"
    reward = classify_explicit_feedback(user_text)
    return reward, ("explicit_feedback" if reward is not None else "no_explicit_feedback")
