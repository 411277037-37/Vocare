"""Harden existing accounts, refresh sessions, and invitations.

Revision ID: 20260913_0010
Revises: 20260911_0009
"""
from alembic import op
import sqlalchemy as sa

revision = "20260913_0010"
down_revision = "20260911_0009"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user_accounts", sa.Column("email_verified", sa.Boolean(), nullable=False, server_default="false"))
    op.add_column("user_accounts", sa.Column("failed_login_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("user_accounts", sa.Column("login_failure_window_started_at", sa.DateTime(timezone=True)))
    op.add_column("user_accounts", sa.Column("locked_until", sa.DateTime(timezone=True)))
    for name in ["password_changed_at", "updated_at"]:
        op.add_column("user_accounts", sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    # Existing emails were already normalized by the service. An expression
    # index also protects against differently-cased concurrent/raw inserts.
    op.create_index("uq_user_email_normalized", "user_accounts", [sa.text("lower(btrim(email))")], unique=True)
    op.add_column("auth_sessions", sa.Column("is_demo", sa.Boolean(), nullable=False, server_default="false"))
    op.create_table("used_refresh_tokens",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("auth_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.create_index("ix_used_refresh_tokens_session_id", "used_refresh_tokens", ["session_id"])
    op.create_table("auth_attempt_buckets",
        sa.Column("key_hash", sa.String(64), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("locked_until", sa.DateTime(timezone=True)))
    op.add_column("family_invitations", sa.Column("created_by_account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", name="fk_invitation_creator", ondelete="SET NULL")))
    op.add_column("family_invitations", sa.Column("used_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE family_invitations SET created_by_account_id = user_accounts.id FROM user_accounts WHERE user_accounts.senior_id = family_invitations.senior_id")
    op.execute("UPDATE family_invitations SET used_at = created_at WHERE use_count > 0")


def downgrade():
    op.drop_column("family_invitations", "used_at")
    op.drop_column("family_invitations", "created_by_account_id")
    op.drop_table("auth_attempt_buckets")
    op.drop_table("used_refresh_tokens")
    op.drop_column("auth_sessions", "is_demo")
    op.drop_index("uq_user_email_normalized", "user_accounts")
    for name in ["updated_at", "password_changed_at", "locked_until", "login_failure_window_started_at", "failed_login_count", "email_verified"]:
        op.drop_column("user_accounts", name)
