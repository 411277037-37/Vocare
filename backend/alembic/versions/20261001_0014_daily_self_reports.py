"""Owner-only daily qualitative reports; existing life records are unchanged."""
from alembic import op
import sqlalchemy as sa

revision = "20261001_0014"
down_revision = "20260930_0013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "daily_self_reports",
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("report_date", sa.Date(), primary_key=True),
        sa.Column("sleep_status", sa.String(10), nullable=True),
        sa.Column("physical_status", sa.String(10), nullable=True),
        sa.Column("has_eaten", sa.Boolean(), nullable=True),
        sa.CheckConstraint("sleep_status IN ('good', 'normal', 'poor')", name="ck_daily_report_sleep"),
        sa.CheckConstraint("physical_status IN ('good', 'normal', 'poor')", name="ck_daily_report_physical"),
    )


def downgrade():
    op.drop_table("daily_self_reports")
