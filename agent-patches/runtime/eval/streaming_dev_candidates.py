"""DEVELOPMENT ONLY: candidate Streaming changes, applied by monkeypatching.

Nothing here is imported by production code. ``eval/streaming_dev_benchmark.py``
installs a chosen subset before running the dev set, so candidates can be
compared without editing ``app/``. The selected design is then implemented in
``app/`` properly, with tests.

Candidates
----------
clause    First chunk may end at a natural pause (，、：) once it has a few
          characters, instead of waiting for 18 buffered characters. Later
          chunks keep the production rule. Never splits between digits
          (3,000 / 10:30), inside brackets or quotes, or before "//" (URL).
prime     Right after final STT, render a throw-away "嗯。" on the Kokoro
          thread so the first real render does not pay the post-Whisper MLX
          slowdown (eval/kokoro_after_whisper_probe.py). Overlaps the planner's
          network wait; output is discarded.
keepalive Groq sync and async clients keep idle connections for 120 s instead
          of httpx's 5 s, so the planner and the Final LLM stream reuse a warm
          TLS connection across turns (eval/groq_keepalive_probe.py).
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import app.tts.kokoro_streaming as kokoro_streaming
from app.tts.kokoro_streaming import (
    DEFAULT_MIN_SOFT_SEGMENT_CHARS,
    DEFAULT_SOFT_SPLIT_CHARS,
    STRONG_BOUNDARY,
    IncrementalSentenceChunker,
)

FIRST_CHUNK_MIN_CHARS = 6
FIRST_CHUNK_SOFT_BOUNDARY = re.compile(r"[，,、：:]")
OPENERS = "「『《（(【[“‘"
CLOSERS = "」』》）)】]”’"


def _guarded(buffer: str, index: int) -> bool:
    """True when the punctuation at ``index`` must not end a chunk."""
    before = buffer[index - 1] if index > 0 else ""
    after = buffer[index + 1] if index + 1 < len(buffer) else ""
    char = buffer[index]
    if char in ",:" or char in "，：":
        if before.isdigit() and (after.isdigit() or after == ""):
            # "3,000" / "10:30"; an unfinished "10:" waits for the next token.
            return True
    if char in ":：" and buffer.startswith("//", index + 1):
        return True
    depth = 0
    for ch in buffer[:index]:
        if ch in OPENERS:
            depth += 1
        elif ch in CLOSERS and depth:
            depth -= 1
    return depth > 0


class ClauseFirstChunker(IncrementalSentenceChunker):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._emitted = 0

    def _first_boundary(self) -> int | None:
        buffer = self._buffer
        # Sentence ends behave exactly as in production; guards apply only to
        # the softer pauses this candidate adds.
        strong_match = STRONG_BOUNDARY.search(buffer)
        strong = strong_match.end() if strong_match else None
        soft = None
        if self._emitted == 0:
            soft = next(
                (
                    m.end()
                    for m in FIRST_CHUNK_SOFT_BOUNDARY.finditer(buffer)
                    if len(buffer[: m.end()].strip()) >= FIRST_CHUNK_MIN_CHARS
                    and not _guarded(buffer, m.start())
                ),
                None,
            )
        elif len(buffer.strip()) >= self.soft_split_chars:
            soft = next(
                (
                    m.end()
                    for m in kokoro_streaming.SOFT_BOUNDARY.finditer(buffer)
                    if len(buffer[: m.end()].strip()) >= self.min_soft_segment_chars
                    and not _guarded(buffer, m.start())
                ),
                None,
            )
        ends = [end for end in (strong, soft) if end is not None]
        return min(ends) if ends else None

    def feed(self, text: str) -> list[str]:
        self._buffer += text
        ready: list[str] = []
        while True:
            end = self._first_boundary()
            if end is None:
                break
            segment = self._buffer[:end].strip()
            self._buffer = self._buffer[end:].lstrip()
            if segment:
                ready.append(segment)
                self._emitted += 1
        return ready


_STATE: dict[str, Any] = {"tts": None, "prime_tasks": set()}


def install(candidates: set[str], sv_module: Any) -> dict[str, Any]:
    """Patch the evaluation module and app classes for the chosen candidates."""
    notes: dict[str, Any] = {"candidates": sorted(candidates)}
    if "clause" in candidates:
        kokoro_streaming.IncrementalSentenceChunker = ClauseFirstChunker  # type: ignore[misc]
        notes["clause"] = {
            "first_chunk_min_chars": FIRST_CHUNK_MIN_CHARS,
            "first_chunk_soft_boundary": FIRST_CHUNK_SOFT_BOUNDARY.pattern,
            "later_chunks": f"production rule (soft split at >= {DEFAULT_SOFT_SPLIT_CHARS} buffered, segment >= {DEFAULT_MIN_SOFT_SEGMENT_CHARS})",
        }
    if "prime" in candidates:
        base_tts = sv_module.KokoroProvider

        class RegisteredKokoro(base_tts):  # type: ignore[misc, valid-type]
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                super().__init__(*args, **kwargs)
                _STATE["tts"] = self

        sv_module.KokoroProvider = RegisteredKokoro
        recognizer_cls = sv_module.HybridStreamingRecognizer
        original_verify = recognizer_cls.verify

        async def verify_then_prime(self, *args: Any, **kwargs: Any):
            result = await original_verify(self, *args, **kwargs)
            tts = _STATE["tts"]
            if tts is not None:
                task = asyncio.get_running_loop().create_task(tts.render_audio("嗯。"))
                _STATE["prime_tasks"].add(task)
                task.add_done_callback(_STATE["prime_tasks"].discard)
                task.add_done_callback(lambda t: t.cancelled() or t.exception())
            return result

        recognizer_cls.verify = verify_then_prime
        notes["prime"] = {"text": "嗯。", "trigger": "after final STT verify returns"}
    if "keepalive" in candidates:
        import groq
        import httpx

        limits = httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=120.0)
        base_llm = sv_module.GroqLLMProvider

        class KeepAliveGroq(base_llm):  # type: ignore[misc, valid-type]
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                kwargs.setdefault("client", groq.Groq(http_client=groq.DefaultHttpxClient(limits=limits)))
                kwargs.setdefault(
                    "async_client", groq.AsyncGroq(http_client=groq.DefaultAsyncHttpxClient(limits=limits))
                )
                super().__init__(*args, **kwargs)

        sv_module.GroqLLMProvider = KeepAliveGroq
        notes["keepalive"] = {"keepalive_expiry_s": 120.0}
    return notes
