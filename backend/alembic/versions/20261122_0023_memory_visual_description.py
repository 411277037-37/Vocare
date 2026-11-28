"""What a 回憶時光 photo shows, as an AI draft a person read, could edit and saved.

Revision ID: 20261122_0023
Revises: 20261117_0022

Empty by default: no photo is described until someone ticks consent, asks for a draft and saves it.
The Agent reads it for photo chat as an AI description that may be wrong, never as the senior's words.
"""
from alembic import op

revision = "20261122_0023"
down_revision = "20261117_0022"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE public.memory_moments ADD COLUMN IF NOT EXISTS visual_description TEXT NOT NULL DEFAULT ''")


def downgrade():
    op.execute("ALTER TABLE public.memory_moments DROP COLUMN IF EXISTS visual_description")
