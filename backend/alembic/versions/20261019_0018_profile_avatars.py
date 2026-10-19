"""Add private per-account profile avatars.

Revision ID: 20261019_0018
Revises: 20261013_0017
"""
from alembic import op
import sqlalchemy as sa

revision = "20261019_0018"
down_revision = "20261013_0017"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table(
        "profile_avatars",
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("storage_key", sa.String(500), nullable=False),
        sa.Column("mime_type", sa.String(30), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("size_bytes > 0", name="ck_profile_avatar_size"),
        sa.CheckConstraint("width > 0 AND height > 0", name="ck_profile_avatar_dimensions"),
        sa.UniqueConstraint("storage_key", name="uq_profile_avatars_storage_key"),
    )

def downgrade():
    op.drop_table("profile_avatars")
