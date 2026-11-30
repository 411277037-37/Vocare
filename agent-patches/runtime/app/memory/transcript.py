"""Structured conversation provenance; role-like text remains literal data."""

from __future__ import annotations

import json
from collections.abc import Iterable


CONVERSATION_FORMAT = "memory_turns_v1"


def format_conversation(turns: Iterable[tuple[str, str]]) -> str:
    return json.dumps({"format": CONVERSATION_FORMAT, "turns": [
        {"source_turn_index": index, "user_text": user, "assistant_context": assistant}
        for index, (user, assistant) in enumerate(turns, start=1)
    ]}, ensure_ascii=False)


def parse_conversation(text: str) -> list[dict] | None:
    """Decode the exact runtime format, never infer roles from message bodies."""
    try:
        value = json.loads(text)
    except (ValueError, TypeError):
        return None
    if not isinstance(value, dict) or value.get("format") != CONVERSATION_FORMAT:
        return None
    turns = value.get("turns")
    if not isinstance(turns, list):
        raise ValueError("Structured memory transcript must contain a turns array")
    for index, turn in enumerate(turns, start=1):
        if (not isinstance(turn, dict)
                or type(turn.get("source_turn_index")) is not int
                or turn["source_turn_index"] != index
                or not isinstance(turn.get("user_text"), str)
                or not isinstance(turn.get("assistant_context"), str)):
            raise ValueError("Structured memory transcript has invalid turn provenance")
    return turns
