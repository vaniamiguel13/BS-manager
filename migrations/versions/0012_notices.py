"""Notifications, choices of each person and saved filters.

Revision ID: 0012_notices
Revises: 0011_time
"""
import sqlalchemy as sa
from alembic import op

revision = '0012_notices'
down_revision = '0011_time'
branch_labels = depends_on = None

TABLES = ('saved_filter', 'user_preference', 'notification')


def _person(**options):
    return sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=False, **options)


def upgrade():
    # The last day on which the dates of this person were looked at. Added in place: see 0011_time.
    op.execute('ALTER TABLE "user" ADD COLUMN notified_on DATE')
    op.create_table('notification',
        sa.Column('id', sa.Integer(), primary_key=True), _person(), sa.Column('kind', sa.String(20), nullable=False), sa.Column('key', sa.String(80), nullable=False),
        sa.Column('text', sa.String(200), nullable=False), sa.Column('values', sa.JSON(), nullable=False), sa.Column('endpoint', sa.String(60), nullable=False),
        sa.Column('place', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False), sa.Column('read_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('user_id', 'key', name='uq_notification'),
        sa.CheckConstraint("kind IN ('decidir','decisao','tarefa','mencao','evento','prazo')", name='ck_notification_kind'))
    op.create_index('ix_notification_unread', 'notification', ['user_id', 'read_at'])
    op.create_table('user_preference', _person(primary_key=True), sa.Column('name', sa.String(40), primary_key=True), sa.Column('value', sa.JSON(), nullable=False))
    op.create_table('saved_filter',
        sa.Column('id', sa.Integer(), primary_key=True), _person(), sa.Column('page', sa.String(60), nullable=False), sa.Column('name', sa.String(60), nullable=False),
        sa.Column('filters', sa.String(500), nullable=False), sa.UniqueConstraint('user_id', 'page', 'name', name='uq_saved_filter'))


def downgrade():
    connection = op.get_bind()
    # Notifications are written again from the records they are about. What people chose is not.
    for table in ('saved_filter', 'user_preference'):
        if connection.execute(sa.text(f'SELECT count(*) FROM {table}')).scalar():
            raise RuntimeError(f'Records exist in {table}; use a verified backup instead of downgrading.')
    for table in TABLES:
        op.drop_table(table)
    op.execute('ALTER TABLE "user" DROP COLUMN notified_on')
