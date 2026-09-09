"""Expand family permissions and access audit details.

Revision ID: 20260908_0008
Revises: 20260908_0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "20260908_0008"
down_revision: str | None = "20260908_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for column_name, default in (
        ("can_view_schedule", "true"),
        ("can_view_life_status", "true"),
        ("can_view_safety_status", "true"),
        ("can_view_daily_summary", "true"),
        ("can_use_messages", "true"),
        ("can_view_device", "true"),
        ("can_view_location", "false"),
    ):
        op.add_column(
            "senior_family_links",
            sa.Column(
                column_name,
                sa.Boolean(),
                nullable=False,
                server_default=default,
            ),
        )
    op.add_column(
        "senior_family_links",
        sa.Column("updated_by_account_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "senior_family_links",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_foreign_key(
        "fk_family_links_updated_by_account",
        "senior_family_links",
        "user_accounts",
        ["updated_by_account_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.drop_constraint(
        "ck_access_logs_resource_type", "data_access_logs", type_="check"
    )
    op.create_check_constraint(
        "ck_access_logs_resource_type",
        "data_access_logs",
        "resource_type IN ('daily_summary', 'medications', 'medication_records', "
        "'life_statuses', 'check_ins', 'weekly_trend', 'reminders', "
        "'reminder_notifications', 'alerts', 'messages', 'device', 'location', "
        "'permissions')",
    )
    op.add_column(
        "data_access_logs",
        sa.Column("action", sa.String(length=20), nullable=False, server_default="view"),
    )
    op.add_column(
        "data_access_logs",
        sa.Column("result", sa.String(length=20), nullable=False, server_default="allowed"),
    )
    op.add_column(
        "data_access_logs",
        sa.Column("resource_identifier", sa.String(length=200), nullable=True),
    )
    op.add_column(
        "data_access_logs",
        sa.Column("before_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "data_access_logs",
        sa.Column("after_value", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.create_check_constraint(
        "ck_access_logs_action",
        "data_access_logs",
        "action IN ('view', 'update', 'export')",
    )
    op.create_check_constraint(
        "ck_access_logs_result",
        "data_access_logs",
        "result IN ('allowed', 'denied')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_access_logs_result", "data_access_logs", type_="check")
    op.drop_constraint("ck_access_logs_action", "data_access_logs", type_="check")
    for column_name in (
        "after_value",
        "before_value",
        "resource_identifier",
        "result",
        "action",
    ):
        op.drop_column("data_access_logs", column_name)
    op.drop_constraint(
        "ck_access_logs_resource_type", "data_access_logs", type_="check"
    )
    op.create_check_constraint(
        "ck_access_logs_resource_type",
        "data_access_logs",
        "resource_type IN ('daily_summary', 'medications', 'medication_records', "
        "'life_statuses', 'check_ins', 'weekly_trend')",
    )

    op.drop_constraint(
        "fk_family_links_updated_by_account",
        "senior_family_links",
        type_="foreignkey",
    )
    for column_name in (
        "updated_at",
        "updated_by_account_id",
        "can_view_location",
        "can_view_device",
        "can_use_messages",
        "can_view_daily_summary",
        "can_view_safety_status",
        "can_view_life_status",
        "can_view_schedule",
    ):
        op.drop_column("senior_family_links", column_name)
