"""Explicit per-participant consent for sending conversation context to the preview model."""
from alembic import op
import sqlalchemy as sa

revision = "20261130_0026"
down_revision = "20261130_cp025"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("message_data_consents", sa.Column(
        "reply_preview", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("message_data_consents", "reply_preview")
