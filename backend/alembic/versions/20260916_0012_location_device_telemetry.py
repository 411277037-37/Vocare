"""Location and device records using existing senior ownership and read grants.

Revision ID: 20260916_0012
Revises: 20260913_0011
"""
from alembic import op
import sqlalchemy as sa

revision = "20260916_0012"
down_revision = "20260913_0011"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "location_records",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("accuracy_m", sa.Float(), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("client_event_id", sa.Uuid(), nullable=False),
        sa.UniqueConstraint("senior_id", "client_event_id", name="uq_location_senior_event"),
        sa.CheckConstraint("latitude BETWEEN -90 AND 90", name="ck_location_latitude"),
        sa.CheckConstraint("longitude BETWEEN -180 AND 180", name="ck_location_longitude"),
        sa.CheckConstraint("accuracy_m > 0 AND accuracy_m <= 10000", name="ck_location_accuracy"),
        sa.CheckConstraint("source IN ('gps', 'network', 'manual', 'unknown')", name="ck_location_source"),
    )
    op.create_index("idx_location_senior_captured", "location_records", ["senior_id", "captured_at", "id"])
    op.create_table(
        "device_status_records",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("senior_id", sa.Integer(), sa.ForeignKey("seniors.id", ondelete="CASCADE"), nullable=False),
        sa.Column("battery_percent", sa.Integer(), nullable=False),
        sa.Column("is_charging", sa.Boolean(), nullable=False),
        sa.Column("network_type", sa.String(20), nullable=False),
        sa.Column("app_version", sa.String(64), nullable=False),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("client_event_id", sa.Uuid(), nullable=False),
        sa.UniqueConstraint("senior_id", "client_event_id", name="uq_device_senior_event"),
        sa.CheckConstraint("battery_percent BETWEEN 0 AND 100", name="ck_device_battery"),
        sa.CheckConstraint("network_type IN ('wifi', 'cellular', 'offline', 'unknown')", name="ck_device_network"),
    )
    op.create_index("idx_device_senior_captured", "device_status_records", ["senior_id", "captured_at", "id"])


def downgrade():
    op.drop_table("device_status_records")
    op.drop_table("location_records")
