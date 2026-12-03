"""Adaptive strategy decisions: versions, selection source, every action's score, the shadow model's context and the
outcome of each decision's feedback; and the adaptive part of a decision trace.

Additive only and idempotent (IF NOT EXISTS); every new column is nullable or has a default, so earlier rows and the
LinUCB arms stay exactly as they are. Downgrade keeps the data, as 0022 and 0026 do.

Revision ID: 20261201_0027
Revises: 20261201_0026
"""
from alembic import op

revision = "20261201_0027"
down_revision = "20261201_0026"
branch_labels = None
depends_on = None

INTERACTION_COLUMNS = (
    "feature_schema_version TEXT", "model_version TEXT", "selection_source TEXT", "scores_json TEXT",
    "shadow_context_vector_json TEXT", "shadow_model_version TEXT", "care_question INTEGER",
    "reward_version TEXT", "feedback_outcome TEXT", "model_updated INTEGER",
)


def upgrade():
    for column in INTERACTION_COLUMNS:
        op.execute(f"ALTER TABLE vocare_agent.personalization_interactions ADD COLUMN IF NOT EXISTS {column}")
    op.execute("ALTER TABLE vocare_agent.decision_traces ADD COLUMN IF NOT EXISTS adaptive_json TEXT NOT NULL DEFAULT '{}'")


def downgrade():
    # Retained on purpose; older code ignores the added columns.
    pass
