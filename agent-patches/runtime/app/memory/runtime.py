"""Long-term-memory lifecycle for interactive text and voice conversations."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from datetime import datetime
from typing import Any

from app.llm.provider import ConversationHistory

from .context import (
    DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
    build_memory_system_prompt,
    select_context_memories,
)
from .extractor import extract_candidate_memories
from .semantic import MemorySemanticRetriever
from .service import MemoryExtractionSummary, MemorySourceTurn, extract_pending_memories
from .storage import MemoryStore
from .transcript import format_conversation


DEFAULT_MEMORY_IDLE_SECONDS = 120.0
PRODUCTION_MEMORY_IDLE_SECONDS = 30.0 * 60.0
# One extraction request covers at most this many turns. Larger indexed batches
# ran out of the extraction model's completion budget (Groq 400
# json_validate_failed / max completion tokens) and the whole backlog was kept
# unsaved: in the 2026-10-13 workload replay 37- and 20-turn batches always
# failed, 10-turn batches sometimes, 5-turn batches never.
MAX_EXTRACTION_BATCH_TURNS = 5
# After a failed extraction (e.g. a dropped connection), try again after another
# idle period instead of waiting for the person's next conversation.
MAX_IDLE_RETRIES = 3


def _combine_summaries(summaries: list[MemoryExtractionSummary]) -> MemoryExtractionSummary:
    if len(summaries) == 1:
        return summaries[0]
    return MemoryExtractionSummary(**{
        item.name: (tuple(row for summary in summaries for row in summary.stored_row_ids)
                    if item.name == "stored_row_ids" else sum(getattr(summary, item.name) for summary in summaries))
        for item in fields(MemoryExtractionSummary)
    })
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PendingConversationTurn:
    user_text: str
    assistant_text: str
    observed_at: datetime = field(default_factory=lambda: datetime.now().astimezone())
    reminder_id: int | None = None
    reminder_operation: str | None = None
    photo_id: str | None = None
    turn_id: str | None = None


def format_pending_conversation(
    turns: list[PendingConversationTurn], *, indexed: bool = False,
) -> str:
    """Keep context separately from evidence; every turn has a structural index."""
    return format_conversation((turn.user_text, turn.assistant_text) for turn in turns)


class ConversationMemoryRuntime:
    """Buffer turns and run slow extraction away from the audio event loop."""

    def __init__(
        self,
        *,
        store: MemoryStore,
        history: ConversationHistory,
        base_system_prompt: str,
        idle_seconds: float = DEFAULT_MEMORY_IDLE_SECONDS,
        token_budget: int = DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
        extractor: Callable[..., list[dict[str, Any]]] = extract_candidate_memories,
        retriever: MemorySemanticRetriever | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        if not math.isfinite(idle_seconds) or idle_seconds <= 0:
            raise ValueError("idle_seconds must be finite and positive")
        if token_budget < 1:
            raise ValueError("token_budget must be at least 1")
        self.store = store
        self.history = history
        self.base_system_prompt = base_system_prompt.strip()
        self.idle_seconds = idle_seconds
        self.token_budget = token_budget
        self.extractor = extractor
        self.retriever = retriever
        self.on_status = on_status

        self._pending: list[PendingConversationTurn] = []
        self._pending_lock = asyncio.Lock()
        self._extraction_lock = asyncio.Lock()
        self._idle_task: asyncio.Task[None] | None = None
        self._failed_attempts = 0
        self._background_tasks: set[asyncio.Task[MemoryExtractionSummary | None]] = set()
        self._shutdown_task: asyncio.Task[MemoryExtractionSummary | None] | None = None
        self._closed = False

    def initialize(self) -> tuple[int, int]:
        """Expire stale rows, backfill vectors, then inject eligible memories."""
        expired_count = self.store.initialize()
        known = {turn.turn_id for turn in self._pending}
        self._pending.extend(self._decode_turn(row) for row in self.store.pending_turns() if row["turn_id"] not in known)
        self._backfill_embeddings()
        recalled_count = self.refresh_context()
        return expired_count, recalled_count

    @staticmethod
    def _decode_turn(row: dict) -> PendingConversationTurn:
        return PendingConversationTurn(row["user_text"], row["assistant_text"],
            datetime.fromisoformat(row["observed_at"]), row["reminder_id"], row["reminder_operation"],
            row["photo_id"], row["turn_id"])

    def resume_pending(self) -> None:
        """Called by a ready entrypoint on its owning event loop."""
        if self._pending and not self._closed:
            self._start_extraction(reason="recovery")

    def _backfill_embeddings(self) -> int:
        """Pay the migration cost at startup rather than mid-conversation.

        Missing vectors are not an error: extraction backfills lazily too, so a
        failure here only means the first extraction does the work instead.
        """
        if self.retriever is None:
            return 0
        try:
            embedded = self.retriever.backfill_store(self.store)
        except Exception as exc:
            self._notify(
                f"Memory embedding backfill was skipped ({type(exc).__name__}: "
                f"{exc}); relation matching will fall back until it succeeds."
            )
            return 0
        if embedded:
            self._notify(f"Memory embedding backfill indexed {embedded} memory/memories.")
        return embedded

    def refresh_context(self, *, now: datetime | None = None) -> int:
        memories = select_context_memories(self.store.retrieve_active(now=now), now=now)
        self.history.system_prompt = build_memory_system_prompt(
            self.base_system_prompt,
            memories,
            token_budget=self.token_budget,
        )
        return len(memories)

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    @property
    def is_closed(self) -> bool:
        """True as soon as shutdown starts, not only after its flush finishes."""
        return self._closed

    async def add_turn(
        self,
        user_text: str,
        assistant_text: str,
        *,
        reminder_id: int | None = None,
        reminder_operation: str | None = None,
        photo_id: str | None = None,
        turn_id: str | None = None,
    ) -> None:
        """Buffer one delivered exchange; pass the reminder a tool committed in it."""
        if self._closed:
            raise RuntimeError("Memory runtime is closed")
        user = user_text.strip()
        assistant = assistant_text.strip()
        if not user or not assistant:
            raise ValueError("Both final STT text and assistant reply are required")
        if photo_id is not None and (not isinstance(photo_id, str) or not photo_id.strip()):
            raise ValueError("photo_id must be a non-empty string")
        if (reminder_id is None) != (reminder_operation is None) or (
            reminder_operation not in {None, "create", "update"}
        ):
            raise ValueError("A reminder turn needs both an ID and a create/update operation")

        async with self._pending_lock:
            # A producer may have passed the first check, then waited while
            # shutdown closed admission. Do not append behind the final flush.
            if self._closed:
                raise RuntimeError("Memory runtime is closed")
            # This short local commit has no awaited cancellation window.
            # The slow extraction/model work remains outside the audio loop.
            row = self.store.enqueue_turn(user, assistant, turn_id=turn_id,
                reminder_id=reminder_id, reminder_operation=reminder_operation, photo_id=photo_id)
            if row is None:
                if reminder_operation == "update":
                    # Saving is paused but the stale reminder time was retired.
                    try:
                        self.refresh_context()
                    except Exception as exc:
                        self._notify(f"Memory context refresh after a paused reminder update failed ({type(exc).__name__}).")
                return
            if not any(turn.turn_id == row["turn_id"] for turn in self._pending):
                self._pending.append(self._decode_turn(row))
        self._failed_attempts = 0
        self._reset_idle_timer()

    async def extract_now(
        self,
        *,
        reason: str = "manual",
    ) -> MemoryExtractionSummary | None:
        """Wait for an owned extraction job; cancelling this wait does not abort it.

        ``to_thread`` cannot stop a committing SQLite worker. Keep that worker
        owned by the runtime so cancellation cannot restore its snapshot and
        race a second extraction. Shutdown joins these jobs before flushing.
        """
        if self._closed and reason != "shutdown":
            raise RuntimeError("Memory runtime is closed")
        return await asyncio.shield(self._start_extraction(reason=reason))

    def _start_extraction(self, *, reason: str) -> asyncio.Task[MemoryExtractionSummary | None]:
        task = asyncio.create_task(
            self._extract_pending(reason=reason), name="memory-background-extraction",
        )
        self._background_tasks.add(task)
        task.add_done_callback(self._background_done)
        return task

    async def _extract_pending(self, *, reason: str) -> MemoryExtractionSummary | None:
        """Own the lock and snapshot until the worker's real outcome is known."""
        async with self._extraction_lock:
            snapshot = await self._take_snapshot()
            if not snapshot:
                return None
            self._notify(
                f"Memory extraction started ({reason}, {len(snapshot)} turn(s))."
            )
            # Bounded batches, oldest first, so later evidence can still update
            # rows committed from earlier turns. A failed batch is retried as
            # two halves; when a single turn still fails, it and every later
            # turn are restored in order for the next attempt.
            size = MAX_EXTRACTION_BATCH_TURNS
            queue = [snapshot[start:start + size] for start in range(0, len(snapshot), size)]
            summaries: list[MemoryExtractionSummary] = []
            while queue:
                batch = queue.pop(0)
                try:
                    summaries.append(await self._extract_batch(batch))
                except Exception as exc:
                    if len(batch) > 1:
                        self._notify(
                            f"Memory extraction of {len(batch)} turn(s) failed "
                            f"({type(exc).__name__}); retrying in smaller parts."
                        )
                        middle = len(batch) // 2
                        queue[:0] = [batch[:middle], batch[middle:]]
                        continue
                    await self._restore_snapshot([*batch, *(turn for rest in queue for turn in rest)])
                    if summaries:
                        self._finish_extraction(summaries)
                    raise
                except BaseException:
                    await self._restore_snapshot([*batch, *(turn for rest in queue for turn in rest)])
                    raise
            self._failed_attempts = 0
            return self._finish_extraction(summaries)

    async def _extract_batch(self, batch: list[PendingConversationTurn]) -> MemoryExtractionSummary:
        source = format_pending_conversation(batch, indexed=len(batch) > 1)
        source_turns = tuple(
            MemorySourceTurn(
                turn.user_text, turn.observed_at,
                reminder_id=turn.reminder_id, reminder_operation=turn.reminder_operation,
                photo_id=turn.photo_id,
                assistant_context=turn.assistant_text,
            )
            for turn in batch
        )
        return await asyncio.to_thread(
            extract_pending_memories,
            [source],
            store=self.store,
            extractor=self.extractor,
            retriever=self.retriever,
            source_turns=source_turns,
            outbox_ids=tuple(turn.turn_id for turn in batch if turn.turn_id is not None) or None,
        )

    def _finish_extraction(self, summaries: list[MemoryExtractionSummary]) -> MemoryExtractionSummary:
        summary = _combine_summaries(summaries)
        # Persistence has already committed. A derived-context read/build
        # failure must not turn that commit into a reported extraction
        # failure or cause a retry of the same evidence.
        try:
            recalled = self.refresh_context()
            context_status = f"{recalled} active recalled"
        except Exception as exc:
            context_status = "context refresh deferred"
            self._notify(
                "Memory extraction committed, but context refresh failed "
                f"({type(exc).__name__}: {exc}); previous context retained."
            )
        self._notify(
            "Memory extraction completed: "
            f"{summary.stored_count} stored, {summary.rejected_count} rejected, "
            f"{summary.health_observation_count} health observation(s), "
            f"{summary.expired_count} expired; {context_status}; "
            f"{summary.relation_candidate_count} memory/memories compared."
        )
        if summary.semantic_fallback_count:
            self._notify(
                "Memory semantic retrieval was unavailable for "
                f"{summary.semantic_fallback_count} source(s); relation "
                "matching used the bounded recency window instead."
            )
        return summary

    async def shutdown(self) -> MemoryExtractionSummary | None:
        """Drain one owned cleanup before returning, even if a waiter is cancelled.

        SQLite/API thread workers cannot be cancelled safely. Concurrent callers
        join the same job; cancellation is re-raised only after it has finished,
        so callers may close their clients without racing an active extraction.
        A subsequent call after cleanup is complete still returns None.
        """
        if self._shutdown_task is None:
            self._closed = True
            self._shutdown_task = asyncio.create_task(
                self._shutdown_owned(), name="memory-shutdown",
            )
        elif self._shutdown_task.done():
            return None
        operation = self._shutdown_task
        cancellation = None
        while True:
            try:
                result = await asyncio.shield(operation)
                break
            except asyncio.CancelledError as exc:
                if operation.cancelled():
                    raise
                cancellation = cancellation or exc
        if cancellation is not None:
            raise cancellation
        return result

    async def _shutdown_owned(self) -> MemoryExtractionSummary | None:
        """Only the runtime owns this task; individual shutdown waiters shield it."""
        timer = self._idle_task
        self._idle_task = None
        if timer is not None:
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)

        if self._background_tasks:
            await asyncio.gather(*tuple(self._background_tasks), return_exceptions=True)
        try:
            return await self.extract_now(reason="shutdown")
        except Exception as exc:
            self._notify(f"Memory extraction failed during shutdown: {exc}")
            return None

    def _reset_idle_timer(self) -> None:
        if self._idle_task is not None:
            self._idle_task.cancel()
        self._idle_task = asyncio.create_task(
            self._wait_for_idle(),
            name="memory-idle-timer",
        )

    async def _wait_for_idle(self) -> None:
        # A cancelled timer ends as cancelled (nothing is extracted); the
        # shutdown path gathers it with return_exceptions=True.
        try:
            await asyncio.sleep(self.idle_seconds)
        finally:
            if self._idle_task is asyncio.current_task():
                self._idle_task = None

        self._start_extraction(reason="idle")

    def _background_done(
        self,
        task: asyncio.Task[MemoryExtractionSummary | None],
    ) -> None:
        self._background_tasks.discard(task)
        try:
            task.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            self._notify(f"Memory background extraction failed: {exc}")
            if not self._closed and self._pending and self._failed_attempts < MAX_IDLE_RETRIES:
                self._failed_attempts += 1
                self._notify(f"Memory extraction will retry after the next idle period ({self._failed_attempts}/{MAX_IDLE_RETRIES}).")
                self._reset_idle_timer()

    async def _take_snapshot(self) -> list[PendingConversationTurn]:
        async with self._pending_lock:
            snapshot = self._pending
            self._pending = []
        return snapshot

    async def _restore_snapshot(self, snapshot: list[PendingConversationTurn]) -> None:
        async with self._pending_lock:
            live = {row["turn_id"] for row in self.store.pending_turns()}
            snapshot = [turn for turn in snapshot if turn.turn_id is None or turn.turn_id in live]
            # Failed older turns must remain before anything said during extraction.
            self._pending = [*snapshot, *self._pending]

    def _notify(self, message: str) -> None:
        if self.on_status is not None:
            try:
                self.on_status(message)
            except Exception:
                # Diagnostics must not lose a snapshot or undo a committed job.
                logger.warning("Memory status callback failed", exc_info=True)
