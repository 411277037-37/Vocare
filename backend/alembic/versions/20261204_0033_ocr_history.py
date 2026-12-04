"""Keep a durable, photo-free summary of each medication document recognition.

Review drafts expire and are purged after 30 minutes; this table keeps the
OCR text candidates, the reviewer's confirmed values and the saved result so
the history survives draft cleanup and new logins. No image data is stored.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261204_0033"
down_revision = "20261203_0032"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "medication_ocr_history",
        # Same value as the review draft id, without a foreign key: drafts are purged.
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("creator_account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", ondelete="SET NULL")),
        sa.Column("creator_role", sa.String(16), nullable=False),
        sa.Column("recognized_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("document_type", sa.String(24), nullable=False),
        sa.Column("medication_count", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("original", JSONB(), nullable=False),
        sa.Column("confirmed", JSONB()),
        sa.Column("result", JSONB()),
        sa.Column("superseded_by", sa.Uuid()),
        sa.CheckConstraint("status IN ('recognized', 'confirmed', 'saved', 'superseded')",
                           name="ck_med_ocr_history_status"),
        sa.CheckConstraint("medication_count >= 0", name="ck_med_ocr_history_count"),
        sa.CheckConstraint("creator_role IN ('senior', 'family')", name="ck_med_ocr_history_role"),
    )
    op.create_index("ix_med_ocr_history_owner", "medication_ocr_history",
                    ["creator_account_id", "senior_id", "recognized_at"])
    op.create_index("ix_med_ocr_history_senior", "medication_ocr_history", ["senior_id"])


def downgrade():
    op.drop_table("medication_ocr_history")
