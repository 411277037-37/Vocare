"""Tests for reminder due delivery without showing real OS notifications."""

from __future__ import annotations

import asyncio
import sqlite3
import subprocess
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.reminders.notifier import MacOSNotificationNotifier
from app.reminders.scheduler import ReminderScheduler
from app.reminders.storage import ReminderStore


TAIPEI = ZoneInfo("Asia/Taipei")
NOW = datetime(2026, 9, 9, 10, 0, tzinfo=TAIPEI)


class RecordingNotifier:
    def __init__(self, error: Exception | None = None) -> None:
        self.ids: list[int] = []
        self.error = error

    def notify(self, reminder) -> None:
        self.ids.append(reminder.id)
        if self.error is not None:
            raise self.error


def _due_reminder(store: ReminderStore, title: str = "吃藥"):
    return store.create(
        title,
        NOW + timedelta(minutes=1),
        now=NOW,
    )


def test_legacy_schema_migrates_without_losing_reminders(tmp_path) -> None:
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                remind_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'completed', 'cancelled')),
                created_at TEXT NOT NULL
            );
            INSERT INTO reminders (title, remind_at, status, created_at)
            VALUES ('吃藥', '2026-09-09T10:01:00+08:00', 'active',
                    '2026-09-09T02:00:00+00:00');
            """
        )

    store = ReminderStore(db_path)
    rows = store.list()

    assert len(rows) == 1
    assert rows[0].title == "吃藥"
    assert rows[0].attempt_count == 0
    assert rows[0].last_attempt_at is None


def test_due_query_respects_time_status_and_retry_cooldown(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    due = _due_reminder(store)
    store.create("未來提醒", NOW + timedelta(hours=1), now=NOW)

    assert [item.id for item in store.list_due(now=NOW + timedelta(minutes=2))] == [
        due.id
    ]

    store.record_failure(due.id, "temporary", now=NOW + timedelta(minutes=2))
    assert store.list_due(now=NOW + timedelta(minutes=2, seconds=30)) == []
    assert [
        item.id
        for item in store.list_due(now=NOW + timedelta(minutes=3, seconds=1))
    ] == [due.id]


def test_scheduler_delivers_and_marks_reminder_completed(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    reminder = _due_reminder(store)
    notifier = RecordingNotifier()
    scheduler = ReminderScheduler(store, notifier)

    result = asyncio.run(scheduler.run_once(now=NOW + timedelta(minutes=2)))
    saved = store.get(reminder.id)

    assert result.checked_count == 1
    assert result.delivered_ids == (reminder.id,)
    assert result.failed_ids == ()
    assert notifier.ids == [reminder.id]
    assert saved is not None
    assert saved.status == "completed"
    assert saved.attempt_count == 1
    assert saved.triggered_at == "2026-09-09T02:02:00+00:00"
    assert store.list_due(now=NOW + timedelta(hours=1)) == []


def test_scheduler_records_failure_and_stops_after_max_attempts(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    reminder = _due_reminder(store)
    notifier = RecordingNotifier(RuntimeError("notification unavailable"))
    scheduler = ReminderScheduler(
        store,
        notifier,
        retry_interval_seconds=0,
        max_attempts=2,
    )

    first = asyncio.run(scheduler.run_once(now=NOW + timedelta(minutes=2)))
    after_first = store.get(reminder.id)
    second = asyncio.run(scheduler.run_once(now=NOW + timedelta(minutes=3)))
    after_second = store.get(reminder.id)

    assert first.failed_ids == (reminder.id,)
    assert after_first is not None and after_first.status == "active"
    assert after_first.attempt_count == 1
    assert second.failed_ids == (reminder.id,)
    assert after_second is not None and after_second.status == "failed"
    assert after_second.attempt_count == 2
    assert after_second.last_error == "notification unavailable"
    assert store.list_due(now=NOW + timedelta(hours=1)) == []


def test_scheduler_with_no_due_reminders_does_not_call_notifier(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    store.create("未來提醒", NOW + timedelta(hours=1), now=NOW)
    notifier = RecordingNotifier()

    result = asyncio.run(ReminderScheduler(store, notifier).run_once(now=NOW))

    assert result.checked_count == 0
    assert notifier.ids == []


def test_macos_notifier_passes_content_as_arguments_not_script(monkeypatch, tmp_path) -> None:
    osascript = tmp_path / "osascript"
    osascript.write_text("", encoding="utf-8")
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("app.reminders.notifier.platform.system", lambda: "Darwin")
    monkeypatch.setattr("app.reminders.notifier.subprocess.run", fake_run)
    store = ReminderStore(tmp_path / "reminders.db")
    reminder = _due_reminder(store, '吃藥" & do shell script "bad"')

    MacOSNotificationNotifier(osascript_path=osascript).notify(reminder)

    command = captured["command"]
    assert reminder.title not in command[2]
    assert command[3] == f"提醒：{reminder.title}\n原定時間：2026/09/09 10:01 +0800"
    assert captured["kwargs"]["check"] is False


class PausingDueStore(ReminderStore):
    """Capture a due snapshot, then let the test mutate DB before delivery."""

    def __init__(self, db_path) -> None:
        super().__init__(db_path)
        self.snapshot_ready = threading.Event()
        self.resume = threading.Event()

    def list_due(self, **kwargs):
        due = super().list_due(**kwargs)
        self.snapshot_ready.set()
        if not self.resume.wait(timeout=2):
            raise TimeoutError("test did not resume scheduler")
        return due


def _set_status(store: ReminderStore, reminder_id: int, status: str) -> None:
    with sqlite3.connect(store.db_path) as connection:
        connection.execute(
            "UPDATE reminders SET status = ? WHERE id = ?",
            (status, reminder_id),
        )


def test_scheduler_skips_stale_snapshot_after_concurrent_reschedule(tmp_path) -> None:
    start = datetime(2026, 9, 9, 7, 0, tzinfo=TAIPEI)
    eight = datetime(2026, 9, 9, 8, 0, tzinfo=TAIPEI)
    nine = datetime(2026, 9, 9, 9, 0, tzinfo=TAIPEI)
    store = PausingDueStore(tmp_path / "race.db")
    reminder = store.create("吃藥", eight, now=start)
    notifier = RecordingNotifier()

    async def scenario():
        task = asyncio.create_task(
            ReminderScheduler(store, notifier).run_once(
                now=datetime(2026, 9, 9, 8, 1, tzinfo=TAIPEI)
            )
        )
        assert await asyncio.to_thread(store.snapshot_ready.wait, 1)
        moved = await asyncio.to_thread(
            store.reschedule,
            reminder.id,
            nine,
            expected_remind_at=reminder.remind_at,
            now=start,
        )
        store.resume.set()
        return moved, await task

    moved, result = asyncio.run(scenario())
    saved = store.get(reminder.id)

    assert moved is not None and moved.id == reminder.id
    assert result.delivered_ids == ()
    assert notifier.ids == []
    assert saved is not None and saved.status == "active"
    assert saved.remind_at == nine.isoformat()


def test_scheduler_stale_snapshot_does_not_overwrite_cancelled_status(tmp_path) -> None:
    start = datetime(2026, 9, 9, 7, 0, tzinfo=TAIPEI)
    eight = datetime(2026, 9, 9, 8, 0, tzinfo=TAIPEI)
    store = PausingDueStore(tmp_path / "cancel-race.db")
    reminder = store.create("吃藥", eight, now=start)
    notifier = RecordingNotifier()

    async def scenario():
        task = asyncio.create_task(
            ReminderScheduler(store, notifier).run_once(
                now=datetime(2026, 9, 9, 8, 1, tzinfo=TAIPEI)
            )
        )
        assert await asyncio.to_thread(store.snapshot_ready.wait, 1)
        await asyncio.to_thread(_set_status, store, reminder.id, "cancelled")
        store.resume.set()
        return await task

    result = asyncio.run(scenario())
    saved = store.get(reminder.id)

    assert result.delivered_ids == ()
    assert notifier.ids == []
    assert saved is not None and saved.status == "cancelled"


def test_rescheduled_reminder_triggers_once_at_new_time(tmp_path) -> None:
    start = datetime(2026, 9, 9, 7, 0, tzinfo=TAIPEI)
    eight = datetime(2026, 9, 9, 8, 0, tzinfo=TAIPEI)
    nine = datetime(2026, 9, 9, 9, 0, tzinfo=TAIPEI)
    store = PausingDueStore(tmp_path / "later.db")
    reminder = store.create("吃藥", eight, now=start)
    notifier = RecordingNotifier()

    async def stale_poll():
        task = asyncio.create_task(
            ReminderScheduler(store, notifier).run_once(
                now=datetime(2026, 9, 9, 8, 1, tzinfo=TAIPEI)
            )
        )
        assert await asyncio.to_thread(store.snapshot_ready.wait, 1)
        await asyncio.to_thread(
            store.reschedule,
            reminder.id,
            nine,
            expected_remind_at=reminder.remind_at,
            now=start,
        )
        store.resume.set()
        await task

    asyncio.run(stale_poll())
    # Use a normal store/scheduler for the later poll; the old 08:00 snapshot
    # must not suppress or duplicate the 09:00 delivery.
    later = asyncio.run(
        ReminderScheduler(ReminderStore(store.db_path), notifier).run_once(
            now=datetime(2026, 9, 9, 9, 1, tzinfo=TAIPEI)
        )
    )
    saved = store.get(reminder.id)

    assert later.delivered_ids == (reminder.id,)
    assert notifier.ids == [reminder.id]
    assert saved is not None and saved.status == "completed"
    assert saved.remind_at == nine.isoformat()
    assert saved.attempt_count == 1


def test_post_preflight_reschedule_prevents_old_completion_and_failure_metadata(
    tmp_path,
) -> None:
    start = datetime(2026, 9, 9, 7, 0, tzinfo=TAIPEI)
    eight = datetime(2026, 9, 9, 8, 0, tzinfo=TAIPEI)
    nine = datetime(2026, 9, 9, 9, 0, tzinfo=TAIPEI)
    store = ReminderStore(tmp_path / "post-preflight.db")
    reminder = store.create("吃藥", eight, now=start)

    class ReschedulingFailingNotifier:
        def __init__(self) -> None:
            self.ids: list[int] = []

        def notify(self, stale) -> None:
            self.ids.append(stale.id)
            moved = store.reschedule(
                stale.id,
                nine,
                expected_remind_at=stale.remind_at,
                now=start,
            )
            assert moved is not None
            raise RuntimeError("stale notification failed")

    notifier = ReschedulingFailingNotifier()
    result = asyncio.run(
        ReminderScheduler(store, notifier).run_once(
            now=datetime(2026, 9, 9, 8, 1, tzinfo=TAIPEI)
        )
    )
    saved = store.get(reminder.id)

    assert result.failed_ids == ()
    assert saved is not None and saved.status == "active"
    assert saved.remind_at == nine.isoformat()
    assert saved.attempt_count == 0
    assert saved.last_attempt_at is None
    assert saved.last_error is None


def test_post_preflight_reschedule_prevents_old_success_from_completing_new_time(
    tmp_path,
) -> None:
    start = datetime(2026, 9, 9, 7, 0, tzinfo=TAIPEI)
    eight = datetime(2026, 9, 9, 8, 0, tzinfo=TAIPEI)
    nine = datetime(2026, 9, 9, 9, 0, tzinfo=TAIPEI)
    store = ReminderStore(tmp_path / "post-preflight-success.db")
    reminder = store.create("吃藥", eight, now=start)

    class ReschedulingNotifier:
        def __init__(self) -> None:
            self.ids: list[int] = []

        def notify(self, stale) -> None:
            # This is the narrow window after scheduler revalidation but before
            # completion. An OS notification may already be handed off here;
            # the compare-and-set must still protect the new 09:00 schedule.
            self.ids.append(stale.id)
            moved = store.reschedule(
                stale.id,
                nine,
                expected_remind_at=stale.remind_at,
                now=start,
            )
            assert moved is not None

    notifier = ReschedulingNotifier()
    result = asyncio.run(
        ReminderScheduler(store, notifier).run_once(
            now=datetime(2026, 9, 9, 8, 1, tzinfo=TAIPEI)
        )
    )
    saved = store.get(reminder.id)

    assert notifier.ids == [reminder.id]
    assert result.delivered_ids == ()
    assert saved is not None and saved.status == "active"
    assert saved.remind_at == nine.isoformat()
    assert saved.attempt_count == 0
    assert saved.triggered_at is None
