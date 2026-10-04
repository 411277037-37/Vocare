"""Optional emergency rank on the existing family link, without changing permissions."""
from alembic import op
import sqlalchemy as sa

revision = "20261004_0016"
down_revision = "20261002_0015"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("senior_family_links", sa.Column("emergency_priority", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_family_emergency_priority", "senior_family_links", "emergency_priority IN (1, 2)")
    op.create_unique_constraint("uq_family_emergency_priority", "senior_family_links", ["senior_id", "emergency_priority"])


def downgrade():
    op.drop_constraint("uq_family_emergency_priority", "senior_family_links", type_="unique")
    op.drop_constraint("ck_family_emergency_priority", "senior_family_links", type_="check")
    op.drop_column("senior_family_links", "emergency_priority")
