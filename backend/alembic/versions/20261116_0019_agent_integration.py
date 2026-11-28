"""PostgreSQL Agent state, request receipts and shared recurring reminders."""
from pathlib import Path
from alembic import op
import sqlalchemy as sa
revision = '20261116_0019'
down_revision = '20261019_0018'
branch_labels = depends_on = None

def upgrade():
    op.create_table('reminder_series',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('senior_id',sa.Integer(),sa.ForeignKey('seniors.id',ondelete='CASCADE'),nullable=False),
        sa.Column('title',sa.String(100),nullable=False),
        sa.Column('recurrence',sa.String(10),nullable=False),
        sa.Column('next_at',sa.DateTime(timezone=True),nullable=False),
        sa.Column('active',sa.Boolean(),nullable=False,server_default=sa.true()),
        sa.CheckConstraint("recurrence IN ('daily','weekly')",name='ck_reminder_series_recurrence'))
    op.add_column('reminders',sa.Column('series_id',sa.Integer(),sa.ForeignKey('reminder_series.id',name='fk_reminder_series',ondelete='SET NULL')))
    op.create_unique_constraint('uq_reminders_series_occurrence','reminders',['series_id','scheduled_at'])
    op.execute('CREATE SCHEMA vocare_agent')
    op.execute('SET LOCAL search_path TO vocare_agent,public')
    schema=(Path(__file__).resolve().parents[2]/'app/agent_schema.sql').read_text()
    for statement in schema.split(';'):
        if statement.strip():op.execute(sa.text(statement))
    op.execute('SET LOCAL search_path TO public')

def downgrade():
    op.execute('DROP SCHEMA vocare_agent CASCADE')
    op.drop_constraint('uq_reminders_series_occurrence','reminders',type_='unique')
    op.drop_constraint('fk_reminder_series','reminders',type_='foreignkey')
    op.drop_column('reminders','series_id')
    op.drop_table('reminder_series')
