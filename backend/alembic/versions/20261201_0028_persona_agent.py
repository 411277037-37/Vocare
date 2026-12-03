"""Persist opt-in D3 review decisions and segmented delivery outbox."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from alembic import op

revision = "20261201_0028"
down_revision = "20261130_0027"
branch_labels = depends_on = None


def upgrade():
    col = sa.Column
    ts = sa.DateTime(timezone=True)
    op.create_table("persona_agent_states",
        col("senior_id",sa.Integer,primary_key=True), col("family_member_id",sa.Integer,primary_key=True),
        col("status",sa.String(24),nullable=False),col("interaction",JSONB,nullable=False),
        col("interaction_version",sa.Integer,nullable=False),col("profile_version",sa.Integer,nullable=False),
        col("profile_analyzed_at",ts,nullable=False),
        sa.ForeignKeyConstraint(["senior_id","family_member_id"],["senior_family_links.senior_id","senior_family_links.family_member_id"],ondelete="CASCADE"))
    op.create_table("persona_agent_decisions",
        col("id",sa.Uuid,primary_key=True),col("senior_id",sa.Integer,nullable=False),col("family_member_id",sa.Integer,nullable=False),
        col("message_id",sa.Integer,nullable=False),col("due_at",ts,nullable=False),col("status",sa.String(24),nullable=False),
        col("revision",sa.Integer,nullable=False),col("metadata_snapshot",JSONB,nullable=False),col("messages",JSONB),
        col("digest",sa.String(64)),col("approved_digest",sa.String(64)),col("approved_revision",sa.Integer),
        col("approved_at",ts),col("approver_account_id",sa.Integer,sa.ForeignKey("user_accounts.id",ondelete="SET NULL")),
        sa.ForeignKeyConstraint(["senior_id","family_member_id"],["persona_agent_states.senior_id","persona_agent_states.family_member_id"],ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["message_id","senior_id","family_member_id"],["messages.id","messages.senior_id","messages.family_member_id"],ondelete="CASCADE"),
        sa.UniqueConstraint("senior_id","family_member_id","message_id",name="uq_persona_agent_trigger"))
    op.create_table("persona_agent_segments",
        col("id",sa.Uuid,primary_key=True),col("decision_id",sa.Uuid,sa.ForeignKey("persona_agent_decisions.id",ondelete="CASCADE"),nullable=False),
        col("position",sa.Integer,nullable=False),col("lease_until",ts),col("lease_id",sa.Uuid),
        col("provider_receipt",sa.String(128),unique=True),col("delivered_at",ts),
        sa.UniqueConstraint("decision_id","position",name="uq_persona_agent_segment"))
    op.create_table("persona_agent_feedback",
        col("id",sa.Uuid,primary_key=True),col("decision_id",sa.Uuid,sa.ForeignKey("persona_agent_decisions.id",ondelete="CASCADE"),nullable=False,unique=True),
        col("actor_account_id",sa.Integer,sa.ForeignKey("user_accounts.id",ondelete="SET NULL")),
        col("outcome",sa.String(24),nullable=False),col("created_at",ts,nullable=False))
    op.execute("""
    CREATE FUNCTION purge_persona_agent_pair() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      DELETE FROM persona_agent_states WHERE senior_id=OLD.senior_id AND family_member_id=OLD.family_member_id;
      RETURN NULL;
    END $$;
    CREATE TRIGGER persona_agent_consent_disabled AFTER UPDATE ON message_data_consents
    FOR EACH ROW WHEN ((OLD.history_retrieval AND NOT NEW.history_retrieval)
      OR (OLD.personalization_analysis AND NOT NEW.personalization_analysis)
      OR (OLD.reply_preview AND NOT NEW.reply_preview) OR (OLD.input_timing AND NOT NEW.input_timing))
    EXECUTE FUNCTION purge_persona_agent_pair();
    CREATE TRIGGER persona_agent_consent_deleted AFTER DELETE ON message_data_consents
    FOR EACH ROW EXECUTE FUNCTION purge_persona_agent_pair();
    CREATE TRIGGER persona_agent_messages_disabled AFTER UPDATE ON senior_family_links
    FOR EACH ROW WHEN (OLD.can_use_messages AND NOT NEW.can_use_messages)
    EXECUTE FUNCTION purge_persona_agent_pair();
    """)


def downgrade():
    op.execute("DROP TRIGGER persona_agent_messages_disabled ON senior_family_links")
    op.execute("DROP TRIGGER persona_agent_consent_deleted ON message_data_consents")
    op.execute("DROP TRIGGER persona_agent_consent_disabled ON message_data_consents")
    op.execute("DROP FUNCTION purge_persona_agent_pair()")
    for table in ("feedback","segments","decisions","states"):
        op.drop_table("persona_agent_"+table)
