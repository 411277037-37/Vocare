"""新增提醒排程、生活狀態與服藥狀態流程

Revision ID: 20260807_0003
Revises: 20260807_0002
Create Date: 2026-08-07
"""

from typing import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260807_0003"
down_revision: str | None = "20260807_0002"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_medication_records_status", "medication_records", type_="check"
    )
    op.create_check_constraint(
        "ck_medication_records_status",
        "medication_records",
        "status IN ('pending', 'snoozed', 'taken', 'missed', 'skipped')",
    )
    op.add_column(
        "medication_records",
        sa.Column("snoozed_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "medication_records",
        sa.Column("missed_alert_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "medication_records",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_foreign_key(
        "fk_medication_records_missed_alert_id_alerts",
        "medication_records",
        "alerts",
        ["missed_alert_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_table(
        "reminders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reminder_type", sa.String(length=30), nullable=False),
        sa.Column("title", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "status", sa.String(length=20), nullable=False, server_default="pending"
        ),
        sa.Column(
            "missed_after_minutes",
            sa.Integer(),
            nullable=False,
            server_default="30",
        ),
        sa.Column("snoozed_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "reminder_type IN ('appointment', 'hydration', 'meal', 'rest', 'other')",
            name="ck_reminders_type",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'snoozed', 'completed', 'missed', 'cancelled')",
            name="ck_reminders_status",
        ),
        sa.CheckConstraint(
            "missed_after_minutes BETWEEN 1 AND 1440",
            name="ck_reminders_missed_after_minutes",
        ),
    )
    op.create_index(
        "idx_reminders_senior_time", "reminders", ["senior_id", "scheduled_at"]
    )

    op.create_table(
        "life_statuses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("category", sa.String(length=30), nullable=False),
        sa.Column("amount_ml", sa.Integer(), nullable=True),
        sa.Column("meal_status", sa.String(length=20), nullable=True),
        sa.Column("sleep_hours", sa.Numeric(precision=4, scale=2), nullable=True),
        sa.Column("discomfort_level", sa.Integer(), nullable=True),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "category IN ('hydration', 'meal', 'sleep', 'discomfort')",
            name="ck_life_statuses_category",
        ),
        sa.CheckConstraint(
            "meal_status IS NULL OR meal_status IN ('finished', 'partial', 'skipped')",
            name="ck_life_statuses_meal_status",
        ),
        sa.CheckConstraint(
            "amount_ml IS NULL OR amount_ml BETWEEN 1 AND 5000",
            name="ck_life_statuses_amount_ml",
        ),
        sa.CheckConstraint(
            "sleep_hours IS NULL OR sleep_hours BETWEEN 0 AND 24",
            name="ck_life_statuses_sleep_hours",
        ),
        sa.CheckConstraint(
            "discomfort_level IS NULL OR discomfort_level BETWEEN 0 AND 10",
            name="ck_life_statuses_discomfort_level",
        ),
        sa.CheckConstraint(
            "(category = 'hydration' AND amount_ml IS NOT NULL AND meal_status IS NULL "
            "AND sleep_hours IS NULL AND discomfort_level IS NULL) OR "
            "(category = 'meal' AND amount_ml IS NULL AND meal_status IS NOT NULL "
            "AND sleep_hours IS NULL AND discomfort_level IS NULL) OR "
            "(category = 'sleep' AND amount_ml IS NULL AND meal_status IS NULL "
            "AND sleep_hours IS NOT NULL AND discomfort_level IS NULL) OR "
            "(category = 'discomfort' AND amount_ml IS NULL AND meal_status IS NULL "
            "AND sleep_hours IS NULL AND discomfort_level IS NOT NULL)",
            name="ck_life_statuses_value_for_category",
        ),
    )
    op.create_index(
        "idx_life_statuses_senior_time",
        "life_statuses",
        ["senior_id", "recorded_at"],
    )


def downgrade() -> None:
    op.drop_index("idx_life_statuses_senior_time", table_name="life_statuses")
    op.drop_table("life_statuses")
    op.drop_index("idx_reminders_senior_time", table_name="reminders")
    op.drop_table("reminders")
    op.drop_constraint(
        "fk_medication_records_missed_alert_id_alerts",
        "medication_records",
        type_="foreignkey",
    )
    op.drop_column("medication_records", "updated_at")
    op.drop_column("medication_records", "missed_alert_id")
    op.drop_column("medication_records", "snoozed_until")
    op.drop_constraint(
        "ck_medication_records_status", "medication_records", type_="check"
    )
    op.create_check_constraint(
        "ck_medication_records_status",
        "medication_records",
        "status IN ('taken', 'missed', 'skipped')",
    )
