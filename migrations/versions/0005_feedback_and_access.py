"""Feedback sent from the app and access by business area.

Revision ID: 0005_feedback
Revises: 0004_requests
"""
import sqlalchemy as sa
from alembic import op

revision = '0005_feedback'
down_revision = '0004_requests'
branch_labels = depends_on = None


def upgrade():
    op.create_table('area_access',
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id'), primary_key=True),
        sa.Column('area', sa.String(20), primary_key=True),
        sa.Column('level', sa.String(10), nullable=False),
        sa.CheckConstraint("area IN ('comercial','financas','pessoas')", name='ck_area_access_area'),
        sa.CheckConstraint("level IN ('ver','editar')", name='ck_area_access_level'))
    op.create_table('feedback',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=False),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('body', sa.String(2000), nullable=False),
        sa.Column('page', sa.String(500), nullable=False),
        sa.Column('browser', sa.String(255), nullable=False),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('reply', sa.String(1000), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('reviewer_id', sa.Integer(), sa.ForeignKey('user.id')),
        sa.Column('reviewed_at', sa.DateTime(timezone=True)),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.CheckConstraint("kind IN ('problema','ideia')", name='ck_feedback_kind'),
        sa.CheckConstraint("status IN ('novo','planeado','feito','recusado')", name='ck_feedback_status'))
    op.create_index('ix_feedback_user_id', 'feedback', ['user_id'])
    op.create_index('ix_feedback_status', 'feedback', ['status'])


def downgrade():
    connection = op.get_bind()
    for table in ('feedback', 'area_access'):
        if connection.execute(sa.text(f'SELECT count(*) FROM {table}')).scalar():
            raise RuntimeError(f'Records exist in {table}; use a verified backup instead of downgrading.')
    op.drop_table('feedback')
    op.drop_table('area_access')
