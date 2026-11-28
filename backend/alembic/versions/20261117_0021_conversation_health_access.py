"""Family views of health noted in conversations with VoCare are recorded in the access log.

Revision ID: 20261117_0021
Revises: 20261117_0020
"""
from alembic import op

revision = "20261117_0021"
down_revision = "20261117_0020"
branch_labels = None
depends_on = None

_BEFORE = (
    "resource_type IN ('daily_summary', 'medications', 'medication_records', "
    "'life_statuses', 'check_ins', 'weekly_trend', 'reminders', "
    "'reminder_notifications', 'alerts', 'messages', 'device', 'location', "
    "'permissions')"
)
_AFTER = _BEFORE[:-1] + ", 'conversation_health')"


def upgrade():
    op.drop_constraint("ck_access_logs_resource_type", "data_access_logs", type_="check")
    op.create_check_constraint("ck_access_logs_resource_type", "data_access_logs", _AFTER)


def downgrade():
    op.execute("DELETE FROM data_access_logs WHERE resource_type = 'conversation_health'")
    op.drop_constraint("ck_access_logs_resource_type", "data_access_logs", type_="check")
    op.create_check_constraint("ck_access_logs_resource_type", "data_access_logs", _BEFORE)
