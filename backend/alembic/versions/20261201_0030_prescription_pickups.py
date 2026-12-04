"""Persist confirmed prescriptions, pickup batches and reconciled transfers."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261201_0030"
down_revision = "20261201_0029"
branch_labels = None
depends_on = None


def upgrade():
    col = sa.Column
    ts = sa.DateTime(timezone=True)
    actor = lambda: sa.ForeignKey("user_accounts.id", ondelete="SET NULL")
    op.create_table(
        "prescriptions",
        col("id", sa.Uuid(), primary_key=True),
        col("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        col("created_by", sa.Integer(), actor()),
        col("source_draft_id", sa.Uuid(), nullable=False, unique=True),
        col("source_confirmation_id", sa.Uuid(), nullable=False),
        col("source_plan_id", sa.Uuid(), nullable=False, unique=True),
        col("request_key", sa.String(100), nullable=False),
        col("request_digest", sa.String(64), nullable=False),
        col("issued_date", sa.Date(), nullable=False),
        col("prescription_type", sa.String(24), nullable=False),
        col("approved_pickup_count", sa.Integer(), nullable=False),
        col("window_start", sa.Date()), col("window_end", sa.Date()),
        col("created_at", ts, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("created_by", "request_key", name="uq_prescription_actor_key"),
        sa.CheckConstraint("prescription_type IN ('general','chronic_refill')", name="ck_prescription_type"),
        sa.CheckConstraint("approved_pickup_count BETWEEN 1 AND 1000", name="ck_prescription_pickup_count"),
    )
    op.create_index("ix_prescriptions_senior_id", "prescriptions", ["senior_id"])
    op.create_table(
        "prescription_source_rows",
        col("id", sa.Uuid(), primary_key=True),
        col("prescription_id", sa.Uuid(), sa.ForeignKey("prescriptions.id", ondelete="CASCADE"), nullable=False),
        col("ocr_index", sa.Integer(), nullable=False), col("candidates", JSONB(), nullable=False),
        sa.UniqueConstraint("prescription_id", "ocr_index", name="uq_prescription_ocr_index"),
    )
    op.create_table(
        "prescription_pickup_batches",
        col("id", sa.Uuid(), primary_key=True),
        col("prescription_id", sa.Uuid(), sa.ForeignKey("prescriptions.id", ondelete="CASCADE"), nullable=False),
        col("sequence", sa.Integer(), nullable=False), col("revision", sa.Integer(), nullable=False),
        col("window_start", sa.Date(), nullable=False), col("window_end", sa.Date(), nullable=False),
        col("planned_date", sa.Date()), col("actual_date", sa.Date()),
        col("status", sa.String(24), nullable=False),
        col("confirmed_by", sa.Integer(), actor()), col("confirmed_at", ts, nullable=False),
        sa.UniqueConstraint("prescription_id", "sequence", name="uq_prescription_batch_sequence"),
        sa.CheckConstraint("sequence > 0 AND revision > 0", name="ck_pickup_batch_version"),
        sa.CheckConstraint("window_start <= window_end", name="ck_pickup_batch_window"),
        sa.CheckConstraint("planned_date IS NULL OR planned_date BETWEEN window_start AND window_end",
                           name="ck_pickup_batch_planned"),
        sa.CheckConstraint("actual_date IS NULL OR actual_date BETWEEN window_start AND window_end",
                           name="ck_pickup_batch_actual"),
        sa.CheckConstraint("(status IN ('not_collected','cancelled') AND actual_date IS NULL) OR "
                           "(status IN ('partially_collected','collected') AND actual_date IS NOT NULL)",
                           name="ck_pickup_batch_outcome"),
    )
    op.create_table(
        "prescription_pickup_changes",
        col("batch_id", sa.Uuid(), sa.ForeignKey("prescription_pickup_batches.id", ondelete="CASCADE"), primary_key=True),
        col("request_key", sa.String(100), primary_key=True),
        col("revision", sa.Integer(), nullable=False), col("digest", sa.String(64), nullable=False),
        col("snapshot", JSONB(), nullable=False),
        sa.UniqueConstraint("batch_id", "revision", name="uq_pickup_change_revision"),
    )
    op.create_table(
        "prescription_pickup_transfers",
        col("id", sa.Uuid(), primary_key=True),
        col("batch_id", sa.Uuid(), sa.ForeignKey("prescription_pickup_batches.id", ondelete="CASCADE"),
            nullable=False, unique=True),
        col("draft_id", sa.Uuid(), nullable=False, unique=True),
        col("request_key", sa.String(100), nullable=False), col("digest", sa.String(64), nullable=False),
        col("items", JSONB(), nullable=False), col("confirmed_by", sa.Integer(), actor()),
        col("confirmed_at", ts, nullable=False),
    )


def downgrade():
    for table in ("prescription_pickup_transfers", "prescription_pickup_changes",
                  "prescription_pickup_batches", "prescription_source_rows", "prescriptions"):
        op.drop_table(table)
