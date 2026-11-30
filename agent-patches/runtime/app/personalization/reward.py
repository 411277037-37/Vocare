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
