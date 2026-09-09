"""Persist reminder delivery and action history.

Revision ID: 20260908_0007
Revises: 20260908_0006
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "20260908_0007"
down_revision: str | None = "20260908_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "reminders", sa.Column("location", sa.String(length=200), nullable=True)
    )
    op.create_table(
        "reminder_notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "medication_record_id",
            sa.Integer(),
            sa.ForeignKey("medication_records.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "reminder_id",
            sa.Integer(),
            sa.ForeignKey("reminders.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "action",
            sa.String(length=20),
            nullable=False,
            server_default="notified",
        ),
        sa.Column("action_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("snoozed_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "(medication_record_id IS NOT NULL AND reminder_id IS NULL) OR "
            "(medication_record_id IS NULL AND reminder_id IS NOT NULL)",
            name="ck_reminder_notifications_source",
        ),
        sa.CheckConstraint(
            "action IN ('notified', 'snoozed', 'taken', 'skipped', "
            "'completed', 'missed')",
            name="ck_reminder_notifications_action",
        ),
        sa.UniqueConstraint(
            "medication_record_id",
            "due_at",
            name="uq_reminder_notifications_medication_due",
        ),
        sa.UniqueConstraint(
            "reminder_id",
            "due_at",
            name="uq_reminder_notifications_reminder_due",
        ),
    )
    op.create_index(
        "idx_reminder_notifications_senior_time",
        "reminder_notifications",
        ["senior_id", "notified_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_reminder_notifications_senior_time",
        table_name="reminder_notifications",
    )
    op.drop_table("reminder_notifications")
    op.drop_column("reminders", "location")
