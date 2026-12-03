"""Small SQLite store for accepted Memory v1 candidates."""

from __future__ import annotations

import sqlite3
import uuid
import hashlib
import hmac
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Iterable, Mapping

from .save_blocks import PREFERENCE_BLOCK_PREFIX, preference_key


DEFAULT_MEMORY_DB = Path("data/memory/memories.db")
DEFAULT_RETRIEVAL_LIMIT = 10
DEFAULT_MATCHING_LIMIT = 50
CONFIDENCE_RANK = {"low": 0, "medium": 1, "high": 2}

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    content TEXT NOT NULL,
    source_text TEXT NOT NULL,
    first_source_text TEXT NOT NULL,
    personalization INTEGER NOT NULL CHECK (personalization BETWEEN 0 AND 2),
    future_relevance INTEGER NOT NULL CHECK (future_relevance BETWEEN 0 AND 2),
    persistence INTEGER NOT NULL CHECK (persistence BETWEEN 0 AND 2),
    total_score INTEGER NOT NULL CHECK (total_score BETWEEN 0 AND 6),
    confidence TEXT NOT NULL CHECK (confidence IN ('high', 'medium', 'low')),
    content_confidence TEXT CHECK (content_confidence IN ('high', 'medium', 'low')),
    sensitive TEXT NOT NULL CHECK (sensitive IN ('none', 'health', 'family', 'financial')),
    frequency INTEGER NOT NULL DEFAULT 1 CHECK (frequency >= 1),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded', 'expired')),
    relation TEXT NOT NULL DEFAULT 'new' CHECK (relation IN ('new', 'update', 'conflict')),
    supersedes INTEGER,
    expires_at TEXT,
    event_time TEXT,
    observed_at TEXT,
    source_kind TEXT NOT NULL DEFAULT 'user_statement',
    confirmation_status TEXT NOT NULL DEFAULT 'reported',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (supersedes) REFERENCES memories(id)
);
"""

MEMORY_EMBEDDINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_embeddings (
    memory_id INTEGER PRIMARY KEY,
    content TEXT NOT NULL,
    embedding BLOB NOT NULL,
    embedding_dim INTEGER NOT NULL CHECK (embedding_dim > 0),
    embedding_model TEXT NOT NULL,
    embedding_kind TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
);
"""


def ensure_embedding_schema(connection: sqlite3.Connection) -> None:
    """Create the vector side-table; kept here so `app.memory` needs no numpy."""
    connection.execute(MEMORY_EMBEDDINGS_SCHEMA)


# Reminder IDs live in the separate reminder database, so they carry no FK.
REMINDER_LINKS_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_reminder_links (
    memory_id INTEGER NOT NULL,
    reminder_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (memory_id, reminder_id),
    FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
);
"""
RETIRED_REMINDERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_retired_reminders (
    reminder_id INTEGER PRIMARY KEY, retired_at TEXT NOT NULL
)
"""

# Photos are managed by the local album in this same database. Do not require
# its table in ordinary voice/text runtimes, which never create an album.
PHOTO_LINKS_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_photo_links (
    memory_id INTEGER NOT NULL,
    photo_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (memory_id, photo_id),
    FOREIGN KEY (memory_id) REFERENCES memories(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_memory_photo ON memory_photo_links(photo_id);
"""

OUTBOX_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_outbox (
    turn_id TEXT PRIMARY KEY, user_text TEXT NOT NULL, assistant_text TEXT NOT NULL,
    observed_at TEXT NOT NULL, reminder_id INTEGER, reminder_operation TEXT,
    photo_id TEXT
)
"""
SETTINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_settings (
    id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
    revision INTEGER NOT NULL DEFAULT 0, suppression_key TEXT NOT NULL DEFAULT ''
)
"""
PROCESSED_TURNS_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_processed_turns (
    turn_id TEXT PRIMARY KEY, processed_at TEXT NOT NULL
)
"""
SUPPRESSIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_suppressions (
    fingerprint TEXT PRIMARY KEY, created_at TEXT NOT NULL
)
"""


COLUMN_MIGRATIONS = {
    "event_time": "ALTER TABLE memories ADD COLUMN event_time TEXT",
    "observed_at": "ALTER TABLE memories ADD COLUMN observed_at TEXT",
    "source_kind": "ALTER TABLE memories ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'legacy'",
    "confirmation_status": "ALTER TABLE memories ADD COLUMN confirmation_status TEXT NOT NULL DEFAULT 'unconfirmed'",
    "status": "ALTER TABLE memories ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
    "relation": "ALTER TABLE memories ADD COLUMN relation TEXT NOT NULL DEFAULT 'new'",
    "supersedes": "ALTER TABLE memories ADD COLUMN supersedes INTEGER",
    "first_source_text": "ALTER TABLE memories ADD COLUMN first_source_text TEXT",
    "expires_at": "ALTER TABLE memories ADD COLUMN expires_at TEXT",
    "content_confidence": (
        "ALTER TABLE memories ADD COLUMN content_confidence TEXT "
        "CHECK (content_confidence IN ('high', 'medium', 'low'))"
    ),
}


def content_confidence(memory: Mapping[str, Any]) -> str:
    """Certainty of the current text, not the historical strongest mention.

    Legacy rows/fixtures have only `confidence`; leave their meaning unchanged.
    New writes always record the current version's certainty explicitly.
    """
    return str(memory.get("content_confidence") or memory["confidence"])


def updated_content_confidence(
    previous: Mapping[str, Any], candidate: Mapping[str, Any],
) -> str:
    if previous["content"].strip() != candidate["content"].strip():
        # An update can introduce an uncertain date/person/detail. The old
        # claim's confidence cannot certify a different piece of text.
        return str(candidate["confidence"])
    return max(
        (content_confidence(previous), str(candidate["confidence"])),
        key=CONFIDENCE_RANK.__getitem__,
    )


@dataclass(frozen=True, slots=True)
class MemoryApplyResult:
    row_id: int
    relation: str
    target_memory_id: int | None


def _resolved_now(now: datetime | None) -> datetime:
    value = now or datetime.now().astimezone()
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value


def _utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _parse_event_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise ValueError("event_time must be a valid ISO 8601 datetime") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("event_time must include a timezone")
    return parsed


def _calculate_expires_at(
    candidate: dict[str, Any],
    *,
    persistence: int,
    now: datetime,
    named_day_until: datetime | None = None,
) -> str | None:
    """Lifetime by memory layer (app/memory/temporal.py), from when it was said.

    2026-11-30: a persistence-0 memory used to expire the moment it was saved, and an event the day after its
    time as if it had happened; see temporal.py for the per-layer rules.
    """
    from .temporal import expires_at_for

    if candidate.get("observed_at"):
        now = _parse_event_time(candidate["observed_at"])
    if candidate.get("type") == "event" and candidate.get("event_time") is not None:
        _parse_event_time(candidate["event_time"])  # same validation as before
    expires = expires_at_for(candidate, persistence=persistence, said_at=now, named_day_until=named_day_until)
    return None if expires is None else _utc_iso(expires)


def _rebuild_for_expired_status(connection: sqlite3.Connection) -> None:
    """Replace the old two-state CHECK while preserving every row and ID."""
    table_sql_row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'memories'"
    ).fetchone()
    table_sql = table_sql_row[0] if table_sql_row else ""
    old_check = "CHECK (status IN ('active', 'superseded'))"
    if old_check not in table_sql:
        return

    legacy_table = "memories_before_expiration"
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (legacy_table,),
    ).fetchone():
        raise RuntimeError(f"Cannot migrate while {legacy_table} already exists")

    old_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(memories)").fetchall()
    }
    connection.execute(f"ALTER TABLE memories RENAME TO {legacy_table}")
    connection.execute(SCHEMA)

    columns = [
        "id",
        "type",
        "content",
        "source_text",
        "first_source_text",
        "personalization",
        "future_relevance",
        "persistence",
        "total_score",
        "confidence",
        "content_confidence",
        "sensitive",
        "frequency",
        "status",
        "relation",
        "supersedes",
        "expires_at",
        "created_at",
        "updated_at",
        "event_time",
        "observed_at",
        "source_kind",
        "confirmation_status",
    ]
    defaults = {
        "first_source_text": "source_text",
        "frequency": "1",
        "status": "'active'",
        "relation": "'new'",
        "supersedes": "NULL",
        "expires_at": "NULL",
        "content_confidence": "confidence",
        "event_time": "NULL",
        "observed_at": "NULL",
        "source_kind": "'legacy'",
        "confirmation_status": "'unconfirmed'",
    }
    selections = [name if name in old_columns else defaults[name] for name in columns]
    connection.execute(
        f"INSERT INTO memories ({', '.join(columns)}) "
        f"SELECT {', '.join(selections)} FROM {legacy_table}"
    )
    connection.execute(f"DROP TABLE {legacy_table}")


class MemoryStore:
    def __init__(self, db_path: str | Path = DEFAULT_MEMORY_DB) -> None:
        self.db_path = Path(db_path)

    def initialize(self, *, now: datetime | None = None) -> int:
        """Create/migrate the store and expire stale active rows."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as connection:
            connection.execute(SCHEMA)
            _rebuild_for_expired_status(connection)
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(memories)").fetchall()
            }
            for name, migration in COLUMN_MIGRATIONS.items():
                if name not in columns:
                    connection.execute(migration)
            connection.execute(
                "UPDATE memories SET first_source_text = source_text "
                "WHERE first_source_text IS NULL OR TRIM(first_source_text) = ''"
            )
            if "content_confidence" not in columns:
                # Backfill only at migration, not on every per-turn load.
                connection.execute(
                    "UPDATE memories SET content_confidence = confidence "
                    "WHERE content_confidence IS NULL"
                )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_active_type "
                "ON memories(status, type, updated_at DESC)"
            )
            ensure_embedding_schema(connection)
            connection.execute(OUTBOX_SCHEMA)
            connection.execute(SETTINGS_SCHEMA)
            setting_columns = {row["name"] for row in connection.execute("PRAGMA table_info(memory_settings)")}
            if "revision" not in setting_columns:
                connection.execute("ALTER TABLE memory_settings ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
            if "suppression_key" not in setting_columns:
                connection.execute("ALTER TABLE memory_settings ADD COLUMN suppression_key TEXT NOT NULL DEFAULT ''")
            connection.execute("INSERT OR IGNORE INTO memory_settings (id,enabled) VALUES (1,1)")
            self.ensure_suppression_key(connection)
            from app.care.storage import ensure_sqlite_schema
            ensure_sqlite_schema(connection)  # follow-up state and care preferences (2026-11-30)
            connection.execute(PROCESSED_TURNS_SCHEMA)
            connection.execute(SUPPRESSIONS_SCHEMA)
            connection.execute(REMINDER_LINKS_SCHEMA)
            connection.execute(RETIRED_REMINDERS_SCHEMA)
            for statement in PHOTO_LINKS_SCHEMA.split(";"):
                if statement.strip():
                    connection.execute(statement)
            return self.expire_active(now=now, connection=connection)

    def save_memory(
        self,
        candidate: dict[str, Any],
        total_score: int,
        source_text: str,
        *,
        now: datetime | None = None,
    ) -> int:
        """Save one accepted candidate and return its new row id."""
        with self.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return self.apply_candidate(
                candidate,
                total_score,
                source_text,
                connection=connection,
                now=now,
            ).row_id

    def memory_enabled(self, *, connection: sqlite3.Connection | None = None) -> bool:
        if connection is None:
            with self.transaction() as managed:
                return self.memory_enabled(connection=managed)
        row = connection.execute("SELECT enabled FROM memory_settings WHERE id=1").fetchone()
        return bool(row[0])

    def memory_revision(self, connection: sqlite3.Connection) -> int:
        return int(connection.execute("SELECT revision FROM memory_settings WHERE id=1").fetchone()[0])

    def ensure_suppression_key(self, connection: sqlite3.Connection) -> None:
        connection.execute("UPDATE memory_settings SET suppression_key=? WHERE id=1 AND suppression_key=''", (uuid.uuid4().hex,))

    def _fingerprint(self, content: str, connection: sqlite3.Connection) -> str:
        key = connection.execute("SELECT suppression_key FROM memory_settings WHERE id=1").fetchone()[0]
        if not key:
            raise ValueError("Memory suppression key is not initialized")
        normalized = "".join(char for char in unicodedata.normalize("NFKC", content).casefold()
            if not char.isspace() and not unicodedata.category(char).startswith("P"))
        return hmac.new(key.encode(), normalized.encode(), hashlib.sha256).hexdigest()

    def is_suppressed(self, content: str, source: str, connection: sqlite3.Connection) -> bool:
        from .scorer import requests_memory
        key = self._preference_block(content, connection)
        if key and connection.execute("SELECT 1 FROM memory_suppressions WHERE fingerprint=?", (key,)).fetchone():
            return True  # The separate per-item rule requires a management action to release it.
        if requests_memory(source):
            return False  # Existing exact-text deletion rule retains its opt-in behavior.
        return connection.execute("SELECT 1 FROM memory_suppressions WHERE fingerprint=?",
            (self._fingerprint(content, connection),)).fetchone() is not None

    def _preference_block(self, content: str, connection: sqlite3.Connection) -> str | None:
        key = preference_key(content)
        if key is None:
            return None
        return PREFERENCE_BLOCK_PREFIX + self._fingerprint(PREFERENCE_BLOCK_PREFIX + key, connection)

    def release_save_block(self, rule_id: str) -> None:
        if not isinstance(rule_id, str) or len(rule_id) != 64 or any(ch not in "0123456789abcdef" for ch in rule_id):
            raise ValueError("禁止保存規則識別不正確。")
        with self.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            deleted = connection.execute("DELETE FROM memory_suppressions WHERE fingerprint=?",
                                         (PREFERENCE_BLOCK_PREFIX + rule_id,))
            if not deleted.rowcount:
                raise KeyError("找不到這筆禁止保存規則。")
            self._invalidate_pending(connection)

    def _invalidate_pending(self, connection: sqlite3.Connection) -> None:
        # Keep identifiers, never the removed evidence. Replaying a delivered
        # request ID cannot recreate an edited/deleted memory after recovery.
        connection.execute(
            "INSERT INTO memory_processed_turns (turn_id,processed_at) "
            "SELECT turn_id,? FROM memory_outbox WHERE 1=1 ON CONFLICT DO NOTHING",
            (_utc_iso(_resolved_now(None)),),
        )
        connection.execute("DELETE FROM memory_outbox")
        connection.execute("UPDATE memory_settings SET revision=revision+1 WHERE id=1")

    def enqueue_turn(self, user_text: str, assistant_text: str, *, turn_id: str | None = None,
                     observed_at: datetime | None = None, reminder_id: int | None = None,
                     reminder_operation: str | None = None, photo_id: str | None = None,
                     connection: sqlite3.Connection | None = None) -> dict | None:
        if connection is None:
            with self.transaction() as managed:
                managed.execute("BEGIN IMMEDIATE")
                return self.enqueue_turn(user_text, assistant_text, turn_id=turn_id, observed_at=observed_at,
                    reminder_id=reminder_id, reminder_operation=reminder_operation, photo_id=photo_id, connection=managed)
        from .scorer import refuses_memory
        refused = refuses_memory(user_text)
        if refused:
            self._invalidate_pending(connection)
        if refused or not self.memory_enabled(connection=connection):
            if turn_id is not None:
                connection.execute("INSERT OR IGNORE INTO memory_processed_turns VALUES (?,?)",
                    (turn_id, _utc_iso(_resolved_now(observed_at))))
            if reminder_id is not None and reminder_operation == "update":
                # Paused saving records no event at the new time, but the old
                # time must not stay active beside the moved reminder.
                self.link_reminder_turn(reminder_id, "update", (), connection=connection, now=observed_at)
            return None
        identifier = turn_id or uuid.uuid4().hex
        if connection.execute("SELECT 1 FROM memory_processed_turns WHERE turn_id=?", (identifier,)).fetchone():
            return None
        values = (identifier, user_text, assistant_text, _utc_iso(_resolved_now(observed_at)), reminder_id, reminder_operation, photo_id)
        connection.execute("INSERT OR IGNORE INTO memory_outbox VALUES (?,?,?,?,?,?,?)", values)
        row = dict(connection.execute("SELECT * FROM memory_outbox WHERE turn_id=?", (identifier,)).fetchone())
        if (row["user_text"], row["assistant_text"], row["photo_id"], row["reminder_id"], row["reminder_operation"]) != (user_text, assistant_text, photo_id, reminder_id, reminder_operation):
            raise ValueError("Memory turn ID already belongs to other evidence")
        return row

    def pending_turns(self) -> list[dict]:
        with self.transaction() as connection:
            return [dict(row) for row in connection.execute("SELECT * FROM memory_outbox ORDER BY observed_at,rowid")]

    def management_page(self, *, offset: int = 0, limit: int = 50) -> dict:
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("記憶分頁參數不正確。")
        with self.transaction() as connection:
            rows = connection.execute("SELECT * FROM memories ORDER BY id DESC LIMIT ? OFFSET ?", (limit,offset)).fetchall()
            from .scorer import memory_category
            from app.care.service import care_kind_of
            from app.care.storage import load_states, read_preferences
            states, now = load_states(connection), _resolved_now(None)

            def care_fields(row: dict) -> dict:
                # Whether a gentle follow-up may come from this memory, and the person's choice for it.
                state = states.get(row["id"])
                kind = care_kind_of(row, now=now)[0] if row.get("status") == "active" else None
                return {"care_kind": kind or (state.care_kind if state else None),
                        "care_status": state.followup_status if state else ("pending" if kind else None)}
            prefix_length = len(PREFERENCE_BLOCK_PREFIX)
            blocks = connection.execute(
                "SELECT fingerprint, created_at FROM memory_suppressions WHERE substr(fingerprint, 1, ?) = ? "
                "ORDER BY created_at DESC, fingerprint", (prefix_length, PREFERENCE_BLOCK_PREFIX),
            ).fetchall()
            return {"entries":[{**dict(row), "memory_category": memory_category(dict(row)), **care_fields(dict(row)),
                                "can_block_resaving": row["type"] == "preference" and row["sensitive"] == "none"
                                and preference_key(row["content"]) is not None} for row in rows], "total":connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0],
                "offset":offset, "limit":limit, "enabled":self.memory_enabled(connection=connection),
                "pending_count":connection.execute("SELECT COUNT(*) FROM memory_outbox").fetchone()[0],
                "save_blocks": [{"id": row["fingerprint"][prefix_length:], "created_at": row["created_at"]}
                                for row in blocks],
                "care_preferences": read_preferences(connection).to_dict()}

    def manage_memory(self, memory_id: int, *, expected_updated_at: str, content: str | None = None,
                      delete: bool = False, pause_after_delete: bool = False,
                      block_resaving: bool = False) -> None:
        """Explicit user correction/removal, never a model-issued tool action."""
        if type(memory_id) is not int or memory_id < 1 or not isinstance(expected_updated_at,str):
            raise ValueError("記憶識別或版本不正確。")
        if type(delete) is not bool or type(pause_after_delete) is not bool or (pause_after_delete and not delete):
            raise ValueError("只有刪除記憶時可以選擇暫停保存。")
        if type(block_resaving) is not bool or (block_resaving and not delete):
            raise ValueError("只有刪除記憶時可以選擇禁止再次保存。")
        if not delete and (not isinstance(content,str) or not 1 <= len(content.strip()) <= 2000 or "\x00" in content):
            raise ValueError("記憶內容需為 1 至 2000 字。")
        with self.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            if row is None:
                raise KeyError("找不到這筆記憶。")
            if row["updated_at"] != expected_updated_at:
                raise ValueError("這筆記憶已變更，請重新載入後再操作。")
            block = None
            if block_resaving:
                if row["type"] == "preference" and row["sensitive"] == "none":
                    block = self._preference_block(row["content"], connection)
                if block is None:
                    raise ValueError("這筆內容不支援禁止再次保存。")
            # Invalidate extraction work prepared from an older view, so it
            # cannot immediately reintroduce data the user just changed.
            self._invalidate_pending(connection)
            connection.execute("DELETE FROM memory_embeddings WHERE memory_id=?", (memory_id,))
            health_exists = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='health_observations'").fetchone()
            if health_exists:
                connection.execute("DELETE FROM health_observations WHERE memory_id=?", (memory_id,))
            care_exists = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_care_state'").fetchone()
            if care_exists and delete:
                # Deleted: no care question may come from it again (2026-11-30).
                connection.execute("DELETE FROM memory_care_state WHERE memory_id=?", (memory_id,))
            elif care_exists:
                # Corrected by the person: the follow-up restarts from the corrected content, keeping its cooldown.
                connection.execute("UPDATE memory_care_state SET followup_status='pending', user_feedback=NULL "
                                   "WHERE memory_id=? AND followup_status <> 'dismissed'", (memory_id,))
            if delete:
                connection.execute("INSERT OR IGNORE INTO memory_suppressions VALUES (?,?)",
                    (block or self._fingerprint(row["content"], connection), _utc_iso(_resolved_now(None))))
                connection.execute("DELETE FROM memory_reminder_links WHERE memory_id=?", (memory_id,))
                connection.execute("DELETE FROM memory_photo_links WHERE memory_id=?", (memory_id,))
                connection.execute("UPDATE memories SET supersedes=NULL WHERE supersedes=?", (memory_id,))
                connection.execute("DELETE FROM memories WHERE id=?", (memory_id,))
                if pause_after_delete:
                    # The user's selected pause and deletion are one commit.
                    # _invalidate_pending above already retires queued work.
                    connection.execute("UPDATE memory_settings SET enabled=0 WHERE id=1")
            else:
                text = content.strip()
                connection.execute("UPDATE memories SET content=?,source_text=?,content_confidence='high',source_kind='user_edit',confirmation_status='user_confirmed',updated_at=? WHERE id=?",
                    (text, "使用者在記憶管理頁確認：" + text, _utc_iso(_resolved_now(None)), memory_id))

    def set_memory_enabled(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        with self.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("UPDATE memory_settings SET enabled=? WHERE id=1", (int(enabled),))
            if not enabled:
                self._invalidate_pending(connection)

    def outbox_is_current(self, ids: tuple[str, ...], connection: sqlite3.Connection) -> bool:
        if not self.memory_enabled(connection=connection):
            return False
        return all(connection.execute("SELECT 1 FROM memory_outbox WHERE turn_id=?", (identifier,)).fetchone() for identifier in ids)

    def acknowledge_turns(self, ids: tuple[str, ...], connection: sqlite3.Connection) -> None:
        connection.executemany("INSERT OR IGNORE INTO memory_processed_turns VALUES (?,?)",
            [(identifier, _utc_iso(_resolved_now(None))) for identifier in ids])
        connection.executemany("DELETE FROM memory_outbox WHERE turn_id=?", [(identifier,) for identifier in ids])

    def save_memories(
        self,
        memories: Iterable[tuple[dict[str, Any], int, str]],
        *,
        now: datetime | None = None,
    ) -> list[int]:
        """Apply an already-related extraction batch atomically."""
        row_ids: list[int] = []
        with self.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            for candidate, total_score, source_text in memories:
                result = self.apply_candidate(
                    candidate,
                    total_score,
                    source_text,
                    connection=connection,
                    now=now,
                )
                row_ids.append(result.row_id)
        return row_ids

    def apply_candidate(
        self,
        candidate: dict[str, Any],
        total_score: int,
        source_text: str,
        *,
        connection: sqlite3.Connection,
        now: datetime | None = None,
        named_day_until: datetime | None = None,
    ) -> MemoryApplyResult:
        """Apply an LLM-proposed relation after deterministic target checks.

        `named_day_until` ends an event whose evidence names a calendar day
        but no hour; see `_calculate_expires_at`.
        """
        relation = candidate.get("relation", "new")
        target_id = candidate.get("target_memory_id")
        resolved_now = _resolved_now(now)
        now_iso = _utc_iso(resolved_now)
        from .scorer import refuses_memory
        from .transcript import parse_conversation
        turns = parse_conversation(source_text)
        evidence = source_text if turns is None else "\n".join(turn["user_text"] for turn in turns)
        if not self.memory_enabled(connection=connection) or refuses_memory(evidence):
            raise ValueError("Memory saving is paused or the user refused storage")
        if self.is_suppressed(candidate["content"], evidence, connection):
            raise ValueError("The user deleted this memory; automatic storage is suppressed")
        from .scorer import requests_memory
        if requests_memory(evidence):
            connection.execute("DELETE FROM memory_suppressions WHERE fingerprint=?",
                (self._fingerprint(candidate["content"], connection),))

        if relation == "new" and target_id is None:
            # Model omissions cannot create unbounded literal duplicates. This
            # runs inside the same serialized write transaction as the insert.
            duplicate = connection.execute(
                "SELECT id FROM memories WHERE type=? AND TRIM(content)=? AND sensitive=? "
                "AND status='active' AND (expires_at IS NULL OR expires_at>?) "
                "AND (event_time=? OR (event_time IS NULL AND CAST(? AS TEXT) IS NULL)) ORDER BY id LIMIT 1",
                (candidate["type"], candidate["content"].strip(), candidate["sensitive"], now_iso,
                 candidate.get("event_time"), candidate.get("event_time")),
            ).fetchone()
            if duplicate:
                relation, target_id = "update", int(duplicate[0])

        if relation == "new":
            if target_id is not None:
                raise ValueError("A new memory cannot target an existing memory")
            cursor = self._insert(
                connection,
                candidate,
                total_score,
                source_text,
                relation="new",
                supersedes=None,
                now=resolved_now,
                named_day_until=named_day_until,
            )
            self._supersede_contradicted(connection, now_iso=now_iso)
            return MemoryApplyResult(int(cursor.lastrowid), relation, None)

        if relation not in {"update", "conflict"}:
            raise ValueError(f"Invalid memory relation: {relation!r}")
        if type(target_id) is not int:
            raise ValueError(f"{relation} requires an integer target_memory_id")
        target = connection.execute(
            "SELECT * FROM memories WHERE id = ? AND status = 'active'",
            (target_id,),
        ).fetchone()
        if target is None:
            raise ValueError(f"Memory target #{target_id} is missing or not active")
        expected = candidate.get("_expected_updated_at")
        if expected is not None and target["updated_at"] != expected:
            raise ValueError("Memory target changed during extraction; retry from a fresh snapshot")
        if target["type"] != candidate["type"]:
            raise ValueError(
                f"Memory target #{target_id} has type {target['type']!r}, "
                f"not {candidate['type']!r}"
            )

        source = source_text.strip()
        if not source:
            raise ValueError("source_text cannot be blank")
        if relation == "update":
            use_new_scores = total_score > target["total_score"]
            personalization = (
                candidate["personalization"]["score"]
                if use_new_scores
                else target["personalization"]
            )
            future_relevance = (
                candidate["future_relevance"]["score"]
                if use_new_scores
                else target["future_relevance"]
            )
            # Lifetime describes the current content, not its historical peak
            # relevance. A lower-scoring temporary update must not inherit an
            # old permanent lifetime (nor a stable update an old expiry).
            persistence = candidate["persistence"]["score"]
            retained_score = max(target["total_score"], total_score)
            retained_confidence = max(
                (target["confidence"], candidate["confidence"]),
                key=CONFIDENCE_RANK.__getitem__,
            )
            current_confidence = updated_content_confidence(dict(target), candidate)
            expires_at = _calculate_expires_at(
                candidate,
                persistence=persistence,
                now=resolved_now,
                named_day_until=named_day_until,
            )
            connection.execute(
                """
                UPDATE memories
                SET content = ?, source_text = ?,
                    personalization = ?, future_relevance = ?, persistence = ?,
                    total_score = ?, confidence = ?, content_confidence = ?, sensitive = ?,
                    frequency = frequency + 1, relation = 'update',
                    expires_at = ?, updated_at = ?, event_time = ?, observed_at = ?,
                    source_kind = ?, confirmation_status = ?
                WHERE id = ?
                """,
                (
                    candidate["content"],
                    source,
                    personalization,
                    future_relevance,
                    persistence,
                    retained_score,
                    retained_confidence,
                    current_confidence,
                    candidate["sensitive"],
                    expires_at,
                    now_iso,
                    candidate.get("event_time"),
                    candidate.get("observed_at", now_iso),
                    candidate.get("source_kind", "user_statement"),
                    candidate.get("confirmation_status", "unconfirmed" if candidate["confidence"] != "high" else "reported"),
                    target_id,
                ),
            )
            return MemoryApplyResult(target_id, relation, target_id)

        connection.execute(
            "UPDATE memories SET status = 'superseded', updated_at = ? WHERE id = ?",
            (now_iso, target_id),
        )
        cursor = self._insert(
            connection,
            candidate,
            total_score,
            source,
            relation="conflict",
            supersedes=target_id,
            now=resolved_now,
            named_day_until=named_day_until,
        )
        self._supersede_contradicted(connection, now_iso=now_iso)
        return MemoryApplyResult(int(cursor.lastrowid), relation, target_id)

    def _supersede_contradicted(self, connection: sqlite3.Connection, *, now_iso: str) -> int:
        """Retire older active preference/routine/fact rows contradicted by a newer negative statement."""
        from .context import contradicted_by_later_memory

        rows = [
            dict(r)
            for r in connection.execute(
                "SELECT id, type, content, status, observed_at, created_at, updated_at "
                "FROM memories WHERE status = 'active'"
            ).fetchall()
        ]
        stale_ids = contradicted_by_later_memory(rows)
        if not stale_ids:
            return 0
        count = 0
        for stale_id in sorted(stale_ids):
            cur = connection.execute(
                "UPDATE memories SET status = 'superseded', updated_at = ? WHERE id = ? AND status = 'active'",
                (now_iso, int(stale_id)),
            )
            count += cur.rowcount
        return count

    def link_reminder_turn(
        self,
        reminder_id: int,
        operation: str,
        memory_ids: Iterable[int],
        *,
        connection: sqlite3.Connection,
        now: datetime | None = None,
    ) -> list[int]:
        """Tie a reminder turn's event memories to its reminder.

        The reminder table is the source of truth for the time. An update
        supersedes the reminder's event memories from earlier turns, so "八點吃藥"
        does not stay active beside "九點吃藥" after the reminder moved. Returns
        the superseded IDs.
        """
        if operation not in {"create", "update"}:
            raise ValueError(f"Invalid reminder operation: {operation!r}")
        current = sorted(set(memory_ids))
        now_iso = _utc_iso(_resolved_now(now))
        connection.execute(REMINDER_LINKS_SCHEMA)
        connection.executemany(
            "INSERT OR IGNORE INTO memory_reminder_links (memory_id, reminder_id, created_at) "
            "VALUES (?, ?, ?)",
            [(memory_id, reminder_id, now_iso) for memory_id in current],
        )
        connection.execute(RETIRED_REMINDERS_SCHEMA)
        retired = connection.execute("SELECT retired_at FROM memory_retired_reminders WHERE reminder_id=?", (reminder_id,)).fetchone()
        if retired is not None:
            self._expire_reminder_links(reminder_id, connection=connection, at=retired["retired_at"])
            return []
        if operation != "update":
            return []
        stale = [
            int(row["id"])
            for row in connection.execute(
                "SELECT m.id FROM memories m "
                "JOIN memory_reminder_links l ON l.memory_id = m.id "
                "WHERE l.reminder_id = ? AND m.status = 'active' ORDER BY m.id",
                (reminder_id,),
            )
            if int(row["id"]) not in current
        ]
        if not stale:
            return []
        connection.executemany(
            "UPDATE memories SET status = 'superseded', updated_at = ? WHERE id = ?",
            [(now_iso, memory_id) for memory_id in stale],
        )
        connection.executemany(
            "UPDATE memories SET supersedes = ? WHERE id = ? AND supersedes IS NULL",
            [(stale[-1], memory_id) for memory_id in current],
        )
        return stale

    def retire_reminder(self, reminder_id: int, *, now: datetime | None = None) -> None:
        """Retire linked events, including any extraction that commits later."""
        if type(reminder_id) is not int or reminder_id < 1:
            raise ValueError("reminder_id must be positive")
        at = _utc_iso(_resolved_now(now))
        with self.transaction() as connection:
            connection.execute(RETIRED_REMINDERS_SCHEMA)
            connection.execute("INSERT OR IGNORE INTO memory_retired_reminders VALUES (?,?)", (reminder_id, at))
            self._expire_reminder_links(reminder_id, connection=connection, at=at)

    def retired_reminder_ids(self) -> set[int]:
        with self.transaction() as connection:
            return {int(row[0]) for row in connection.execute("SELECT reminder_id FROM memory_retired_reminders")}

    @staticmethod
    def _expire_reminder_links(reminder_id: int, *, connection: sqlite3.Connection, at: str) -> None:
        connection.execute(
            "UPDATE memories SET status='expired',expires_at=?,updated_at=? "
            "WHERE status='active' AND id IN (SELECT memory_id FROM memory_reminder_links WHERE reminder_id=?)",
            (at, at, reminder_id),
        )

    def expire_active(
        self,
        *,
        now: datetime | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> int:
        """Persist the expired state for stale active memories."""
        now_iso = _utc_iso(_resolved_now(now))
        query = (
            "UPDATE memories SET status = 'expired' "
            "WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= ?"
        )
        if connection is not None:
            return connection.execute(query, (now_iso,)).rowcount
        with self.transaction() as managed:
            return managed.execute(query, (now_iso,)).rowcount

    def retrieve_recent(
        self,
        *,
        limit: int = DEFAULT_RETRIEVAL_LIMIT,
        excluded_sensitive: tuple[str, ...] = ("financial",),
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        if limit < 1:
            raise ValueError("limit must be at least 1")

        query = "SELECT * FROM memories WHERE status = 'active' AND (expires_at IS NULL OR expires_at > ?)"
        parameters: list[Any] = [_utc_iso(_resolved_now(now))]
        if excluded_sensitive:
            placeholders = ", ".join("?" for _ in excluded_sensitive)
            query += f" AND sensitive NOT IN ({placeholders})"
            parameters.extend(excluded_sensitive)
        query += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        parameters.append(limit)

        with self.transaction() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def retrieve_active(
        self,
        *,
        excluded_sensitive: tuple[str, ...] = ("financial",),
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Return every active memory, strongest first, without a row limit."""
        query = "SELECT * FROM memories WHERE status = 'active' AND (expires_at IS NULL OR expires_at > ?)"
        parameters: list[Any] = [_utc_iso(_resolved_now(now))]
        if excluded_sensitive:
            placeholders = ", ".join("?" for _ in excluded_sensitive)
            query += f" AND sensitive NOT IN ({placeholders})"
            parameters.extend(excluded_sensitive)
        query += " ORDER BY total_score DESC, updated_at DESC, id DESC"

        with self.transaction() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [dict(row) for row in rows]

    def retrieve_for_matching(
        self,
        *,
        limit: int = DEFAULT_MATCHING_LIMIT,
        connection: sqlite3.Connection | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Return active memories for LLM relation matching, including sensitive rows."""
        if limit < 1:
            raise ValueError("limit must be at least 1")
        query = (
            "SELECT * FROM memories WHERE status = 'active' AND (expires_at IS NULL OR expires_at > ?) "
            "ORDER BY updated_at DESC, id DESC LIMIT ?"
        )
        if connection is not None:
            return [dict(row) for row in connection.execute(query, (_utc_iso(_resolved_now(now)), limit)).fetchall()]
        with self.transaction() as managed:
            return [dict(row) for row in managed.execute(query, (_utc_iso(_resolved_now(now)), limit)).fetchall()]

    def photo_memory_ids(self, photo_id: str) -> set[int]:
        """Every memory linked to the photo, of any type."""
        with self.transaction() as connection:
            return {row[0] for row in connection.execute(
                "SELECT memory_id FROM memory_photo_links WHERE photo_id = ?", (photo_id,))}

    def retrieve_photo_stories(self, photo_id: str, *, limit: int = 2) -> list[dict[str, Any]]:
        if not photo_id or limit < 1:
            raise ValueError("photo_id and a positive limit are required")
        with self.transaction() as connection:
            rows = connection.execute(
                "SELECT m.* FROM memories m JOIN memory_photo_links p ON p.memory_id = m.id "
                "WHERE p.photo_id = ? AND m.type = 'life_story' AND m.status = 'active' "
                "AND m.sensitive != 'financial' ORDER BY m.updated_at DESC, m.id DESC LIMIT ?",
                (photo_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def all_memories(self) -> list[dict[str, Any]]:
        """Return active, superseded, and expired rows for audit/debug views."""
        with self.transaction() as connection:
            rows = connection.execute("SELECT * FROM memories ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def count(self) -> int:
        with self.transaction() as connection:
            return int(connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0])

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _insert(
        connection: sqlite3.Connection,
        candidate: dict[str, Any],
        total_score: int,
        source_text: str,
        *,
        relation: str,
        supersedes: int | None,
        now: datetime,
        named_day_until: datetime | None = None,
    ) -> sqlite3.Cursor:
        source = source_text.strip()
        if not source:
            raise ValueError("source_text cannot be blank")
        now_iso = _utc_iso(now)
        expires_at = _calculate_expires_at(
            candidate,
            persistence=candidate["persistence"]["score"],
            now=now,
            named_day_until=named_day_until,
        )
        return connection.execute(
            """
            INSERT INTO memories (
                type, content, source_text, first_source_text,
                personalization, future_relevance, persistence, total_score,
                confidence, content_confidence, sensitive, frequency, status, relation, supersedes,
                expires_at, created_at, updated_at, event_time, observed_at, source_kind, confirmation_status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'active', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                candidate["type"],
                candidate["content"],
                source,
                source,
                candidate["personalization"]["score"],
                candidate["future_relevance"]["score"],
                candidate["persistence"]["score"],
                total_score,
                candidate["confidence"],
                candidate["confidence"],
                candidate["sensitive"],
                relation,
                supersedes,
                expires_at,
                now_iso,
                now_iso,
                candidate.get("event_time"),
                candidate.get("observed_at", now_iso),
                candidate.get("source_kind", "user_statement"),
                candidate.get("confirmation_status", "unconfirmed" if candidate["confidence"] != "high" else "reported"),
            ),
        )
