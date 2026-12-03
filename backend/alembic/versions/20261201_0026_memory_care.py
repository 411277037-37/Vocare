"""Memory-driven care: follow-up state per memory, care preferences, and the care part of a decision trace.

Additive only and idempotent (IF NOT EXISTS). No existing memory, setting or trace row is changed; the new
setting columns default to the behaviour of a person who has not chosen anything (care on, normal frequency).
Downgrade keeps the data, as 0022 does, so rolling back code cannot erase what the person chose.

Revision ID: 20261201_0026
Revises: 20261130_0025
"""
from alembic import op

revision = "20261201_0026"
down_revision = "20261130_0025"
branch_labels = None
depends_on = None

_POLICY = "(senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer)"


def upgrade():
    op.execute("""CREATE TABLE IF NOT EXISTS vocare_agent.memory_care_state (
        memory_id INTEGER PRIMARY KEY REFERENCES vocare_agent.memories(id) ON DELETE CASCADE,
        care_kind TEXT NOT NULL,
        topic TEXT NOT NULL DEFAULT '',
        followup_status TEXT NOT NULL DEFAULT 'pending'
            CHECK (followup_status IN ('pending', 'followed_up', 'resolved', 'deferred', 'dismissed')),
        followup_count INTEGER NOT NULL DEFAULT 0 CHECK (followup_count >= 0),
        last_followup_at TEXT,
        next_followup_at TEXT,
        user_feedback TEXT,
        last_confirmed_at TEXT,
        resolved_at TEXT,
        updated_at TEXT NOT NULL,
        senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer
            REFERENCES public.seniors(id) ON DELETE CASCADE
    )""")
    op.execute("CREATE INDEX IF NOT EXISTS idx_memory_care_state_senior ON vocare_agent.memory_care_state(senior_id)")
    op.execute("ALTER TABLE vocare_agent.memory_care_state ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE vocare_agent.memory_care_state FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS senior_isolation ON vocare_agent.memory_care_state")
    op.execute(f"CREATE POLICY senior_isolation ON vocare_agent.memory_care_state USING {_POLICY} WITH CHECK {_POLICY}")
    for column in ("care_health INTEGER NOT NULL DEFAULT 1", "care_events INTEGER NOT NULL DEFAULT 1",
                   "care_frequency TEXT NOT NULL DEFAULT 'normal'"):
        op.execute(f"ALTER TABLE vocare_agent.memory_settings ADD COLUMN IF NOT EXISTS {column}")
    op.execute("ALTER TABLE vocare_agent.decision_traces ADD COLUMN IF NOT EXISTS memory_care_json TEXT NOT NULL DEFAULT '{}'")


def downgrade():
    # Retained on purpose (see module docstring); older code ignores the added table and columns.
    pass
