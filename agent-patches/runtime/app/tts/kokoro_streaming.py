"""Sentence-level streaming playback for fast Kokoro/MLX synthesis."""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from app.audio.stream_player import AudioPlaybackError, AudioStreamPlayer
from app.audio.wav_writer import StreamingWavWriter

from .kokoro_provider import KokoroProvider
from .provider import EmptyOutputAudioError


class CancellationSignal(Protocol):
    """The only thing this module needs to know about a cancelled voice turn.

    Structural, so `app.tts` never has to import from `app.conversation`.
    """

    @property
    def cancelled(self) -> bool: ...

    def note_discarded_tts(self, count: int = 1) -> None: ...

    def mark(self, name: str) -> float | None: ...

    def mark_at(self, name: str, stamp: float) -> float: ...


STRONG_BOUNDARY = re.compile(r"[。！？!?；;\n]")
SOFT_BOUNDARY = re.compile(r"[，,：:]")
DEFAULT_SOFT_SPLIT_CHARS = 18
DEFAULT_MIN_SOFT_SEGMENT_CHARS = 8
_OPENERS = "「『《（(【[“‘"
_CLOSERS = "」』》）)】]”’"
_END = object()


def _soft_break_allowed(buffer: str, index: int) -> bool:
    """Whether the comma or colon at ``index`` may end a clause.

    Each clause is rendered on its own, so a pause inside a number, a URL or a
    bracketed title would be read as two separate phrases ("3:" then "30").
    """
    char = buffer[index]
    before = buffer[index - 1] if index else ""
    after = buffer[index + 1 : index + 2]
    if before.isdigit() and (after.isdigit() or not after):
        # "3,000" / "10:30"; a trailing "10:" waits for the next token.
        return False
    if char == ":" and after in ("", "/"):
        # "https://"; a trailing ":" waits to see whether "//" follows.
        return False
    depth = 0
    for previous in buffer[:index]:
        if previous in _OPENERS:
            depth += 1
        elif previous in _CLOSERS and depth:
            depth -= 1
    return depth == 0


class IncrementalSentenceChunker:
    """Convert arbitrary LLM deltas into complete speakable clauses."""

    def __init__(
        self,
        *,
        soft_split_chars: int = DEFAULT_SOFT_SPLIT_CHARS,
        min_soft_segment_chars: int = DEFAULT_MIN_SOFT_SEGMENT_CHARS,
    ) -> None:
        self.soft_split_chars = soft_split_chars
        self.min_soft_segment_chars = min_soft_segment_chars
        self._buffer = ""

    @property
    def pending_text(self) -> str:
        return self._buffer

    def feed(self, text: str) -> list[str]:
        self._buffer += text
        ready: list[str] = []
        while True:
            strong = STRONG_BOUNDARY.search(self._buffer)
            soft = None
            if len(self._buffer.strip()) >= self.soft_split_chars:
                soft = next(
                    (
                        match
                        for match in SOFT_BOUNDARY.finditer(self._buffer)
                        if len(self._buffer[: match.end()].strip())
                        >= self.min_soft_segment_chars
                        and _soft_break_allowed(self._buffer, match.start())
                    ),
                    None,
                )
            boundary = min(
                (match for match in (strong, soft) if match is not None),
                key=lambda match: match.end(),
                default=None,
            )
            if boundary is None:
                break
            segment = self._buffer[: boundary.end()].strip()
            self._buffer = self._buffer[boundary.end() :].lstrip()
            if segment:
                ready.append(segment)
        return ready

    def finish(self) -> list[str]:
        tail = self._buffer.strip()
        self._buffer = ""
        return [tail] if tail else []


@dataclass(slots=True)
class KokoroSentenceStreamResult:
    audio_path: Path
    sentence_count: int
    generation_ms: float
    wall_ms: float
    audio_duration_ms: float
    first_audio_at: float
    playback_done_at: float
    time_to_first_audio_ms: float
    underrun_count: int
    underrun_ms: float
    peak_memory_mb: float | None


class KokoroSentenceStream:
    """Queue completed LLM clauses and play each synthesized result in order."""

    def __init__(
        self,
        provider: KokoroProvider,
        output_path: Path,
        *,
        trusted: bool = False,
        player_factory: Any | None = None,
        cancellation: CancellationSignal | None = None,
        clause_filter: Callable[[str], str] | None = None,
    ) -> None:
        self.provider = provider
        self.output_path = Path(output_path)
        self.cancellation = cancellation
        # Applied to each finished clause before synthesis, e.g. to drop
        # markdown markers from raw LLM deltas. An emptied clause is skipped.
        self.clause_filter = clause_filter
        self.chunker = IncrementalSentenceChunker()
        self._trusted = asyncio.Event()
        if trusted:
            self._trusted.set()
        self._queue: asyncio.Queue = asyncio.Queue()
        self._started_at = time.perf_counter()
        self._player_factory = player_factory or AudioStreamPlayer
        self._task = asyncio.create_task(self._run(), name="kokoro-sentence-stream")
        self._finished = False

    def trust(self) -> None:
        self._trusted.set()

    @property
    def _cancelled(self) -> bool:
        return self.cancellation is not None and self.cancellation.cancelled

    def feed_text(self, text: str) -> None:
        if self._finished:
            raise RuntimeError("Cannot feed a finished Kokoro sentence stream")
        if self._cancelled:
            # A cancelled turn must not grow its own work queue, even if a
            # token was already in flight when the barge-in was confirmed.
            return
        for sentence in self.chunker.feed(text):
            self._enqueue(sentence)

    def _enqueue(self, sentence: str) -> None:
        if self.clause_filter is not None:
            sentence = self.clause_filter(sentence)
            if not sentence:
                return
        if self.cancellation is not None:
            self.cancellation.mark("first_sentence_ready")
        self._queue.put_nowait(sentence)

    async def finish(self) -> KokoroSentenceStreamResult:
        if not self._finished:
            if not self._cancelled:
                # A cancelled turn discards its partial clause instead of
                # speaking half a sentence the user already interrupted.
                for sentence in self.chunker.finish():
                    self._enqueue(sentence)
            self._queue.put_nowait(_END)
            self._finished = True
        return await self._task

    async def abort(self) -> None:
        if self._task.done():
            with contextlib.suppress(BaseException):
                await self._task
            return
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self) -> KokoroSentenceStreamResult:
        await self._trusted.wait()
        writer: StreamingWavWriter | None = None
        player: AudioStreamPlayer | None = None
        generation_ms = 0.0
        sentence_count = 0
        peak_memory_mb: float | None = None
        try:
            while True:
                item = await self._queue.get()
                if item is _END:
                    break
                if self._cancelled:
                    # Queued but not yet started: drop it without synthesizing.
                    continue
                rendered = await self.provider.render_audio(str(item))
                if self._cancelled:
                    # The MLX kernel cannot be stopped once it is running, so a
                    # render that completes after cancellation is discarded here
                    # rather than reaching the writer or the speaker.
                    if self.cancellation is not None:
                        self.cancellation.note_discarded_tts()
                    continue
                generation_ms += rendered.processing_ms
                sentence_count += 1
                if rendered.peak_memory_mb is not None:
                    peak_memory_mb = max(
                        peak_memory_mb or 0.0, rendered.peak_memory_mb
                    )
                if writer is None:
                    if self.cancellation is not None:
                        self.cancellation.mark("first_tts_audio_ready")
                    writer = StreamingWavWriter(
                        self.output_path, rendered.sample_rate
                    )
                    writer.open()
                    player = self._player_factory(
                        rendered.sample_rate, prebuffer_ms=0.0
                    )
                    first_output_hook = getattr(
                        player, "set_first_output_callback", None
                    )
                    if first_output_hook is not None and self.cancellation is not None:
                        first_output_hook(
                            lambda stamp: self.cancellation.mark_at(
                                "first_audio_playback", stamp
                            )
                        )
                elif writer.sample_rate != rendered.sample_rate:
                    raise RuntimeError(
                        "Kokoro changed sample rate during one response"
                    )
                writer.append(rendered.samples)
                player.write(rendered.samples)
                if not player.started:
                    if (
                        getattr(player, "set_first_output_callback", None) is None
                        and self.cancellation is not None
                    ):
                        # Backends that cannot expose their device callback keep
                        # the historical start-boundary approximation. The
                        # default production player uses the exact hook above.
                        self.cancellation.mark("first_audio_playback")
                    # Queue real audio before opening the output device, so its
                    # first callback never emits an initial empty block.
                    player.start()

            if writer is None or player is None or sentence_count == 0:
                raise EmptyOutputAudioError("Kokoro sentence stream produced no audio")
            player.mark_source_finished()
            if not await asyncio.to_thread(player.wait_until_drained):
                raise AudioPlaybackError("Audio playback did not drain before timeout")
            first_audio_at = player.first_output_at
            if first_audio_at is None:
                raise EmptyOutputAudioError("Playback emitted no real audio")
            playback_done_at = getattr(player, "drained_at", None)
            if playback_done_at is None:
                # Test doubles and older compatible players may expose only the
                # blocking drain API. The return boundary is the closest safe
                # completion point for those implementations.
                playback_done_at = time.perf_counter()
            if self.cancellation is not None:
                self.cancellation.mark_at("first_audio_playback", first_audio_at)
                self.cancellation.mark_at("playback_done", playback_done_at)
            audio_path = writer.finalize().resolve()
            wall_ms = (time.perf_counter() - self._started_at) * 1000
            return KokoroSentenceStreamResult(
                audio_path=audio_path,
                sentence_count=sentence_count,
                generation_ms=generation_ms,
                wall_ms=wall_ms,
                audio_duration_ms=writer.duration_ms,
                first_audio_at=first_audio_at,
                playback_done_at=playback_done_at,
                time_to_first_audio_ms=(first_audio_at - self._started_at) * 1000,
                underrun_count=player.underrun_count,
                underrun_ms=player.underrun_ms,
                peak_memory_mb=peak_memory_mb,
            )
        finally:
            if writer is not None and not writer.finalized:
                writer.abort()
            if player is not None:
                player.stop()
