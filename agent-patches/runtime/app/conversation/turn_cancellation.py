"""Turn-level cancellation for one assistant voice turn.

A confirmed barge-in has to cancel more than the speaker. This context is the
single place that knows what an in-flight assistant turn owns — the LLM stream
consumer, the sentence buffer, the TTS worker, the playback device — so one
idempotent `cancel()` can tear all of it down in a defined order.

It deliberately does **not** touch tool side effects. A committed reminder stays
committed; voice-turn cancellation is not a transaction rollback.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any


logger = logging.getLogger(__name__)

# Turn states, coarse enough to stay readable in a log and fine enough to show
# where a turn died. Not a framework: just an ordered vocabulary.
LISTENING = "LISTENING"
PROCESSING = "PROCESSING"
STREAMING_LLM = "STREAMING_LLM"
SYNTHESIZING = "SYNTHESIZING"
PLAYING = "PLAYING"
INTERRUPTING = "INTERRUPTING"
CANCELLED = "CANCELLED"
COMPLETED = "COMPLETED"

REASON_BARGE_IN = "barge_in"
REASON_SHUTDOWN = "shutdown"
REASON_ERROR = "error"

# Instrumentation points. Recording them here keeps the pipeline free of
# scattered `time.perf_counter()` locals and makes the latency evaluation read
# one structure instead of reconstructing timings from logs.
TIMELINE_MARKS = (
    "speech_end",
    "final_stt_done",
    "plan_ready",
    "agent_started",
    "decision_done",
    "llm_stream_start",
    "first_llm_token",
    "llm_done",
    "first_sentence_ready",
    "first_tts_audio_ready",
    "first_audio_playback",
    "playback_done",
    "user_speech_start",
    "barge_in_confirmed",
    "cancellation_requested",
    "llm_stream_closed",
    "playback_stopped",
    "assistant_complete",
    "delivery_committed",
    "turn_finished",
)


class VoiceTurnCancellation:
    """One cancellable assistant turn.

    `cancelled` flips **synchronously** inside `cancel()` before anything is
    awaited, so every producer sees the stop signal immediately even while the
    teardown itself is still running.
    """

    def __init__(
        self,
        turn_id: int,
        *,
        on_event: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.turn_id = int(turn_id)
        self._clock = clock
        self._on_event = on_event
        self._cancelled = asyncio.Event()
        self._teardown_task: asyncio.Task[None] | None = None
        self._teardown_caller: asyncio.Task | None = None
        self._reason: str | None = None
        self._state = PROCESSING
        self._timeline: dict[str, float] = {}
        self._closers: list[tuple[str, Callable[[], Awaitable[Any] | Any]]] = []
        self._tasks: list[asyncio.Task] = []
        self._discarded_tts_chunks = 0
        self._gate_decisions: list[dict[str, Any]] = []
        self._estimated_onset_lead_s: float | None = None
        self._started_at = clock()

    # ---------------------------------------------------------------- state

    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    @property
    def reason(self) -> str | None:
        return self._reason

    @property
    def state(self) -> str:
        return self._state

    @property
    def timeline(self) -> dict[str, float]:
        return dict(self._timeline)

    @property
    def discarded_tts_chunks(self) -> int:
        """TTS output that finished rendering but was never allowed to play."""
        return self._discarded_tts_chunks

    def set_state(self, state: str) -> None:
        """Advance the turn state; a cancelled turn never goes back to running."""
        if self._state in {CANCELLED, COMPLETED} and state not in {
            CANCELLED,
            COMPLETED,
        }:
            return
        self._state = state
        self._log(state)

    def mark(self, name: str) -> float | None:
        """Stamp a timeline point. The first stamp wins; later ones are ignored."""
        if name not in TIMELINE_MARKS:
            raise ValueError(f"Unknown timeline mark: {name!r}")
        if name in self._timeline:
            return self._timeline[name]
        stamp = self._clock()
        self._timeline[name] = stamp
        self._log(f"mark {name}")
        return stamp

    def mark_at(self, name: str, stamp: float) -> float:
        """Record a point measured elsewhere, such as the VAD's speech end."""
        if name not in TIMELINE_MARKS:
            raise ValueError(f"Unknown timeline mark: {name!r}")
        self._timeline.setdefault(name, stamp)
        return self._timeline[name]

    def elapsed_ms(self, start: str, end: str) -> float | None:
        """Milliseconds between two recorded marks, or None if either is missing."""
        first, last = self._timeline.get(start), self._timeline.get(end)
        if first is None or last is None:
            return None
        return (last - first) * 1000

    def note_discarded_tts(self, count: int = 1) -> None:
        self._discarded_tts_chunks += count

    @property
    def estimated_onset_lead_s(self) -> float | None:
        """Set when `user_speech_start` is an estimate after rejected echo.

        The value is how long the VAD segment had been running on echo before
        the person's speech was recognised. None means the onset is the VAD
        segment start itself, with no estimate involved.
        """
        return self._estimated_onset_lead_s

    def note_estimated_onset(self, lead_s: float) -> None:
        self._estimated_onset_lead_s = float(lead_s)
        self._log(f"user_speech_start estimated {lead_s:.2f}s after segment start")

    @property
    def gate_decisions(self) -> list[dict[str, Any]]:
        """Every echo-gate judgement made while this turn was playing."""
        return list(self._gate_decisions)

    def note_gate_decision(
        self,
        *,
        passed: bool,
        speech_db: float,
        floor_db: float,
        margin_db: float,
    ) -> None:
        self._gate_decisions.append(
            {
                "at": self._clock(),
                "passed": bool(passed),
                "speech_db": round(float(speech_db), 2),
                "floor_db": round(float(floor_db), 2),
                "excess_db": round(float(speech_db - floor_db), 2),
                "margin_db": float(margin_db),
            }
        )
        self._log(
            f"echo_gate {'passed' if passed else 'blocked'} "
            f"excess={speech_db - floor_db:.1f}dB margin={margin_db:g}dB"
        )

    # ------------------------------------------------------------ resources

    def register_closer(
        self,
        name: str,
        closer: Callable[[], Awaitable[Any] | Any],
    ) -> None:
        """Register teardown work, run in registration order on cancel."""
        self._closers.append((name, closer))

    def register_task(self, task: asyncio.Task) -> None:
        """Register a task that must stop producing when the turn is cancelled."""
        self._tasks.append(task)

    # --------------------------------------------------------------- cancel

    async def cancel(self, reason: str) -> bool:
        """Tear the turn down. Safe to call concurrently and repeatedly.

        Returns True for the call that actually performed the teardown, and
        False for callers that arrived while or after it ran. Later callers
        still wait for teardown to finish, so nobody observes a half-torn turn.
        A producer that teardown is already joining cannot join teardown back;
        it returns False immediately so its own cleanup can finish.
        """
        if self._teardown_task is not None:
            current = asyncio.current_task()
            joining_own_teardown = (
                current is self._teardown_task
                or (current in self._tasks and current is not self._teardown_caller)
            )
            # A cancelled producer may request cancellation again in its own
            # finally block. Teardown is waiting for that producer to exit, so
            # joining teardown here would create a dependency cycle.
            if not joining_own_teardown:
                await asyncio.shield(self._teardown_task)
            return False

        # Set before any await: producers must stop immediately, not after
        # teardown finishes.
        self._reason = reason
        self._cancelled.set()
        self.mark("cancellation_requested")
        self.set_state(INTERRUPTING)
        self._log(f"cancelling reason={reason}")
        self._teardown_caller = asyncio.current_task()
        self._teardown_task = asyncio.create_task(
            self._teardown(caller=self._teardown_caller),
            name=f"voice-turn-{self.turn_id}-teardown",
        )
        # Cancellation belongs to the turn, not to the first caller waiting on
        # it. Cancelling that waiter must not abort a resource closer halfway.
        await asyncio.shield(self._teardown_task)
        return True

    async def _teardown(self, *, caller: asyncio.Task | None) -> None:
        try:
            tasks = [task for task in self._tasks if task is not caller]
            for task in tasks:
                if not task.done():
                    task.cancel()
            for task in tasks:
                await asyncio.gather(task, return_exceptions=True)
            for name, closer in self._closers:
                try:
                    pending = closer()
                    if asyncio.iscoroutine(pending) or isinstance(
                        pending, asyncio.Future
                    ):
                        await pending
                except asyncio.CancelledError:
                    # A closer that is itself cancelled must not abort the rest
                    # of the teardown, and must not escape as this turn's error.
                    logger.warning(
                        "turn=%d closer %s was cancelled during teardown",
                        self.turn_id,
                        name,
                    )
                except Exception as exc:
                    logger.warning(
                        "turn=%d closer %s failed during teardown (%s: %s)",
                        self.turn_id,
                        name,
                        type(exc).__name__,
                        exc,
                    )
        finally:
            self.set_state(CANCELLED)
            self._log(
                f"cancelled reason={self._reason} "
                f"discarded_tts={self._discarded_tts_chunks}"
            )

    def complete(self) -> None:
        """Mark a turn that finished delivery without being cancelled."""
        if self.cancelled:
            return
        self.mark("turn_finished")
        self.set_state(COMPLETED)

    async def wait_cancelled(self) -> None:
        await self._cancelled.wait()

    def _log(self, message: str) -> None:
        line = f"turn={self.turn_id} {message}"
        logger.info(line)
        if self._on_event is not None:
            try:
                self._on_event(line)
            except Exception:
                # A closed terminal/log sink must never prevent stop/close or
                # leave concurrent cancel callers waiting forever on teardown.
                logger.warning("turn=%d event callback failed", self.turn_id, exc_info=True)


def latency_summary(turn: VoiceTurnCancellation) -> dict[str, float | None]:
    """The five headline intervals, in milliseconds, or None when unmeasured."""
    return {
        "speech_end_to_first_llm_token_ms": turn.elapsed_ms(
            "speech_end", "first_llm_token"
        ),
        "speech_end_to_first_audio_ms": turn.elapsed_ms(
            "speech_end", "first_audio_playback"
        ),
        "user_speech_start_to_barge_in_confirmed_ms": turn.elapsed_ms(
            "user_speech_start", "barge_in_confirmed"
        ),
        "barge_in_confirmed_to_playback_stopped_ms": turn.elapsed_ms(
            "barge_in_confirmed", "playback_stopped"
        ),
        "user_speech_start_to_playback_stopped_ms": turn.elapsed_ms(
            "user_speech_start", "playback_stopped"
        ),
        "first_sentence_ready_ms": turn.elapsed_ms(
            "llm_stream_start", "first_sentence_ready"
        ),
    }
