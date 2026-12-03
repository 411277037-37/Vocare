"""Fresh core-round first-clause candidate, never imported by production.

Eight-character minimum at natural comma/colon pauses, production numeric,
URL and bracket guards, and unchanged segmentation after the first clause.
No extra TTS worker is introduced: the baseline already has an async worker.
"""
from app.tts.kokoro_streaming import (
    IncrementalSentenceChunker, SOFT_BOUNDARY, STRONG_BOUNDARY, _soft_break_allowed,
)


class FirstClauseChunker(IncrementalSentenceChunker):
    first_min_chars = 8

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._first = True

    def feed(self, text: str) -> list[str]:
        if not self._first:
            return super().feed(text)
        self._buffer += text
        strong = STRONG_BOUNDARY.search(self._buffer)
        soft = next((match for match in SOFT_BOUNDARY.finditer(self._buffer)
                     if len(self._buffer[:match.end()].strip()) >= self.first_min_chars
                     and _soft_break_allowed(self._buffer, match.start())), None)
        boundary = min((m for m in (strong, soft) if m is not None),
                       key=lambda m: m.end(), default=None)
        if boundary is None:
            return []
        first = self._buffer[:boundary.end()].strip()
        self._buffer = self._buffer[boundary.end():].lstrip()
        self._first = False
        return ([first] if first else []) + super().feed("")


def install() -> dict:
    import app.tts.kokoro_streaming as module
    module.IncrementalSentenceChunker = FirstClauseChunker
    return {"first_min_chars": 8, "natural_pauses": SOFT_BOUNDARY.pattern,
            "guards": "unchanged production numeric / URL / bracket guards",
            "later_clauses": "unchanged production rules", "async_tts": "already in baseline"}
