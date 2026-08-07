"""新增帳號工作階段、家屬邀請、長者設定與資料存取紀錄

Revision ID: 20260807_0004
Revises: 20260807_0003
Create Date: 2026-08-07
"""

from typing import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260807_0004"
down_revision: str | None = "20260807_0003"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "account_id",
            sa.Integer(),
            sa.ForeignKey("user_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("refresh_token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("idx_auth_sessions_account", "auth_sessions", ["account_id"])
    op.create_index(
        "idx_auth_sessions_refresh_hash",
        "auth_sessions",
        ["refresh_token_hash"],
        unique=True,
    )

    op.create_table(
        "senior_settings",
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "interface_language",
            sa.String(length=20),
            nullable=False,
            server_default="zh-TW",
        ),
        sa.Column(
            "timezone",
            sa.String(length=50),
            nullable=False,
            server_default="Asia/Taipei",
        ),
        sa.Column(
            "font_scale",
            sa.Numeric(precision=3, scale=2),
            nullable=False,
            server_default="1.00",
        ),
        sa.Column(
            "voice_playback_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "microphone_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "camera_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("do_not_disturb_start", sa.Time(), nullable=True),
        sa.Column("do_not_disturb_end", sa.Time(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "font_scale BETWEEN 0.8 AND 2.0",
            name="ck_senior_settings_font_scale",
        ),
        sa.CheckConstraint(
            "(do_not_disturb_start IS NULL AND do_not_disturb_end IS NULL) OR "
            "(do_not_disturb_start IS NOT NULL AND do_not_disturb_end IS NOT NULL)",
            name="ck_senior_settings_dnd_pair",
        ),
    )
    op.execute(
        sa.text(
            "INSERT INTO senior_settings (senior_id, interface_language) "
            "SELECT id, preferred_language FROM seniors"
        )
    )

    op.create_table(
        "family_invitations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "can_view_health",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "can_receive_alerts",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("use_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("use_count >= 0", name="ck_family_invitations_use_count"),
    )
    op.create_index(
        "idx_family_invitations_senior",
        "family_invitations",
        ["senior_id", "created_at"],
    )
    op.create_index(
        "idx_family_invitations_code_hash",
        "family_invitations",
        ["code_hash"],
        unique=True,
    )

    op.create_table(
        "data_access_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "actor_account_id",
            sa.Integer(),
            sa.ForeignKey("user_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("actor_role", sa.String(length=20), nullable=False),
        sa.Column("resource_type", sa.String(length=40), nullable=False),
        sa.Column(
            "accessed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "actor_role IN ('senior', 'family')", name="ck_access_logs_role"
        ),
        sa.CheckConstraint(
            "resource_type IN ('daily_summary', 'medications', "
            "'medication_records', 'life_statuses', 'check_ins')",
            name="ck_access_logs_resource_type",
        ),
    )
    op.create_index(
        "idx_access_logs_senior_time",
        "data_access_logs",
        ["senior_id", "accessed_at"],
    )


def downgrade() -> None:
    op.drop_index("idx_access_logs_senior_time", table_name="data_access_logs")
    op.drop_table("data_access_logs")
    op.drop_index(
        "idx_family_invitations_code_hash", table_name="family_invitations"
    )
    op.drop_index("idx_family_invitations_senior", table_name="family_invitations")
    op.drop_table("family_invitations")
    op.drop_table("senior_settings")
    op.drop_index("idx_auth_sessions_refresh_hash", table_name="auth_sessions")
    op.drop_index("idx_auth_sessions_account", table_name="auth_sessions")
    op.drop_table("auth_sessions")
