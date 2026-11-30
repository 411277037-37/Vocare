"""Verify that a selected strategy was actually visible in the final reply."""

from __future__ import annotations

import re

from .schemas import StrategyAction


_DELIVERY_PATTERNS: dict[StrategyAction, re.Pattern[str] | None] = {
    "walk_suggestion": re.compile(r"散步|出去走|走一走|走走|出去逛"),
    "music_suggestion": re.compile(r"聽.{0,3}音樂|放.{0,3}音樂|聽歌|放歌"),
    "conversation": None,
    "rest_suggestion": re.compile(r"休息|歇一下|歇歇|放鬆"),
}


def was_strategy_delivered(action: StrategyAction, reply_text: str) -> bool:
    """Conversation is the response itself; suggestions require visible action wording."""
    pattern = _DELIVERY_PATTERNS[action]
    if pattern is None:
        return bool(reply_text.strip())
    return bool(pattern.search(reply_text))
