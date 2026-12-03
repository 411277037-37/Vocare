"""Add message provenance, timing and per-participant consent."""
from alembic import op
import sqlalchemy as sa

revision = "20261130_0024"
down_revision = "20261130_0025"
branch_labels = None
depends_on = None


def upgrade():
    for column in (
        sa.Column("source", sa.String(20), nullable=False, server_default="unknown"),
        sa.Column("reply_to_message_id", sa.Integer()),
        sa.Column("input_started_at", sa.DateTime(timezone=True)),
        sa.Column("input_duration_ms", sa.Integer()),
        sa.Column("input_method", sa.String(20), nullable=False, server_default="unknown"),
    ):
        op.add_column("messages", column)
    with op.batch_alter_table("messages") as table:
        table.create_unique_constraint("uq_messages_id_pair", ["id", "senior_id", "family_member_id"])
        table.create_foreign_key("fk_messages_reply_pair", "messages",
                                 ["reply_to_message_id", "senior_id", "family_member_id"],
                                 ["id", "senior_id", "family_member_id"])
        table.create_check_constraint("ck_messages_source", "source IN ('unknown','human','template','ai_assisted','ai_generated')")
        table.create_check_constraint("ck_messages_input_method", "input_method IN ('keyboard','paste','voice','mixed','unknown')")
        table.create_check_constraint("ck_messages_input_duration", "input_duration_ms BETWEEN 0 AND 3600000")

    op.create_table(
        "message_data_consents",
        sa.Column("senior_id", sa.Integer(), primary_key=True),
        sa.Column("family_member_id", sa.Integer(), primary_key=True),
        sa.Column("participant_role", sa.String(20), primary_key=True),
        sa.Column("history_retrieval", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("personalization_analysis", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("input_timing", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("timing_since", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["senior_id", "family_member_id"],
                                ["senior_family_links.senior_id", "senior_family_links.family_member_id"],
                                name="fk_message_data_consents_pair", ondelete="CASCADE"),
        sa.CheckConstraint("participant_role IN ('senior','family')", name="ck_message_data_consents_role"),
    )


def downgrade():
    op.drop_table("message_data_consents")
    with op.batch_alter_table("messages") as table:
        table.drop_constraint("fk_messages_reply_pair", type_="foreignkey")
        table.drop_constraint("uq_messages_id_pair", type_="unique")
        for name in ("ck_messages_source", "ck_messages_input_method", "ck_messages_input_duration"):
            table.drop_constraint(name, type_="check")
        for name in ("source", "reply_to_message_id", "input_started_at", "input_duration_ms", "input_method"):
            table.drop_column(name)
