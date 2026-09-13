"""Reuse action tokens and preserve pre-verification accounts.

Revision ID: 20260913_0011
Revises: 20260913_0010
"""
from alembic import op
import sqlalchemy as sa

revision = "20260913_0011"
down_revision = "20260913_0010"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("user_accounts", sa.Column("email_verification_required", sa.Boolean(), nullable=False, server_default="false"))
    op.alter_column("user_accounts", "email_verification_required", server_default="true")
    op.add_column("password_reset_tokens", sa.Column("purpose", sa.String(20), nullable=False, server_default="reset_password"))
    op.create_check_constraint("ck_account_token_purpose", "password_reset_tokens", "purpose IN ('verify_email', 'reset_password')")


def downgrade():
    op.execute("UPDATE password_reset_tokens SET used_at = CURRENT_TIMESTAMP WHERE purpose = 'verify_email' AND used_at IS NULL")
    op.drop_constraint("ck_account_token_purpose", "password_reset_tokens", type_="check")
    op.drop_column("password_reset_tokens", "purpose")
    op.drop_column("user_accounts", "email_verification_required")
