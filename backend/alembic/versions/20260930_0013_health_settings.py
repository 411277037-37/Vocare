"""Optional owner health measurements in existing settings."""
from alembic import op
import sqlalchemy as sa

revision = "20260930_0013"
down_revision = "20260916_0012"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("senior_settings", sa.Column("height_cm", sa.Float(), nullable=True))
    op.add_column("senior_settings", sa.Column("weight_kg", sa.Float(), nullable=True))
    op.create_check_constraint("ck_senior_settings_height", "senior_settings", "height_cm BETWEEN 50 AND 250")
    op.create_check_constraint("ck_senior_settings_weight", "senior_settings", "weight_kg BETWEEN 10 AND 400")


def downgrade():
    op.drop_constraint("ck_senior_settings_weight", "senior_settings", type_="check")
    op.drop_constraint("ck_senior_settings_height", "senior_settings", type_="check")
    op.drop_column("senior_settings", "weight_kg")
    op.drop_column("senior_settings", "height_cm")
