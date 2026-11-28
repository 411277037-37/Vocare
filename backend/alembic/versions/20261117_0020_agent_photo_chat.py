"""Agent turns about a 回憶時光 photo keep their own conversation history.

Revision ID: 20261117_0020
Revises: 20261116_0019

No foreign key: deleting a photo must not turn its exchanges into general chat history.
"""
from alembic import op

revision = "20261117_0020"
down_revision = "20261116_0019"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("ALTER TABLE vocare_agent.chat_turns ADD COLUMN photo_id INTEGER CHECK (photo_id > 0)")
    op.execute("CREATE INDEX chat_turns_photo_history ON vocare_agent.chat_turns (senior_id, photo_id, created_at DESC)")


def downgrade():
    op.execute("DROP INDEX vocare_agent.chat_turns_photo_history")
    op.execute("ALTER TABLE vocare_agent.chat_turns DROP COLUMN photo_id")
