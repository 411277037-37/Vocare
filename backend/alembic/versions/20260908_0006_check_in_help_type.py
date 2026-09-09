"""Add structured help type to check-ins.

Revision ID: 20260908_0006
Revises: 20260807_0005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op


revision: str = "20260908_0006"
down_revision: str | None = "20260807_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("check_ins", sa.Column("help_type", sa.String(length=30)))
    op.create_check_constraint(
        "ck_check_ins_help_type",
        "check_ins",
        "help_type IS NULL OR help_type IN "
        "('discomfort', 'family_assistance', 'emergency')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_check_ins_help_type", "check_ins", type_="check")
    op.drop_column("check_ins", "help_type")
