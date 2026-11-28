"""Memory provenance and content-free background processing receipts.

Additive only. Downgrade deliberately retains the added data, so rolling back
application code cannot erase provenance or permit deleted turns to be replayed.
Re-upgrade is idempotent. No existing memories or health observations are touched.
"""
from alembic import op

revision = "20261117_0022"
down_revision = "20261117_0021"
branch_labels = None
depends_on = None


def upgrade():
    for column in (
        "event_time TEXT", "observed_at TEXT",
        "source_kind TEXT NOT NULL DEFAULT 'legacy'",
        "confirmation_status TEXT NOT NULL DEFAULT 'unconfirmed'",
    ):
        op.execute(f"ALTER TABLE vocare_agent.memories ADD COLUMN IF NOT EXISTS {column}")
    op.execute("ALTER TABLE vocare_agent.memory_settings ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 0")
    op.execute("ALTER TABLE vocare_agent.memory_settings ADD COLUMN IF NOT EXISTS suppression_key TEXT NOT NULL DEFAULT ''")
    # A client request UUID may be reused by another senior. Scope uniqueness
    # to the owner just like request receipts; no rows or IDs need rewriting.
    op.execute("ALTER TABLE vocare_agent.memory_outbox DROP CONSTRAINT memory_outbox_pkey")
    op.execute("ALTER TABLE vocare_agent.memory_outbox ADD PRIMARY KEY (senior_id,turn_id)")
    op.execute("""CREATE TABLE IF NOT EXISTS vocare_agent.memory_processed_turns (
        turn_id TEXT NOT NULL, processed_at TEXT NOT NULL,
        senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer
            REFERENCES public.seniors(id) ON DELETE CASCADE,
        PRIMARY KEY (senior_id, turn_id)
    )""")
    op.execute("ALTER TABLE vocare_agent.memory_processed_turns ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE vocare_agent.memory_processed_turns FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS senior_isolation ON vocare_agent.memory_processed_turns")
    op.execute("""CREATE POLICY senior_isolation ON vocare_agent.memory_processed_turns
        USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer)
        WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer)""")
    op.execute("""CREATE TABLE IF NOT EXISTS vocare_agent.memory_suppressions (
        fingerprint TEXT NOT NULL, created_at TEXT NOT NULL,
        senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer
            REFERENCES public.seniors(id) ON DELETE CASCADE,
        PRIMARY KEY (senior_id,fingerprint)
    )""")
    op.execute("ALTER TABLE vocare_agent.memory_suppressions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE vocare_agent.memory_suppressions FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS senior_isolation ON vocare_agent.memory_suppressions")
    op.execute("""CREATE POLICY senior_isolation ON vocare_agent.memory_suppressions
        USING (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer)
        WITH CHECK (senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer)""")


def downgrade():
    # Schema retention is intentional: old code ignores additive columns/tables.
    # Do not run downgrade of 0019 (DROP SCHEMA) as a memory-policy rollback.
    pass
