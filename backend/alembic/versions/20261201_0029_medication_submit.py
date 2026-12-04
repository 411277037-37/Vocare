"""Store confirmed medication submissions and bounded treatment courses."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261201_0029"
down_revision = "20261201_0028"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "medication_review_submissions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("creator_account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", ondelete="SET NULL")),
        sa.Column("draft_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("confirmation_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("idempotency_key", sa.String(100), nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("document_type", sa.String(24), nullable=False),
        sa.Column("medication_ids", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("creator_account_id", "idempotency_key", name="uq_med_submit_actor_key"),
    )
    with op.batch_alter_table("medications") as batch:
        for name in ("strength", "frequency", "route", "quantity"):
            batch.add_column(sa.Column(name, sa.String(100)))
        batch.add_column(sa.Column("duration", sa.Integer()))
        batch.add_column(sa.Column("course_start", sa.Date()))
        batch.add_column(sa.Column("course_end", sa.Date()))
        batch.add_column(sa.Column("review_submission_id", sa.Uuid()))
        batch.add_column(sa.Column("review_row_id", sa.Uuid()))
        batch.create_foreign_key("fk_med_review_submission", "medication_review_submissions",
                                 ["review_submission_id"], ["id"], ondelete="SET NULL")
        batch.create_unique_constraint("uq_med_review_submission_row", ["review_submission_id", "review_row_id"])
        batch.create_check_constraint("ck_med_course_dates", "course_start <= course_end")
        batch.create_check_constraint("ck_med_review_course",
            "review_submission_id IS NULL OR jsonb_array_length(reminder_times) = 0 "
            "OR (course_start IS NOT NULL AND course_end IS NOT NULL)")


def downgrade():
    # Legacy scheduling has no course boundary. Suspend reviewed plans before
    # removing the fields used to enforce it.
    op.execute("UPDATE medications SET active = false WHERE review_submission_id IS NOT NULL")
    op.execute("""DELETE FROM medication_records WHERE status IN ('pending','snoozed')
        AND medication_id IN (SELECT id FROM medications WHERE review_submission_id IS NOT NULL)""")
    with op.batch_alter_table("medications") as batch:
        batch.drop_constraint("ck_med_review_course", type_="check")
        batch.drop_constraint("ck_med_course_dates", type_="check")
        batch.drop_constraint("uq_med_review_submission_row", type_="unique")
        batch.drop_constraint("fk_med_review_submission", type_="foreignkey")
        for name in ("review_row_id", "review_submission_id", "course_end", "course_start", "duration",
                     "quantity", "route", "frequency", "strength"):
            batch.drop_column(name)
    op.drop_table("medication_review_submissions")
