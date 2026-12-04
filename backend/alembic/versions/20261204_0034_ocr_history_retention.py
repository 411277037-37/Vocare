"""OCR history retention: raw OCR text is de-identified, separate and expiring; record cancelled and failed runs.

Existing rows (written by 0033 with raw OCR lines inside `original`) lose those lines: there is no safe way to
de-identify them retroactively here, and summaries plus corrections remain.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261204_0034"
down_revision = "20261204_0033"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("medication_ocr_history", sa.Column("failure_reason", sa.String(24)))
    op.add_column("medication_ocr_history", sa.Column("raw_ocr", JSONB()))
    op.add_column("medication_ocr_history", sa.Column("raw_ocr_expires_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE medication_ocr_history SET original = original - 'ocr_lines' WHERE original ? 'ocr_lines'")
    op.drop_constraint("ck_med_ocr_history_status", "medication_ocr_history", type_="check")
    op.create_check_constraint(
        "ck_med_ocr_history_status", "medication_ocr_history",
        "status IN ('recognized', 'confirmed', 'saved', 'superseded', 'cancelled', 'failed')")
    op.create_check_constraint("ck_med_ocr_history_raw_expiry", "medication_ocr_history",
                               "raw_ocr IS NULL OR raw_ocr_expires_at IS NOT NULL")
    op.create_check_constraint("ck_med_ocr_history_failure", "medication_ocr_history",
                               "(status = 'failed') = (failure_reason IS NOT NULL)")
    op.create_index("ix_med_ocr_history_raw_expiry", "medication_ocr_history", ["raw_ocr_expires_at"],
                    postgresql_where=sa.text("raw_ocr IS NOT NULL"))


def downgrade():
    # 0033 cannot represent these states. Failed runs carry no content; a cancelled draft reads as expired.
    op.execute("DELETE FROM medication_ocr_history WHERE status = 'failed'")
    op.execute("UPDATE medication_ocr_history SET status = 'recognized' WHERE status = 'cancelled'")
    op.drop_index("ix_med_ocr_history_raw_expiry", table_name="medication_ocr_history")
    op.drop_constraint("ck_med_ocr_history_failure", "medication_ocr_history", type_="check")
    op.drop_constraint("ck_med_ocr_history_raw_expiry", "medication_ocr_history", type_="check")
    op.drop_constraint("ck_med_ocr_history_status", "medication_ocr_history", type_="check")
    op.create_check_constraint("ck_med_ocr_history_status", "medication_ocr_history",
                               "status IN ('recognized', 'confirmed', 'saved', 'superseded')")
    for column in ("raw_ocr_expires_at", "raw_ocr", "failure_reason"):
        op.drop_column("medication_ocr_history", column)
