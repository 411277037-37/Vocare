"""新增長者與家屬登入帳號

Revision ID: 20260807_0002
Revises: 20260807_0001
Create Date: 2026-08-07
"""

from typing import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "20260807_0002"
down_revision: str | None = "20260807_0001"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_accounts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column(
            "senior_id",
            sa.Integer(),
            sa.ForeignKey("seniors.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "family_member_id",
            sa.Integer(),
            sa.ForeignKey("family_members.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "role IN ('senior', 'family')", name="ck_user_accounts_role"
        ),
        sa.CheckConstraint(
            "(role = 'senior' AND senior_id IS NOT NULL AND family_member_id IS NULL) "
            "OR (role = 'family' AND family_member_id IS NOT NULL AND senior_id IS NULL)",
            name="ck_user_accounts_profile_for_role",
        ),
        sa.UniqueConstraint("email", name="uq_user_accounts_email"),
        sa.UniqueConstraint("senior_id", name="uq_user_accounts_senior_id"),
        sa.UniqueConstraint(
            "family_member_id", name="uq_user_accounts_family_member_id"
        ),
    )


def downgrade() -> None:
    op.drop_table("user_accounts")
