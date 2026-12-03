"""A reply cut into caption lines: what is said one after another and shown one at a time on the chat stage.

The same lines are the units of speech everywhere (the plain reply audio, the moving photo's clips and the
Anam face), so each line is on screen exactly while its own sound plays. Only the breaks are chosen here;
the words are never changed.
"""

from __future__ import annotations

import re

# Two caption lines at the stage's usual width even at the largest text size (about 24-29 characters a line).
CAPTION_MAX = 36
SHORTEST = 6  # a fragment shorter than this ("好的。") joins its neighbour rather than flash by
_SENTENCE_END = re.compile(r"(?<=[。！？!?；;…])|\n+")
_CLAUSE_END = re.compile(r"(?<=[，、：,:])")
# A list item's marker ("- ", "• ", "1. ") at a line start, or after 。：；… where the spoken text has joined the
# lines: layout, not words. It becomes a line break, so each item is its own caption line and is not read out.
_LIST_MARKER = re.compile(r"(?:^|(?<=[\n。！？!?：:；;…]))[ \t]*(?:[-*•‧·]|\d{1,2}[.、)）])[ \t]+")


def reply_parts(text: str) -> list[str]:
    """Sentences (。！？…); a sentence longer than CAPTION_MAX is cut after its commas so each line stays
    within it where a comma allows (a sentence without one is kept whole). A fragment under SHORTEST
    characters joins the line before, or the next one when it comes first. List markers at the start of a
    line (or after 。：；…) end the line before them and are dropped (layout; read aloud they were noise)."""
    sentences = [piece.strip() for piece in _SENTENCE_END.split(_LIST_MARKER.sub("\n", text)) if piece and piece.strip()]
    pieces: list[str] = []
    for sentence in sentences:
        if len(sentence) <= CAPTION_MAX:
            pieces.append(sentence)
            continue
        line = ""
        for clause in (part for part in _CLAUSE_END.split(sentence) if part):
            if line and len(line) + len(clause) > CAPTION_MAX:
                pieces.append(line)
                line = clause
            else:
                line += clause
        if line:
            pieces.append(line)
    parts: list[str] = []
    for piece in pieces:
        if parts and (len(parts[-1]) < SHORTEST or len(piece) < SHORTEST) and len(parts[-1]) + len(piece) <= CAPTION_MAX:
            parts[-1] += piece
        else:
            parts.append(piece)
    return parts or [text.strip()]
