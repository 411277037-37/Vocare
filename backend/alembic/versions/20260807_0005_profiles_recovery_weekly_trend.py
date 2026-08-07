"""新增密碼重設 Token 並擴充七日趨勢存取紀錄

Revision ID: 20260807_0005
Revises: 20260807_0004
Create Date: 2026-08-07
"""

from typing import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260807_0005"
down_revision: str | None = "20260807_0004"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "password_reset_tokens",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("user_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "idx_password_reset_tokens_account",
        "password_reset_tokens",
        ["account_id", "created_at"],
    )
    op.create_index(
        "idx_password_reset_tokens_hash",
        "password_reset_tokens",
        ["token_hash"],
        unique=True,
    )

    op.drop_constraint(
        "ck_access_logs_resource_type", "data_access_logs", type_="check"
    )
    op.create_check_constraint(
        "ck_access_logs_resource_type",
        "data_access_logs",
        "resource_type IN ('daily_summary', 'medications', "
        "'medication_records', 'life_statuses', 'check_ins', 'weekly_trend')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_access_logs_resource_type", "data_access_logs", type_="check"
    )
    op.create_check_constraint(
        "ck_access_logs_resource_type",
        "data_access_logs",
        "resource_type IN ('daily_summary', 'medications', "
        "'medication_records', 'life_statuses', 'check_ins')",
    )
    op.drop_index(
        "idx_password_reset_tokens_hash", table_name="password_reset_tokens"
    )
    op.drop_index(
        "idx_password_reset_tokens_account", table_name="password_reset_tokens"
    )
    op.drop_table("password_reset_tokens")
