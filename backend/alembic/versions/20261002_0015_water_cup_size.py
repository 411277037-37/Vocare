"""Persist cup size and identify owner quick-water records in existing life history."""
from alembic import op
import sqlalchemy as sa

revision = "20261002_0015"
down_revision = "20261001_0014"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("senior_settings", sa.Column("water_cup_ml", sa.Integer(), nullable=False, server_default="200"))
    op.create_check_constraint("ck_senior_settings_water_cup", "senior_settings", "water_cup_ml IN (150, 200, 240, 250, 300)")
    op.add_column("life_statuses", sa.Column("quick_event_id", sa.String(36), nullable=True))
    op.create_unique_constraint("uq_life_quick_event", "life_statuses", ["senior_id", "quick_event_id"])


def downgrade():
    op.drop_constraint("uq_life_quick_event", "life_statuses", type_="unique")
    op.drop_column("life_statuses", "quick_event_id")
    op.drop_constraint("ck_senior_settings_water_cup", "senior_settings", type_="check")
    op.drop_column("senior_settings", "water_cup_ml")
