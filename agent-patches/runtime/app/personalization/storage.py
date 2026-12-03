"""SQLite persistence for LinUCB arms, decisions, and observed rewards."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, cast

from .linucb import ScoredAction, identity_matrix, pad_model, update_arm
from .schemas import (
    ACTIONS,
    MODEL_DIMENSION,
    shadow_user_id,
    ArmState,
    PersonalizationContext,
    PersonalizationFeedback,
    PersonalizationSelection,
    RewardValue,
    StrategyAction,
)


DEFAULT_PERSONALIZATION_DB = Path("data/personalization/personalization.db")
SCHEMA = """
CREATE TABLE IF NOT EXISTS linucb_arms (
    user_id TEXT NOT NULL,
    action TEXT NOT NULL,
    a_matrix_json TEXT NOT NULL,
    b_vector_json TEXT NOT NULL,
    pull_count INTEGER NOT NULL DEFAULT 0,
    reward_sum REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, action)
);
CREATE TABLE IF NOT EXISTS personalization_interactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id TEXT NOT NULL,
    action TEXT NOT NULL,
    context_json TEXT NOT NULL,
    context_vector_json TEXT NOT NULL,
    predicted_score REAL NOT NULL,
    delivery_status TEXT NOT NULL DEFAULT 'selected'
        CHECK (delivery_status IN ('selected', 'delivered', 'abandoned')),
    reward INTEGER CHECK (reward IN (-1, 0, 1)),
    feedback_text TEXT,
    created_at TEXT NOT NULL,
    delivered_at TEXT,
    rewarded_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_personalization_pending
ON personalization_interactions(user_id, delivery_status, reward, id DESC);
"""
# 2026-12-01 (PostgreSQL: migration 20261201_0027). What produced each decision and what became of its feedback.
INTERACTION_COLUMNS = {
    "feature_schema_version": "TEXT",       # v2 (production) when it chose
    "model_version": "TEXT",                # e.g. linucb-v2-d9-a0.7
    "selection_source": "TEXT",             # linucb / default / care_rule / concern_rule / single_allowed
    "scores_json": "TEXT",                  # every allowed action's expected reward, exploration and UCB
    "shadow_context_vector_json": "TEXT",   # the shadow schema's context at decision time
    "shadow_model_version": "TEXT",
    "care_question": "INTEGER",             # the reply carried a memory-care question
    "reward_version": "TEXT",               # the reward rule that judged the next turn
    "feedback_outcome": "TEXT",             # explicit_feedback / no_explicit_feedback / care_answer_... / topic_refusal_...
    "model_updated": "INTEGER",             # 1 when this feedback updated the arms
}


def _resolve_now(now: datetime | None) -> datetime:
    value = now or datetime.now().astimezone()
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value


def _utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _matrix_from_json(value: str) -> tuple[tuple[float, ...], ...]:
    return tuple(tuple(float(item) for item in row) for row in json.loads(value))


def _vector_from_json(value: str) -> tuple[float, ...]:
    return tuple(float(item) for item in json.loads(value))


class PersonalizationStore:
    def __init__(self, db_path: str | Path = DEFAULT_PERSONALIZATION_DB) -> None:
        self.db_path = Path(db_path)

    def initialize(self, *, now: datetime | None = None) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        _resolve_now(now)
        with self._connect() as connection:
            connection.executescript(SCHEMA)
            columns = {row["name"] for row in connection.execute("PRAGMA table_info(personalization_interactions)")}
            for name, kind in INTERACTION_COLUMNS.items():
                if name not in columns:
                    connection.execute(f"ALTER TABLE personalization_interactions ADD COLUMN {name} {kind}")

    @staticmethod
    def _ensure_user_arms(
        connection: sqlite3.Connection,
        *,
        user_id: str,
        now_iso: str,
        dimension: int = MODEL_DIMENSION,
    ) -> None:
        matrix = json.dumps(identity_matrix(dimension))
        vector = json.dumps([0.0] * dimension)
        connection.executemany(
            """
            INSERT OR IGNORE INTO linucb_arms (
                user_id, action, a_matrix_json, b_vector_json,
                pull_count, reward_sum, updated_at
            ) VALUES (?, ?, ?, ?, 0, 0, ?)
            """,
            ((user_id, action, matrix, vector, now_iso) for action in ACTIONS),
        )

    def load_arms(
        self,
        actions: tuple[StrategyAction, ...] = ACTIONS,
        *,
        user_id: str = "default",
        dimension: int = MODEL_DIMENSION,
    ) -> list[ArmState]:
        clean_user_id = user_id.strip()
        if not clean_user_id:
            raise ValueError("user_id cannot be blank")
        if not actions:
            raise ValueError("actions cannot be empty")
        if any(action not in ACTIONS for action in actions):
            raise ValueError("actions contains an unsupported action")
        now = datetime.now().astimezone()
        self.initialize(now=now)
        placeholders = ", ".join("?" for _ in actions)
        with self._connect() as connection:
            self._ensure_user_arms(
                connection,
                user_id=clean_user_id,
                now_iso=_utc_iso(now),
                dimension=dimension,
            )
            rows = connection.execute(
                f"SELECT * FROM linucb_arms WHERE user_id = ? "
                f"AND action IN ({placeholders})",
                (clean_user_id, *actions),
            ).fetchall()
        by_action = {row["action"]: row for row in rows}
        return [self._arm_from_row(by_action[action], dimension) for action in actions]

    def create_selection(
        self,
        *,
        user_id: str,
        scored_action: ScoredAction,
        context: PersonalizationContext,
        now: datetime | None = None,
        decision: dict | None = None,
    ) -> PersonalizationSelection:
        """`decision` (2026-12-01): feature_schema_version, model_version, selection_source, scores (list),
        shadow_context_vector, shadow_model_version and care_question, stored with the selection."""
        clean_user_id = user_id.strip()
        if not clean_user_id:
            raise ValueError("user_id cannot be blank")
        resolved_now = _resolve_now(now)
        now_iso = _utc_iso(resolved_now)
        self.initialize(now=resolved_now)
        with self._connect() as connection:
            self._ensure_user_arms(
                connection,
                user_id=clean_user_id,
                now_iso=now_iso,
            )
            extra = decision or {}
            shadow_vector = extra.get("shadow_context_vector")
            if shadow_vector is not None:
                self._ensure_user_arms(connection, user_id=shadow_user_id(clean_user_id), now_iso=now_iso,
                                       dimension=len(shadow_vector))
            cursor = connection.execute(
                """
                INSERT INTO personalization_interactions (
                    user_id, action, context_json, context_vector_json,
                    predicted_score, delivery_status, created_at,
                    feature_schema_version, model_version, selection_source, scores_json,
                    shadow_context_vector_json, shadow_model_version, care_question
                ) VALUES (?, ?, ?, ?, ?, 'selected', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_user_id,
                    scored_action.action,
                    json.dumps(context.to_dict(), ensure_ascii=False, sort_keys=True),
                    json.dumps(context.to_vector()),
                    scored_action.score,
                    now_iso,
                    extra.get("feature_schema_version"),
                    extra.get("model_version"),
                    extra.get("selection_source"),
                    json.dumps(extra["scores"]) if extra.get("scores") is not None else None,
                    json.dumps(list(shadow_vector)) if shadow_vector is not None else None,
                    extra.get("shadow_model_version"),
                    None if extra.get("care_question") is None else int(bool(extra["care_question"])),
                ),
            )
            selection_id = int(cursor.lastrowid)
        return PersonalizationSelection(
            selection_id=selection_id,
            user_id=clean_user_id,
            action=scored_action.action,
            score=scored_action.score,
            context=context,
            created_at=now_iso,
        )

    def mark_delivered(
        self,
        selection_id: int,
        *,
        now: datetime | None = None,
    ) -> None:
        if selection_id < 1:
            raise ValueError("selection_id must be positive")
        now_iso = _utc_iso(_resolve_now(now))
        self.initialize(now=now)
        with self._connect() as connection:
            changed = connection.execute(
                """
                UPDATE personalization_interactions
                SET delivery_status = 'delivered', delivered_at = ?
                WHERE id = ? AND delivery_status = 'selected'
                """,
                (now_iso, selection_id),
            ).rowcount
        if changed != 1:
            raise ValueError("selection is missing or is no longer selectable")

    def abandon(self, selection_id: int) -> None:
        if selection_id < 1:
            raise ValueError("selection_id must be positive")
        self.initialize()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE personalization_interactions
                SET delivery_status = 'abandoned'
                WHERE id = ? AND delivery_status = 'selected'
                """,
                (selection_id,),
            )

    def latest_pending(self, *, user_id: str) -> dict | None:
        clean_user_id = user_id.strip()
        if not clean_user_id:
            raise ValueError("user_id cannot be blank")
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM personalization_interactions
                WHERE user_id = ? AND delivery_status = 'delivered' AND reward IS NULL
                ORDER BY id DESC LIMIT 1
                """,
                (clean_user_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def abandon_pending_feedback(
        self,
        selection_id: int,
        *,
        feedback_text: str,
        now: datetime | None = None,
        outcome: str = "no_explicit_feedback",
        reward_version: str | None = None,
    ) -> None:
        """Close an attribution window without updating a LinUCB arm."""
        if selection_id < 1:
            raise ValueError("selection_id must be positive")
        clean_feedback = feedback_text.strip()
        if not clean_feedback:
            raise ValueError("feedback_text cannot be blank")
        now_iso = _utc_iso(_resolve_now(now))
        self.initialize(now=now)
        with self._connect() as connection:
            changed = connection.execute(
                """
                UPDATE personalization_interactions
                SET delivery_status = 'abandoned', feedback_text = ?, rewarded_at = ?,
                    feedback_outcome = ?, reward_version = ?, model_updated = 0
                WHERE id = ? AND delivery_status = 'delivered' AND reward IS NULL
                """,
                (clean_feedback, now_iso, outcome, reward_version, selection_id),
            ).rowcount
        if changed != 1:
            raise ValueError("selection is missing, undelivered, or already rewarded")

    def apply_reward(
        self,
        selection_id: int,
        *,
        reward: RewardValue,
        feedback_text: str,
        now: datetime | None = None,
        reward_version: str | None = None,
    ) -> PersonalizationFeedback:
        if selection_id < 1:
            raise ValueError("selection_id must be positive")
        if reward not in {-1, 0, 1}:
            raise ValueError("reward must be -1, 0, or 1")
        clean_feedback = feedback_text.strip()
        if not clean_feedback:
            raise ValueError("feedback_text cannot be blank")
        now_iso = _utc_iso(_resolve_now(now))
        self.initialize(now=now)
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM personalization_interactions
                WHERE id = ? AND delivery_status = 'delivered' AND reward IS NULL
                """,
                (selection_id,),
            ).fetchone()
            if row is None:
                raise ValueError("selection is missing, undelivered, or already rewarded")
            action = cast(StrategyAction, row["action"])
            arm_row = connection.execute(
                "SELECT * FROM linucb_arms WHERE user_id = ? AND action = ?",
                (row["user_id"], action),
            ).fetchone()
            assert arm_row is not None
            arm = self._arm_from_row(arm_row)
            # Always the context stored when the decision was made, never the current one.
            context = _vector_from_json(row["context_vector_json"])
            # A selection made before the care features had none: they were 0 then.
            context = (*context, *(0.0 for _ in range(MODEL_DIMENSION - len(context))))
            updated = update_arm(arm, context, reward)
            shadow_json = row["shadow_context_vector_json"] if "shadow_context_vector_json" in row.keys() else None
            if shadow_json:
                # The shadow model learns from the same explicit reward with its own decision-time context.
                shadow_context = _vector_from_json(shadow_json)
                shadow_row = connection.execute(
                    "SELECT * FROM linucb_arms WHERE user_id = ? AND action = ?",
                    (shadow_user_id(row["user_id"]), action),
                ).fetchone()
                if shadow_row is not None:
                    shadow = update_arm(self._arm_from_row(shadow_row, len(shadow_context)), shadow_context, reward)
                    connection.execute(
                        "UPDATE linucb_arms SET a_matrix_json = ?, b_vector_json = ?, pull_count = ?, reward_sum = ?, "
                        "updated_at = ? WHERE user_id = ? AND action = ?",
                        (json.dumps(shadow.a_matrix), json.dumps(shadow.b_vector), shadow.pull_count,
                         shadow.reward_sum, now_iso, shadow_user_id(row["user_id"]), action),
                    )
            connection.execute(
                """
                UPDATE linucb_arms
                SET a_matrix_json = ?, b_vector_json = ?, pull_count = ?,
                    reward_sum = ?, updated_at = ?
                WHERE user_id = ? AND action = ?
                """,
                (
                    json.dumps(updated.a_matrix),
                    json.dumps(updated.b_vector),
                    updated.pull_count,
                    updated.reward_sum,
                    now_iso,
                    row["user_id"],
                    action,
                ),
            )
            connection.execute(
                """
                UPDATE personalization_interactions
                SET reward = ?, feedback_text = ?, rewarded_at = ?,
                    feedback_outcome = 'explicit_feedback', reward_version = ?, model_updated = 1
                WHERE id = ?
                """,
                (reward, clean_feedback, now_iso, reward_version, selection_id),
            )
        return PersonalizationFeedback(
            selection_id=selection_id,
            action=action,
            reward=reward,
            feedback_text=clean_feedback,
            updated_at=now_iso,
        )

    def delivered_since(
        self,
        actions: tuple[StrategyAction, ...],
        *,
        user_id: str,
        since: datetime,
    ) -> bool:
        """Whether one of these actions appeared in a reply at or after `since` (any later feedback)."""
        clean_user_id = user_id.strip()
        if not clean_user_id:
            raise ValueError("user_id cannot be blank")
        if not actions:
            return False
        self.initialize()
        placeholders = ", ".join("?" for _ in actions)
        with self._connect() as connection:
            row = connection.execute(
                f"""
                SELECT 1 FROM personalization_interactions
                WHERE user_id = ? AND action IN ({placeholders})
                    AND delivered_at IS NOT NULL AND delivered_at >= ?
                LIMIT 1
                """,
                (clean_user_id, *actions, _utc_iso(_resolve_now(since))),
            ).fetchone()
        return row is not None

    def acceptance_rate(self, *, user_id: str) -> float:
        """Accepted / explicit feedback; neutral responses do not change the rate."""
        clean_user_id = user_id.strip()
        if not clean_user_id:
            raise ValueError("user_id cannot be blank")
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT
                    SUM(CASE WHEN reward = 1 THEN 1 ELSE 0 END) AS accepted,
                    SUM(CASE WHEN reward IN (-1, 1) THEN 1 ELSE 0 END) AS explicit
                FROM personalization_interactions
                WHERE user_id = ?
                """,
                (clean_user_id,),
            ).fetchone()
        explicit = int(row["explicit"] or 0)
        return 0.5 if explicit == 0 else float(row["accepted"] or 0) / explicit

    def close_unheard(self, selection_id: int, *, now: datetime | None = None) -> bool:
        """The reply carrying this strategy was interrupted before it was heard: nothing may be learned from the next
        sentence about it. Closes the attribution window without touching the arms (only if no reward yet)."""
        if selection_id < 1:
            raise ValueError("selection_id must be positive")
        self.initialize(now=now)
        with self._connect() as connection:
            changed = connection.execute(
                """
                UPDATE personalization_interactions
                SET delivery_status = 'abandoned', feedback_outcome = 'interrupted_before_heard',
                    model_updated = 0, rewarded_at = ?
                WHERE id = ? AND reward IS NULL AND delivery_status IN ('selected', 'delivered')
                """,
                (_utc_iso(_resolve_now(now)), selection_id),
            ).rowcount
        return changed == 1

    def refused_since(self, actions: tuple[str, ...], *, user_id: str, since: datetime) -> set[str]:
        """Actions this person explicitly refused (reward -1) since then and has not asked for since (read only).

        A later decision the person asked for themselves (selection_source 'user_request') lifts the pause."""
        clean_user_id = user_id.strip()
        if not clean_user_id:
            raise ValueError("user_id cannot be blank")
        if not actions:
            return set()
        self.initialize()
        placeholders = ", ".join("?" for _ in actions)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT DISTINCT action FROM personalization_interactions AS refusal WHERE user_id = ? AND reward = -1 "
                f"AND action IN ({placeholders}) AND rewarded_at >= ? AND NOT EXISTS ("
                f"SELECT 1 FROM personalization_interactions AS request WHERE request.user_id = refusal.user_id "
                f"AND request.action = refusal.action AND request.selection_source = 'user_request' "
                f"AND request.created_at > refusal.rewarded_at)",
                (clean_user_id, *actions, _utc_iso(_resolve_now(since))),
            ).fetchall()
        return {row["action"] for row in rows}

    def arm_counts(self, *, user_id: str) -> dict[str, int]:
        """How many rewards each arm has learned from (read only: never creates arms)."""
        self.initialize()
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT action, pull_count FROM linucb_arms WHERE user_id = ?", (user_id,),
            ).fetchall()
        return {row["action"]: int(row["pull_count"]) for row in rows}

    def list_interactions(self, *, user_id: str | None = None) -> list[dict]:
        self.initialize()
        query = "SELECT * FROM personalization_interactions"
        parameters: tuple[str, ...] = ()
        if user_id is not None:
            query += " WHERE user_id = ?"
            parameters = (user_id,)
        query += " ORDER BY id"
        with self._connect() as connection:
            return [dict(row) for row in connection.execute(query, parameters)]

    @staticmethod
    def _arm_from_row(row: sqlite3.Row, dimension: int = MODEL_DIMENSION) -> ArmState:
        # Arms saved before the two care features (7 dimensions) are extended on read (2026-11-30); the stored
        # row keeps its size until a reward updates it. A larger stored arm than expected is refused, never cut.
        matrix, vector = pad_model(
            _matrix_from_json(row["a_matrix_json"]), _vector_from_json(row["b_vector_json"]), dimension,
        )
        return ArmState(
            action=cast(StrategyAction, row["action"]),
            a_matrix=matrix,
            b_vector=vector,
            pull_count=int(row["pull_count"]),
            reward_sum=float(row["reward_sum"]),
        )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()
