"""Apple 健康 (device health) connections, hashed pairing tokens and sync credentials, measurements and sync logs.

Adds a separate family grant (can_view_device_health, off by default) and the device_health access-log resource.

Revision ID: 20261129_0024
Revises: 20261122_0023
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261129_0024"
down_revision = "20261122_0023"
branch_labels = None
depends_on = None

_RESOURCES_BEFORE = (
    "resource_type IN ('daily_summary', 'medications', 'medication_records', "
    "'life_statuses', 'check_ins', 'weekly_trend', 'reminders', "
    "'reminder_notifications', 'alerts', 'messages', 'device', 'location', "
    "'permissions', 'conversation_health')"
)
_RESOURCES_AFTER = _RESOURCES_BEFORE[:-1] + ", 'device_health')"
_METRICS = (
    "steps", "heart_rate", "sleep_analysis", "systolic_blood_pressure", "diastolic_blood_pressure",
    "body_mass", "oxygen_saturation", "resting_heart_rate", "walking_running_distance", "active_energy",
)


def upgrade():
    op.add_column(
        "senior_family_links",
        sa.Column("can_view_device_health", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.drop_constraint("ck_access_logs_resource_type", "data_access_logs", type_="check")
    op.create_check_constraint("ck_access_logs_resource_type", "data_access_logs", _RESOURCES_AFTER)

    op.create_table(
        "health_connections",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("device_name", sa.String(80), nullable=False),
        sa.Column("connection_status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("scopes", postgresql.JSONB(), nullable=False),
        sa.Column("unavailable_metrics", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("confirmed_by_account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", ondelete="SET NULL")),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_synced_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("provider IN ('apple_health')", name="ck_health_connections_provider"),
        sa.CheckConstraint("connection_status IN ('active', 'revoked')", name="ck_health_connections_status"),
    )
    op.create_index("idx_health_connections_senior", "health_connections", ["senior_id", "provider"])
    op.create_index(
        "uq_health_connections_active", "health_connections", ["senior_id", "provider"], unique=True,
        postgresql_where=sa.text("connection_status = 'active'"),
    )

    op.create_table(
        "health_device_credentials",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("connection_id", sa.Integer(), sa.ForeignKey("health_connections.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_index("uq_health_device_credentials_hash", "health_device_credentials", ["token_hash"], unique=True)

    op.create_table(
        "health_pairing_tokens",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(30), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("created_by_account_id", sa.Integer(), sa.ForeignKey("user_accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("connection_id", sa.Integer(), sa.ForeignKey("health_connections.id", ondelete="SET NULL")),
        sa.CheckConstraint("provider IN ('apple_health')", name="ck_health_pairing_provider"),
    )
    op.create_index("uq_health_pairing_tokens_hash", "health_pairing_tokens", ["token_hash"], unique=True)
    op.create_index("idx_health_pairing_tokens_senior", "health_pairing_tokens", ["senior_id", "created_at"])

    op.create_table(
        "health_measurements",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("connection_id", sa.Integer(), sa.ForeignKey("health_connections.id", ondelete="SET NULL")),
        sa.Column("metric_type", sa.String(40), nullable=False),
        sa.Column("value", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit", sa.String(20), nullable=False),
        sa.Column("category", sa.String(20)),
        sa.Column("measured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("measured_end_at", sa.DateTime(timezone=True)),
        sa.Column("source", sa.String(120), nullable=False),
        sa.Column("device", sa.String(120)),
        sa.Column("external_sample_id", sa.String(128)),
        sa.Column("dedupe_key", sa.String(64), nullable=False),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "metric_type IN (" + ", ".join(f"'{name}'" for name in _METRICS) + ")",
            name="ck_health_measurements_metric",
        ),
        sa.CheckConstraint("measured_end_at IS NULL OR measured_end_at >= measured_at", name="ck_health_measurements_interval"),
        sa.UniqueConstraint("senior_id", "dedupe_key", name="uq_health_measurements_dedupe"),
    )
    op.create_index(
        "idx_health_measurements_senior_metric_time", "health_measurements", ["senior_id", "metric_type", "measured_at"],
    )

    op.create_table(
        "health_sync_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("connection_id", sa.Integer(), sa.ForeignKey("health_connections.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sync_status", sa.String(20), nullable=False),
        sa.Column("received_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("imported_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duplicate_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rejected_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.String(500)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("sync_status IN ('success', 'partial', 'failed')", name="ck_health_sync_logs_status"),
    )
    op.create_index("idx_health_sync_logs_connection", "health_sync_logs", ["connection_id", "created_at"])


def downgrade():
    op.drop_index("idx_health_sync_logs_connection", table_name="health_sync_logs")
    op.drop_table("health_sync_logs")
    op.drop_index("idx_health_measurements_senior_metric_time", table_name="health_measurements")
    op.drop_table("health_measurements")
    op.drop_index("idx_health_pairing_tokens_senior", table_name="health_pairing_tokens")
    op.drop_index("uq_health_pairing_tokens_hash", table_name="health_pairing_tokens")
    op.drop_table("health_pairing_tokens")
    op.drop_index("uq_health_device_credentials_hash", table_name="health_device_credentials")
    op.drop_table("health_device_credentials")
    op.drop_index("uq_health_connections_active", table_name="health_connections")
    op.drop_index("idx_health_connections_senior", table_name="health_connections")
    op.drop_table("health_connections")
    op.execute("DELETE FROM data_access_logs WHERE resource_type = 'device_health'")
    op.drop_constraint("ck_access_logs_resource_type", "data_access_logs", type_="check")
    op.create_check_constraint("ck_access_logs_resource_type", "data_access_logs", _RESOURCES_BEFORE)
    op.drop_column("senior_family_links", "can_view_device_health")
