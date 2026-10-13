"""Persist memory metadata while keeping image bytes outside PostgreSQL."""
from alembic import op
import sqlalchemy as sa

revision = "20261013_0017"
down_revision = "20261004_0016"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "memory_moments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("memory_date", sa.Date(), nullable=False),
        sa.Column("created_by_account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_by_role", sa.String(20), nullable=False),
        sa.Column("created_by_name", sa.String(80), nullable=False),
        sa.Column("image_status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("storage_key", sa.String(500), nullable=True),
        sa.Column("image_mime_type", sa.String(30), nullable=True),
        sa.Column("image_size_bytes", sa.Integer(), nullable=True),
        sa.Column("image_width", sa.Integer(), nullable=True),
        sa.Column("image_height", sa.Integer(), nullable=True),
        sa.Column("image_sha256", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("created_by_role IN ('senior', 'family')", name="ck_memory_moments_creator_role"),
        sa.CheckConstraint("image_status IN ('pending', 'ready')", name="ck_memory_moments_image_status"),
        sa.CheckConstraint("image_size_bytes IS NULL OR image_size_bytes >= 0", name="ck_memory_moments_image_size"),
        sa.CheckConstraint("image_width IS NULL OR image_width > 0", name="ck_memory_moments_image_width"),
        sa.CheckConstraint("image_height IS NULL OR image_height > 0", name="ck_memory_moments_image_height"),
        sa.CheckConstraint("(image_status = 'pending' AND storage_key IS NULL) OR (image_status = 'ready' AND storage_key IS NOT NULL)", name="ck_memory_moments_image_state"),
        sa.UniqueConstraint("storage_key", name="uq_memory_moments_storage_key"),
    )
    op.create_index("idx_memory_moments_senior_date", "memory_moments", ["senior_id", "memory_date"])
    op.create_index("idx_memory_moments_creator", "memory_moments", ["created_by_account_id"])


def downgrade():
    op.drop_table("memory_moments")
