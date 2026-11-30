"""Non-blocking local reminder scheduler."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Callable

from .notifier import ReminderNotifier
from .storage import ReminderStore


@dataclass(frozen=True, slots=True)
class SchedulerRunResult:
    checked_count: int
    delivered_ids: tuple[int, ...]
    failed_ids: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ReminderScheduler:
    def __init__(
        self,
        store: ReminderStore,
        notifier: ReminderNotifier,
        *,
        poll_interval_seconds: float = 1.0,
        retry_interval_seconds: float = 60.0,
        max_attempts: int = 3,
        on_event: Callable[[str], None] | None = None,
    ) -> None:
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive")
        if retry_interval_seconds < 0:
            raise ValueError("retry_interval_seconds cannot be negative")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self.store = store
        self.notifier = notifier
        self.poll_interval_seconds = poll_interval_seconds
        self.retry_interval_seconds = retry_interval_seconds
        self.max_attempts = max_attempts
        self.on_event = on_event
        self._stop_event = asyncio.Event()

    async def run_once(self, *, now: datetime | None = None) -> SchedulerRunResult:
        """Drain admitted notification work before releasing the delivery lock.

        Cancelling an asyncio waiter cannot stop a notifier's worker thread.
        Keep notification + bookkeeping owned together, even during shutdown.
        """
        operation = asyncio.create_task(self._run_once_owned(now=now), name="reminder-delivery")
        cancellation = None
        while True:
            try:
                result = await asyncio.shield(operation)
                break
            except asyncio.CancelledError as exc:
                if operation.cancelled():
                    raise
                cancellation = cancellation or exc
            except Exception:
                if cancellation is not None:
                    raise cancellation
                raise
        if cancellation is not None:
            raise cancellation
        return result

    async def _run_once_owned(self, *, now: datetime | None) -> SchedulerRunResult:
        with self.store.delivery_lock() as acquired:
            if not acquired:
                return SchedulerRunResult(0, (), ())
            return await self._deliver_due(now=now)

    async def _deliver_due(self, *, now: datetime | None) -> SchedulerRunResult:
        due = await asyncio.to_thread(
            self.store.list_due,
            now=now,
            retry_after_seconds=self.retry_interval_seconds,
        )
        delivered: list[int] = []
        failed: list[int] = []
        for reminder in due:
            current = await asyncio.to_thread(
                self.store.get_active_snapshot,
                reminder.id,
                expected_remind_at=reminder.remind_at,
            )
            if current is None:
                self._emit(
                    f"Reminder #{reminder.id} delivery skipped: schedule changed"
                )
                continue
            try:
                await asyncio.to_thread(self.notifier.notify, current)
            except Exception as exc:
                updated = await asyncio.to_thread(
                    self.store.record_failure,
                    reminder.id,
                    str(exc),
                    expected_remind_at=reminder.remind_at,
                    now=now,
                    max_attempts=self.max_attempts,
                )
                if updated is None:
                    self._emit(
                        f"Reminder #{reminder.id} stale delivery failure ignored: "
                        "schedule changed"
                    )
                    continue
                failed.append(reminder.id)
                terminal = updated is not None and updated.status == "failed"
                self._emit(
                    f"Reminder #{reminder.id} failed"
                    + (" permanently" if terminal else "")
                    + f": {exc}"
                )
                continue

            updated = await asyncio.to_thread(
                self.store.mark_completed,
                reminder.id,
                expected_remind_at=reminder.remind_at,
                now=now,
            )
            if updated is not None:
                delivered.append(reminder.id)
                self._emit(f"Reminder #{reminder.id} delivered: {reminder.title}")

        return SchedulerRunResult(
            checked_count=len(due),
            delivered_ids=tuple(delivered),
            failed_ids=tuple(failed),
        )

    async def run_forever(self) -> None:
        self._stop_event.clear()
        while not self._stop_event.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._emit(f"Reminder Scheduler check failed: {exc}")
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.poll_interval_seconds,
                )
            except TimeoutError:
                pass

    def stop(self) -> None:
        self._stop_event.set()

    def _emit(self, message: str) -> None:
        if self.on_event is not None:
            try:
                self.on_event(message)
            except Exception:
                # Observational logging must not stop due delivery after a
                # reminder's success/failure has already been committed.
                pass
