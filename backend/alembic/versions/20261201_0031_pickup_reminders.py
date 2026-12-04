"""Schedule confirmed pickup batches through existing reminders."""
from alembic import op
import sqlalchemy as sa

revision = "20261201_0031"
down_revision = "20261201_0030"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("reminders", sa.Column("pickup_batch_id", sa.Uuid()))
    op.create_foreign_key("fk_reminders_pickup_batch", "reminders", "prescription_pickup_batches",
                          ["pickup_batch_id"], ["id"], ondelete="CASCADE")
    op.create_check_constraint("ck_reminders_pickup_no_series", "reminders",
                               "pickup_batch_id IS NULL OR series_id IS NULL")
    op.create_index("idx_reminders_pickup_batch", "reminders", ["pickup_batch_id", "id"],
                    postgresql_where=sa.text("pickup_batch_id IS NOT NULL"))
    op.create_index("uq_reminders_active_pickup_batch", "reminders", ["pickup_batch_id"], unique=True,
                    postgresql_where=sa.text("pickup_batch_id IS NOT NULL AND status IN ('pending', 'snoozed')"))
    op.execute("""
    CREATE FUNCTION cancel_revoked_pickup_reminders() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      WITH revoked AS (
        UPDATE reminders r SET status='cancelled', snoozed_until=NULL, updated_at=clock_timestamp()
        FROM prescription_pickup_batches b, prescriptions p, user_accounts u
        WHERE r.pickup_batch_id=b.id AND b.prescription_id=p.id AND p.created_by=u.id
          AND p.senior_id=OLD.senior_id AND u.family_member_id=OLD.family_member_id AND u.role='family'
          AND r.status IN ('pending','snoozed')
        RETURNING r.id
      )
      UPDATE reminder_notifications n SET action='skipped', action_at=clock_timestamp(), snoozed_until=NULL
      FROM revoked WHERE n.reminder_id=revoked.id AND n.action='notified';
      RETURN NULL;
    END $$;
    CREATE TRIGGER pickup_reminders_health_revoked AFTER UPDATE OF can_view_health ON senior_family_links
    FOR EACH ROW WHEN (OLD.can_view_health AND NOT NEW.can_view_health)
    EXECUTE FUNCTION cancel_revoked_pickup_reminders();
    CREATE TRIGGER pickup_reminders_link_deleted AFTER DELETE ON senior_family_links
    FOR EACH ROW EXECUTE FUNCTION cancel_revoked_pickup_reminders();
    """)


def downgrade():
    op.execute("DROP TRIGGER pickup_reminders_link_deleted ON senior_family_links")
    op.execute("DROP TRIGGER pickup_reminders_health_revoked ON senior_family_links")
    op.execute("DROP FUNCTION cancel_revoked_pickup_reminders()")
    # The linked notification history cascades. Generic reminders stay intact.
    op.execute("DELETE FROM reminders WHERE pickup_batch_id IS NOT NULL")
    op.drop_index("uq_reminders_active_pickup_batch", table_name="reminders")
    op.drop_index("idx_reminders_pickup_batch", table_name="reminders")
    op.drop_constraint("ck_reminders_pickup_no_series", "reminders", type_="check")
    op.drop_constraint("fk_reminders_pickup_batch", "reminders", type_="foreignkey")
    op.drop_column("reminders", "pickup_batch_id")
