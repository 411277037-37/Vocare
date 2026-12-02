"""Short-term safety state per senior: an emergency stays in force across turns until a stated way out.

One row per senior with the category, severity, phase, times and the way out; never the person's words
(agent-patches/runtime/app/agent/safety_state.py). Additive only and idempotent (IF NOT EXISTS), with forced row
level security by senior like 0026. Downgrade keeps the table, as 0022, 0026 and 0027 keep their data.

Revision ID: 20261202_0028
Revises: 20261201_0027
"""
from alembic import op

revision = "20261202_0028"
down_revision = "20261201_0027"
branch_labels = None
depends_on = None

_POLICY = "(senior_id = nullif(current_setting('vocare.senior_id',true),'')::integer)"


def upgrade():
    op.execute("""CREATE TABLE IF NOT EXISTS vocare_agent.safety_states (
        id INTEGER NOT NULL DEFAULT 1 CHECK (id = 1),
        category TEXT NOT NULL CHECK (category IN ('physical', 'medication', 'self_harm', 'self_harm_other')),
        severity TEXT NOT NULL CHECK (severity IN ('urgent', 'emergency')),
        phase TEXT NOT NULL CHECK (phase IN ('active', 'resolved')),
        started_at TEXT NOT NULL,
        last_event_at TEXT NOT NULL,
        followup_count INTEGER NOT NULL DEFAULT 0 CHECK (followup_count >= 0),
        resolved_at TEXT,
        exit_reason TEXT CHECK (exit_reason IS NULL OR exit_reason IN
            ('professional_help', 'user_correction', 'symptoms_resolved', 'caregiver_cleared')),
        updated_at TEXT NOT NULL,
        senior_id INTEGER NOT NULL DEFAULT current_setting('vocare.senior_id')::integer
            REFERENCES public.seniors(id) ON DELETE CASCADE,
        PRIMARY KEY (senior_id, id)
    )""")
    op.execute("ALTER TABLE vocare_agent.safety_states ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE vocare_agent.safety_states FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS senior_isolation ON vocare_agent.safety_states")
    op.execute(f"CREATE POLICY senior_isolation ON vocare_agent.safety_states USING {_POLICY} WITH CHECK {_POLICY}")


def downgrade():
    # Retained on purpose (see module docstring); older code ignores the table.
    pass
