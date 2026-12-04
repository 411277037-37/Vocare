"""Persist authorized conversation statistics without modifying message history."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261130_cp025"
down_revision = "20261130_0024"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("message_data_consents", sa.Column(
        "unknown_supplement", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "conversation_profiles",
        sa.Column("senior_id", sa.Integer(), primary_key=True),
        sa.Column("family_member_id", sa.Integer(), primary_key=True),
        sa.Column("language_profile", JSONB, nullable=False),
        sa.Column("behavior_profile", JSONB, nullable=False),
        sa.Column("sample_count", sa.Integer(), nullable=False),
        sa.Column("confidence_level", sa.String(20), nullable=False),
        sa.Column("profile_version", sa.Integer(), nullable=False),
        sa.Column("analyzed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["senior_id", "family_member_id"],
                                ["senior_family_links.senior_id", "senior_family_links.family_member_id"],
                                ondelete="CASCADE", name="fk_conversation_profiles_pair"),
        sa.CheckConstraint("confidence_level IN ('insufficient_data','low','medium')",
                           name="ck_conversation_profiles_confidence"),
    )


def downgrade():
    op.drop_table("conversation_profiles")
    op.drop_column("message_data_consents", "unknown_supplement")
