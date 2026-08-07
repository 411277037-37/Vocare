"""建立 VoCare PostgreSQL 初始資料表

Revision ID: 20260807_0001
Revises:
Create Date: 2026-08-07
"""

from typing import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260807_0001"
down_revision: str | None = None
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "seniors",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("birth_date", sa.Date(), nullable=True),
        sa.Column("phone", sa.String(length=30), nullable=True),
        sa.Column(
            "preferred_language",
            sa.String(length=20),
            nullable=False,
            server_default="zh-TW",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_table(
        "family_members",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("relationship_label", sa.String(length=30), nullable=False),
        sa.Column("phone", sa.String(length=30), nullable=True),
        sa.Column("email", sa.String(length=120), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_table(
        "senior_family_links",
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "family_member_id",
            sa.Integer(),
            sa.ForeignKey("family_members.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("can_view_health", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("can_receive_alerts", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_table(
        "medications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("dosage", sa.String(length=100), nullable=False),
        sa.Column("instruction", sa.String(length=300), nullable=True),
        sa.Column("reminder_times", postgresql.JSONB(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("idx_medications_senior", "medications", ["senior_id"])
    op.create_table(
        "medication_records",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "medication_id",
            sa.Integer(),
            sa.ForeignKey("medications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("taken_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('taken', 'missed', 'skipped')",
            name="ck_medication_records_status",
        ),
        sa.UniqueConstraint(
            "medication_id", "scheduled_at", name="uq_medication_record_schedule"
        ),
    )
    op.create_index(
        "idx_records_senior_time",
        "medication_records",
        ["senior_id", "scheduled_at"],
    )
    op.create_table(
        "check_ins",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "status IN ('safe', 'need_help', 'no_response')",
            name="ck_check_ins_status",
        ),
    )
    op.create_index(
        "idx_check_ins_senior_time", "check_ins", ["senior_id", "checked_at"]
    )
    op.create_table(
        "alerts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("alert_type", sa.String(length=30), nullable=False),
        sa.Column("severity", sa.String(length=20), nullable=False),
        sa.Column("title", sa.String(length=100), nullable=False),
        sa.Column("message", sa.String(length=500), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="open"),
        sa.Column(
            "handled_by_family_member_id",
            sa.Integer(),
            sa.ForeignKey("family_members.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("handled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "alert_type IN ('medication', 'check_in', 'health', 'fall', 'device')",
            name="ck_alerts_type",
        ),
        sa.CheckConstraint(
            "severity IN ('info', 'warning', 'critical')",
            name="ck_alerts_severity",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'acknowledged', 'resolved')",
            name="ck_alerts_status",
        ),
    )
    op.create_index("idx_alerts_senior_status", "alerts", ["senior_id", "status"])
    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "family_member_id",
            sa.Integer(),
            sa.ForeignKey("family_members.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("sender_role", sa.String(length=20), nullable=False),
        sa.Column("content", sa.String(length=1000), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "sender_role IN ('senior', 'family')", name="ck_messages_sender_role"
        ),
    )
    op.create_index(
        "idx_messages_pair",
        "messages",
        ["senior_id", "family_member_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("idx_messages_pair", table_name="messages")
    op.drop_table("messages")
    op.drop_index("idx_alerts_senior_status", table_name="alerts")
    op.drop_table("alerts")
    op.drop_index("idx_check_ins_senior_time", table_name="check_ins")
    op.drop_table("check_ins")
    op.drop_index("idx_records_senior_time", table_name="medication_records")
    op.drop_table("medication_records")
    op.drop_index("idx_medications_senior", table_name="medications")
    op.drop_table("medications")
    op.drop_table("senior_family_links")
    op.drop_table("family_members")
    op.drop_table("seniors")
