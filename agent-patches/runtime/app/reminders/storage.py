"""SQLite persistence for local reminders."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from .schemas import Reminder, ReminderStatus, parse_aware_datetime
from app.paging import decode_cursor, encode_cursor


DEFAULT_REMINDER_DB = Path("data/reminders/reminders.db")
CREATE_REMINDERS_TABLE = """
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    remind_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'completed', 'cancelled', 'failed')),
    created_at TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_attempt_at TEXT,
    triggered_at TEXT,
    last_error TEXT,
    resolved_at TEXT
);
"""
CREATE_REMINDERS_INDEX = """
CREATE INDEX IF NOT EXISTS idx_reminders_status_time
ON reminders(status, remind_at, id);
"""


def _resolve_now(now: datetime | None) -> datetime:
    value = now or datetime.now().astimezone()
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value


def _utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


class ReminderConflictError(ValueError):
    """The displayed reminder changed; no user action was applied."""


class ReminderDeliveryBusyError(ValueError):
    """A notification owns delivery; do not claim it was cancelled."""


class ReminderStore:
    def __init__(self, db_path: str | Path = DEFAULT_REMINDER_DB) -> None:
        self.db_path = Path(db_path)

    @contextmanager
    def delivery_lock(self) -> Iterator[bool]:
        """Cross-process single delivery owner; no SQLite transaction is held.

        The persistent sidecar must not be unlinked while schedulers run: its
        inode is the lock identity. The OS releases flock on close or crash.
        """
        import fcntl

        path = Path(str(self.db_path.resolve()) + ".delivery.lock")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a+b") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            existing = connection.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'reminders'"
            ).fetchone()
            if existing is not None and "'failed'" not in str(existing["sql"]):
                self._migrate_legacy_schema(connection)
            connection.execute(CREATE_REMINDERS_TABLE)
            connection.execute(CREATE_REMINDERS_INDEX)
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(reminders)")}
            if "resolved_at" not in columns:
                connection.execute("ALTER TABLE reminders ADD COLUMN resolved_at TEXT")
            for name, definition in {
                "revision": "INTEGER NOT NULL DEFAULT 0", "recurrence": "TEXT NOT NULL DEFAULT 'none'",
                "series_id": "INTEGER", "occurrence_at": "TEXT", "recurrence_active": "INTEGER NOT NULL DEFAULT 0",
                "resolution": "TEXT",
            }.items():
                if name not in columns:
                    connection.execute(f"ALTER TABLE reminders ADD COLUMN {name} {definition}")
            connection.execute("""CREATE TABLE IF NOT EXISTS reminder_series (
                id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
                frequency TEXT NOT NULL, anchor_at TEXT NOT NULL,
                last_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)""")
            connection.execute("CREATE INDEX IF NOT EXISTS idx_reminder_series ON reminders(series_id)")
            connection.execute("""CREATE TABLE IF NOT EXISTS reminder_requests (
                request_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                before_json TEXT, result_json TEXT NOT NULL, created_at TEXT NOT NULL,
                memory_synced INTEGER NOT NULL DEFAULT 0)""")
            if "memory_synced" not in {row["name"] for row in connection.execute("PRAGMA table_info(reminder_requests)")}:
                connection.execute("ALTER TABLE reminder_requests ADD COLUMN memory_synced INTEGER NOT NULL DEFAULT 0")

    def pending_schedule_sync(self):
        import json
        self.initialize()
        with self._connect() as connection:
            return [(row["request_id"], json.loads(row["result_json"])["affected_ids"]) for row in connection.execute(
                "SELECT request_id,result_json FROM reminder_requests WHERE memory_synced=0")]

    def mark_schedule_synced(self, request_id):
        with self._connect() as connection:
            connection.execute("UPDATE reminder_requests SET memory_synced=1 WHERE request_id=?", (request_id,))

    def manage_schedule(self, operation: str, values: dict, *, now: datetime | None = None) -> dict:
        from .management import manage_schedule
        return manage_schedule(self, operation, values, now=_resolve_now(now))

    @staticmethod
    def _advance_series(connection, row, now):
        """Only the last generated occurrence owns the next slot. No catch-up flood."""
        if not row["series_id"] or not row["recurrence_active"]:
            return
        series = connection.execute("SELECT * FROM reminder_series WHERE id=? AND active=1", (row["series_id"],)).fetchone()
        if series is None or series["last_at"] != row["occurrence_at"]:
            return
        from zoneinfo import ZoneInfo
        anchor = datetime.fromisoformat(series["anchor_at"]).astimezone(ZoneInfo("Asia/Taipei"))
        after = max(datetime.fromisoformat(series["last_at"]), now)
        step = timedelta(days=1 if series["frequency"] == "daily" else 7)
        following = anchor + step * (int((after - anchor) // step) + 1)
        connection.execute("""INSERT INTO reminders
            (title,remind_at,status,created_at,recurrence,series_id,occurrence_at,recurrence_active)
            VALUES (?,?,'active',?,?,?,?,1)""",
            (series["title"], following.isoformat(), _utc_iso(now), series["frequency"], series["id"], following.isoformat()))
        connection.execute("UPDATE reminder_series SET last_at=? WHERE id=?", (following.isoformat(), series["id"]))

    @staticmethod
    def _migrate_legacy_schema(connection: sqlite3.Connection) -> None:
        """Upgrade the pre-scheduler table without losing existing reminders."""

        legacy_table = "reminders_legacy_scheduler"
        connection.execute(f"ALTER TABLE reminders RENAME TO {legacy_table}")
        connection.execute(CREATE_REMINDERS_TABLE)
        legacy_columns = {
            str(row["name"])
            for row in connection.execute(f"PRAGMA table_info({legacy_table})")
        }
        required = {"id", "title", "remind_at", "status", "created_at"}
        if not required.issubset(legacy_columns):
            raise sqlite3.DatabaseError("Legacy reminders table is missing required columns")

        optional = {
            "attempt_count": "0",
            "last_attempt_at": "NULL",
            "triggered_at": "NULL",
            "last_error": "NULL",
        }
        expressions = [
            name if name in legacy_columns else fallback
            for name, fallback in optional.items()
        ]
        connection.execute(
            f"""
            INSERT INTO reminders (
                id, title, remind_at, status, created_at,
                attempt_count, last_attempt_at, triggered_at, last_error
            )
            SELECT id, title, remind_at, status, created_at,
                   {', '.join(expressions)}
            FROM {legacy_table}
            """
        )
        connection.execute(f"DROP TABLE {legacy_table}")

    def create(
        self,
        title: str,
        remind_at: datetime,
        *,
        now: datetime | None = None,
    ) -> Reminder:
        clean_title = title.strip()
        if not clean_title:
            raise ValueError("title cannot be blank")
        if remind_at.tzinfo is None or remind_at.utcoffset() is None:
            raise ValueError("remind_at must be timezone-aware")
        resolved_now = _resolve_now(now)
        if remind_at <= resolved_now:
            raise ValueError("remind_at must be in the future")

        self.initialize()
        remind_at_iso = remind_at.isoformat()
        created_at_iso = _utc_iso(resolved_now)
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO reminders (title, remind_at, status, created_at)
                VALUES (?, ?, 'active', ?)
                """,
                (clean_title, remind_at_iso, created_at_iso),
            )
            row = connection.execute(
                "SELECT * FROM reminders WHERE id = ?",
                (int(cursor.lastrowid),),
            ).fetchone()
        assert row is not None
        return Reminder.from_row(row)

    def list(
        self,
        *,
        status: ReminderStatus | None = "active",
        limit: int = 50,
    ) -> list[Reminder]:
        if status not in {None, "active", "completed", "cancelled", "failed"}:
            raise ValueError(f"Invalid reminder status: {status}")
        if limit < 1:
            raise ValueError("limit must be at least 1")
        self.initialize()
        query = "SELECT * FROM reminders"
        parameters: list[object] = []
        if status is not None:
            query += " WHERE status = ?"
            parameters.append(status)
        query += " ORDER BY remind_at, id LIMIT ?"
        parameters.append(limit)
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [Reminder.from_row(row) for row in rows]

    def management_page(self, *, scope: str = "pending", offset: int = 0, limit: int = 50) -> dict:
        if scope not in {"pending", "history"}:
            raise ValueError("提醒分類不正確。")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("提醒分頁不正確。")
        self.initialize()
        predicate = (
            "status IN ('active','failed') OR (status='completed' AND resolved_at IS NULL)"
            if scope == "pending" else "status='cancelled' OR resolved_at IS NOT NULL"
        )
        order = "julianday(remind_at), id" if scope == "pending" else "julianday(resolved_at) DESC, id DESC"
        with self._connect() as connection:
            total = connection.execute(f"SELECT COUNT(*) FROM reminders WHERE {predicate}").fetchone()[0]
            rows = connection.execute(
                f"SELECT * FROM reminders WHERE {predicate} ORDER BY {order} LIMIT ? OFFSET ?", (limit, offset),
            ).fetchall()
        return {"rows": [Reminder.from_row(row) for row in rows], "total": total,
                "scope": scope, "offset": offset, "limit": limit}

    def management_cursor_page(self, *, scope: str = "pending", cursor: str = "", limit: int = 50) -> dict:
        """Keyset pages: resolutions do not shift the next page's position.

        Pin the ID watermark. Changes to sort keys invalidate a continuation
        instead of silently skipping edited reminders. No schema migration.
        The legacy offset method above remains for non-web callers.
        """
        invalid = "提醒分頁已失效或排序已變更，請重新整理提醒清單。"
        if scope not in {"pending", "history"} or not isinstance(cursor, str) or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("提醒分頁不正確。")
        page = decode_cursor(cursor, {"v", "scope", "max", "key", "id", "sort"}) if cursor else None
        if page and (type(page["v"]) is not int or page["v"] != 1 or page["scope"] != scope
                     or any(type(page[key]) is not int for key in ("max", "id"))
                     or not 1 <= page["id"] <= page["max"] < 2**63
                     or type(page["key"]) not in (int, float) or not -1e8 < page["key"] < 1e8 or not math.isfinite(page["key"])
                     or not isinstance(page["sort"], str) or len(page["sort"]) != 64):
            raise ValueError(invalid)
        self.initialize()
        with self._connect() as connection:
            connection.execute("BEGIN")
            watermark = page["max"] if page else connection.execute("SELECT COALESCE(MAX(id),0) FROM reminders").fetchone()[0]
            columns = "id,remind_at" + (",resolved_at,status" if scope == "history" else "")
            digest = hashlib.sha256()
            for row in connection.execute(f"SELECT {columns} FROM reminders WHERE id<=? ORDER BY id", (watermark,)):
                digest.update(json.dumps(tuple(row), separators=(",", ":")).encode())
                digest.update(b"\n")
            fingerprint = digest.hexdigest()
            if page and page["sort"] != fingerprint:
                raise ValueError(invalid)
            predicate = ("(status IN ('active','failed') OR (status='completed' AND resolved_at IS NULL))"
                         if scope == "pending" else "(status='cancelled' OR resolved_at IS NOT NULL)")
            key = "julianday(remind_at)" if scope == "pending" else "COALESCE(julianday(resolved_at),julianday(created_at))"
            direction, operator = ("ASC", ">") if scope == "pending" else ("DESC", "<")
            where, params = f"id<=? AND {predicate}", [watermark]
            total = connection.execute(f"SELECT COUNT(*) FROM reminders WHERE {where}", params).fetchone()[0]
            if page:
                where += f" AND ({key}{operator}? OR ({key}=? AND id{operator}?))"
                params += [page["key"], page["key"], page["id"]]
            rows = connection.execute(f"SELECT *,{key} AS page_key FROM reminders WHERE {where} "
                                      f"ORDER BY {key} {direction},id {direction} LIMIT ?", [*params,limit+1]).fetchall()
            next_cursor = None
            if len(rows) > limit:
                last = rows[limit-1]
                next_cursor = encode_cursor({"v":1,"scope":scope,"max":watermark,
                                             "key":last["page_key"],"id":last["id"],"sort":fingerprint})
        return {"rows":[Reminder.from_row(row) for row in rows[:limit]], "scope":scope,
                "total":total,"limit":limit,"next_cursor":next_cursor}

    def list_window(self, start: datetime, end: datetime) -> list[Reminder]:
        start, end = _resolve_now(start), _resolve_now(end)
        if end <= start:
            raise ValueError("Reminder window must have a positive duration")
        self.initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM reminders WHERE julianday(remind_at)>=julianday(?) "
                "AND julianday(remind_at)<julianday(?) ORDER BY julianday(remind_at),id",
                (_utc_iso(start), _utc_iso(end)),
            ).fetchall()
        return [Reminder.from_row(row) for row in rows]

    def resolved_reminders(self) -> list[Reminder]:
        """Recover manual resolutions committed before a previous process exit."""
        self.initialize()
        with self._connect() as connection:
            rows = connection.execute("SELECT * FROM reminders WHERE resolved_at IS NOT NULL").fetchall()
        return [Reminder.from_row(row) for row in rows]

    def resolve(self, reminder_id: int, operation: str, *, expected_remind_at: str,
                expected_status: str, expected_title: str, expected_revision: int | None = None, now: datetime | None = None) -> Reminder:
        """Explicit user action, serialized against live notification delivery.

        Never use scheduler mark_completed: that records a delivery attempt.
        Repeating an already successful action is idempotent, but a stale
        schedule or a different terminal state must not be overwritten.
        """
        if type(reminder_id) is not int or reminder_id < 1 or not isinstance(operation, str) or operation not in {"complete", "cancel", "retry"}:
            raise ValueError("提醒操作不正確。")
        parse_aware_datetime(expected_remind_at, field_name="expected_remind_at")
        if not isinstance(expected_status, str) or expected_status not in {"active", "failed", "completed", "cancelled"} or not isinstance(expected_title, str):
            raise ValueError("請先重新讀取提醒。")
        at = _utc_iso(_resolve_now(now))
        self.initialize()
        with self.delivery_lock() as acquired:
            if not acquired:
                raise ReminderDeliveryBusyError("通知正在處理中，請稍後重新整理再操作。")
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT * FROM reminders WHERE id=?", (reminder_id,)).fetchone()
                if row is None or row["remind_at"] != expected_remind_at or row["title"] != expected_title:
                    raise ReminderConflictError("提醒已變更或不存在，請重新整理後再確認。")
                done = row["resolved_at"] is not None
                if ((operation == "complete" and row["status"] == "completed" and done and row["resolution"] in (None, "complete"))
                        or (operation == "cancel" and row["status"] == "cancelled" and row["resolution"] in (None, "cancel"))):
                    return Reminder.from_row(row)
                if expected_revision is not None and (type(expected_revision) is not int or row["revision"] != expected_revision):
                    raise ReminderConflictError("提醒已變更，請重新整理後再確認。")
                if row["status"] != expected_status:
                    raise ReminderConflictError("提醒狀態已變更，請重新整理後再確認。")
                allowed = {"complete": {"active", "failed", "completed"},
                           "cancel": {"active", "failed"}, "retry": {"failed"}}[operation]
                if row["status"] not in allowed or done:
                    raise ReminderConflictError("這個提醒目前不能執行此操作，請重新整理。")
                if operation == "retry":
                    connection.execute("UPDATE reminders SET status='active',attempt_count=0,last_attempt_at=NULL,last_error=NULL,revision=revision+1 WHERE id=?", (reminder_id,))
                else:
                    status = "completed" if operation == "complete" else "cancelled"
                    connection.execute("UPDATE reminders SET status=?,resolved_at=?,resolution=?,revision=revision+1 WHERE id=?", (status, at, operation, reminder_id))
                    self._advance_series(connection, row, _resolve_now(now))
                updated = connection.execute("SELECT * FROM reminders WHERE id=?", (reminder_id,)).fetchone()
        return Reminder.from_row(updated)

    def list_due(
        self,
        *,
        now: datetime | None = None,
        retry_after_seconds: float = 60.0,
        limit: int = 50,
    ) -> list[Reminder]:
        """Return active reminders due now and outside the retry cooldown."""

        if retry_after_seconds < 0:
            raise ValueError("retry_after_seconds cannot be negative")
        if limit < 1:
            raise ValueError("limit must be at least 1")
        resolved_now = _resolve_now(now)
        retry_before = resolved_now - timedelta(seconds=retry_after_seconds)
        self.initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM reminders WHERE status = 'active'"
            ).fetchall()
        candidates = [Reminder.from_row(row) for row in rows]
        due = []
        for reminder in candidates:
            remind_at = parse_aware_datetime(reminder.remind_at, field_name="remind_at")
            if remind_at > resolved_now:
                continue
            if reminder.last_attempt_at is not None:
                last_attempt = parse_aware_datetime(
                    reminder.last_attempt_at,
                    field_name="last_attempt_at",
                )
                if last_attempt > retry_before:
                    continue
            due.append(reminder)
        due.sort(
            key=lambda reminder: (
                parse_aware_datetime(reminder.remind_at, field_name="remind_at"),
                reminder.id,
            )
        )
        return due[:limit]

    def mark_completed(
        self,
        reminder_id: int,
        *,
        expected_remind_at: str | None = None,
        now: datetime | None = None,
    ) -> Reminder | None:
        """Complete only the active schedule version observed by the caller."""

        if reminder_id < 1:
            raise ValueError("reminder_id must be positive")
        if expected_remind_at is None:
            snapshot = self.get(reminder_id)
            if snapshot is None:
                return None
            expected_remind_at = snapshot.remind_at
        parse_aware_datetime(expected_remind_at, field_name="expected_remind_at")
        attempted_at = _utc_iso(_resolve_now(now))
        self.initialize()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE reminders
                SET status = 'completed',
                    attempt_count = attempt_count + 1,
                    last_attempt_at = ?,
                    triggered_at = ?,
                    last_error = NULL, revision = revision + 1
                WHERE id = ? AND status = 'active' AND remind_at = ?
                """,
                (attempted_at, attempted_at, reminder_id, expected_remind_at),
            )
            if cursor.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT * FROM reminders WHERE id = ?",
                (reminder_id,),
            ).fetchone()
            self._advance_series(connection, row, _resolve_now(now))
        assert row is not None
        return Reminder.from_row(row)

    def record_failure(
        self,
        reminder_id: int,
        error: str,
        *,
        expected_remind_at: str | None = None,
        now: datetime | None = None,
        max_attempts: int = 3,
    ) -> Reminder | None:
        """Record a failed delivery and stop retrying after max_attempts."""

        if reminder_id < 1:
            raise ValueError("reminder_id must be positive")
        clean_error = error.strip()
        if not clean_error:
            raise ValueError("error cannot be blank")
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if expected_remind_at is None:
            snapshot = self.get(reminder_id)
            if snapshot is None:
                return None
            expected_remind_at = snapshot.remind_at
        parse_aware_datetime(expected_remind_at, field_name="expected_remind_at")
        attempted_at = _utc_iso(_resolve_now(now))
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                """SELECT * FROM reminders
                   WHERE id = ? AND status = 'active' AND remind_at = ?""",
                (reminder_id, expected_remind_at),
            ).fetchone()
            if row is None:
                return None
            next_attempt = int(row["attempt_count"]) + 1
            next_status = "failed" if next_attempt >= max_attempts else "active"
            cursor = connection.execute(
                """
                UPDATE reminders
                SET status = ?, attempt_count = ?, last_attempt_at = ?, last_error = ?, revision = revision + 1
                WHERE id = ? AND status = 'active' AND remind_at = ?
                """,
                (
                    next_status,
                    next_attempt,
                    attempted_at,
                    clean_error[:1000],
                    reminder_id,
                    expected_remind_at,
                ),
            )
            if cursor.rowcount != 1:
                return None
            updated = connection.execute(
                "SELECT * FROM reminders WHERE id = ?",
                (reminder_id,),
            ).fetchone()
            if next_status == "failed":
                self._advance_series(connection, updated, _resolve_now(now))
        assert updated is not None
        return Reminder.from_row(updated)

    def reschedule(
        self,
        reminder_id: int,
        remind_at: datetime,
        *,
        expected_remind_at: str,
        title: str | None = None,
        now: datetime | None = None,
    ) -> Reminder | None:
        """Move one active reminder in place, keeping its id.

        The row changes only if it is still active and still at
        ``expected_remind_at``: a reminder that fired, was cancelled, or was
        moved by someone else in the meantime returns None instead of being
        overwritten. Delivery bookkeeping is reset because the new time has
        not been attempted yet.
        """

        if reminder_id < 1:
            raise ValueError("reminder_id must be positive")
        if remind_at.tzinfo is None or remind_at.utcoffset() is None:
            raise ValueError("remind_at must be timezone-aware")
        if remind_at <= _resolve_now(now):
            raise ValueError("remind_at must be in the future")
        clean_title = None if title is None else title.strip()
        if clean_title == "":
            raise ValueError("title cannot be blank")

        self.initialize()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE reminders
                SET remind_at = ?,
                    title = COALESCE(?, title),
                    attempt_count = 0,
                    last_attempt_at = NULL,
                    triggered_at = NULL,
                    last_error = NULL, revision = revision + 1
                WHERE id = ? AND status = 'active' AND remind_at = ?
                """,
                (remind_at.isoformat(), clean_title, reminder_id, expected_remind_at),
            )
            if cursor.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT * FROM reminders WHERE id = ?",
                (reminder_id,),
            ).fetchone()
        assert row is not None
        return Reminder.from_row(row)

    def get_active_snapshot(
        self,
        reminder_id: int,
        *,
        expected_remind_at: str,
    ) -> Reminder | None:
        """Re-read one scheduler snapshot before an external notification."""
        if reminder_id < 1:
            raise ValueError("reminder_id must be positive")
        parse_aware_datetime(expected_remind_at, field_name="expected_remind_at")
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                """SELECT * FROM reminders
                   WHERE id = ? AND status = 'active' AND remind_at = ?""",
                (reminder_id, expected_remind_at),
            ).fetchone()
        return Reminder.from_row(row) if row is not None else None

    def get(self, reminder_id: int) -> Reminder | None:
        if reminder_id < 1:
            raise ValueError("reminder_id must be positive")
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM reminders WHERE id = ?",
                (reminder_id,),
            ).fetchone()
        return Reminder.from_row(row) if row is not None else None

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()
