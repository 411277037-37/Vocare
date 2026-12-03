"""Persist expiring medication drafts, confirmations and idempotent requests."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261130_0027"
down_revision = "20261130_0026"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "medication_review_drafts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("creator_account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("structure", JSONB(), nullable=False),
        sa.CheckConstraint("schema_version > 0 AND revision > 0", name="ck_med_review_draft_version"),
    )
    for name, column in (("expiry", "expires_at"), ("senior", "senior_id"), ("creator", "creator_account_id")):
        op.create_index(f"ix_med_review_draft_{name}", "medication_review_drafts", [column])
    op.create_table(
        "medication_review_confirmations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("draft_id", sa.Uuid(), sa.ForeignKey("medication_review_drafts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("snapshot", JSONB(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), unique=True),
        sa.UniqueConstraint("draft_id", "revision", name="uq_med_review_confirm_revision"),
    )
    op.create_table(
        "medication_review_requests",
        sa.Column("draft_id", sa.Uuid(), primary_key=True),
        sa.Column("operation", sa.String(8), primary_key=True),
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["draft_id", "revision"], ["medication_review_confirmations.draft_id",
                                "medication_review_confirmations.revision"], ondelete="CASCADE"),
        sa.CheckConstraint("operation IN ('confirm', 'dry-run')", name="ck_med_review_operation"),
    )
    op.create_index("ix_med_review_request_revision", "medication_review_requests", ["draft_id", "revision"])


def downgrade():
    op.drop_table("medication_review_requests")
    op.drop_table("medication_review_confirmations")
    op.drop_table("medication_review_drafts")
