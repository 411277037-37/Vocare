"""Apple 健康: a short single-use pairing code for the prebuilt VoCare Health Sync Shortcut (stored as a hash), and
the sharing scope chosen when the code was made.

Revision ID: 20261130_0025
Revises: 20261129_0024
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261130_0025"
down_revision = "20261129_0024"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("health_pairing_tokens", sa.Column("code_hash", sa.String(64)))
    op.add_column("health_pairing_tokens", sa.Column("scopes", postgresql.JSONB()))
    op.create_index(
        "uq_health_pairing_tokens_code", "health_pairing_tokens", ["code_hash"], unique=True,
        postgresql_where=sa.text("code_hash IS NOT NULL"),
    )


def downgrade():
    op.drop_index("uq_health_pairing_tokens_code", table_name="health_pairing_tokens")
    op.drop_column("health_pairing_tokens", "scopes")
    op.drop_column("health_pairing_tokens", "code_hash")
