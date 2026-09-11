"""Add normalized contacts and provider-free Demo call records.

Revision ID: 20260911_0009
Revises: 20260908_0008
"""
import sqlalchemy as sa
from alembic import op

revision = "20260911_0009"
down_revision = "20260908_0008"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "senior_contacts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("family_account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", ondelete="SET NULL")),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("relationship", sa.String(30), nullable=False),
        sa.Column("phone", sa.String(16), nullable=False),
        sa.Column("initials", sa.String(4), nullable=False),
        sa.Column("is_favorite", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("display_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("is_emergency_contact", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("created_by_account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("display_order >= 0", name="ck_contacts_order"),
    )
    op.create_index("uq_active_senior_contact", "senior_contacts", ["senior_id", "name", "relationship", "phone"], unique=True, postgresql_where=sa.text("is_active"))
    op.create_table(
        "call_records",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("contact_id", sa.Integer(), sa.ForeignKey("senior_contacts.id", ondelete="RESTRICT")),
        sa.Column("system_target", sa.String(10)),
        sa.Column("initiated_by_account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="initiated"),
        sa.Column("name_snapshot", sa.String(80), nullable=False),
        sa.Column("relationship_snapshot", sa.String(30), nullable=False),
        sa.Column("idempotency_key", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("ringing_at", sa.DateTime(timezone=True)),
        sa.Column("connected_at", sa.DateTime(timezone=True)),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("duration_seconds", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_demo", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("failure_code", sa.String(40)),
        sa.Column("provider_reference", sa.String(120)),
        sa.UniqueConstraint("initiated_by_account_id", "idempotency_key", name="uq_call_idempotency"),
        sa.CheckConstraint("(contact_id IS NOT NULL AND system_target IS NULL) OR (contact_id IS NULL AND system_target = '119')", name="ck_calls_target"),
        sa.CheckConstraint("source IN ('button', 'voice', 'emergency')", name="ck_calls_source"),
        sa.CheckConstraint("status IN ('initiated', 'ringing', 'connected', 'ended', 'cancelled', 'failed')", name="ck_calls_status"),
        sa.CheckConstraint("duration_seconds >= 0", name="ck_calls_duration"),
        sa.CheckConstraint("is_demo = true", name="ck_calls_demo_only"),
    )
    op.create_index("idx_calls_senior_time", "call_records", ["senior_id", "created_at", "id"])


def downgrade():
    op.drop_table("call_records")
    op.drop_table("senior_contacts")
