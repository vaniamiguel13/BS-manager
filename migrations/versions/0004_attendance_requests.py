"""Attendance correction requests; remote work may coincide with an absence.

Revision ID: 0004_requests
Revises: 0003_staff
"""
import sqlalchemy as sa
from alembic import op

revision = '0004_requests'
down_revision = '0003_staff'
branch_labels = depends_on = None

ACTIVE = "status IN ('pendente','aprovado')"


def _forbid_overlaps(same_group):
    """Recreate the SQLite overlap triggers, limited to requests matching same_group."""
    for action in ('INSERT', 'UPDATE'):
        op.execute(f'DROP TRIGGER leave_overlap_{action.lower()}')
        op.execute(f'''CREATE TRIGGER leave_overlap_{action.lower()} BEFORE {action} ON leave_request
           WHEN NEW.{ACTIVE} AND EXISTS (SELECT 1 FROM leave_request r
           WHERE {('r.id != NEW.id' if action == 'UPDATE' else '1=1')} AND r.user_id=NEW.user_id AND {same_group}
           AND r.{ACTIVE} AND r.start_date <= NEW.end_date AND r.end_date >= NEW.start_date)
           BEGIN SELECT RAISE(ABORT,'Leave requests overlap'); END''')


def _exclude(name, condition):
    op.execute(f'''ALTER TABLE leave_request ADD CONSTRAINT {name} EXCLUDE USING gist
      ((int8range(user_id::bigint,user_id::bigint,'[]')) WITH &&,
      (daterange(start_date,end_date,'[]')) WITH &&) WHERE ({condition})''')


def upgrade():
    op.create_table('attendance_request',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=False),
        sa.Column('session_id', sa.Integer(), sa.ForeignKey('work_session.id')),
        sa.Column('session_version', sa.Integer()),
        sa.Column('start', sa.DateTime(timezone=True), nullable=False),
        sa.Column('end', sa.DateTime(timezone=True), nullable=False),
        sa.Column('note', sa.String(255), nullable=False),
        sa.Column('reason', sa.String(400), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('reviewer_id', sa.Integer(), sa.ForeignKey('user.id')),
        sa.Column('reviewed_at', sa.DateTime(timezone=True)),
        sa.Column('review_note', sa.String(500), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.CheckConstraint('"end" > start', name='ck_attendance_request_positive'),
        sa.CheckConstraint("status IN ('pendente','aprovado','rejeitado','cancelado')", name='ck_attendance_request_status'))
    op.create_index('ix_attendance_request_user_id', 'attendance_request', ['user_id'])
    op.create_index('ix_attendance_request_status', 'attendance_request', ['status'])
    op.create_index('uq_attendance_request_pending', 'attendance_request', ['session_id'], unique=True,
                    postgresql_where=sa.text("status = 'pendente'"), sqlite_where=sa.text("status = 'pendente'"))
    # Someone working remotely can still fall ill or take a day off.
    if op.get_bind().dialect.name == 'postgresql':
        op.execute('ALTER TABLE leave_request DROP CONSTRAINT excl_leave_overlap')
        _exclude('excl_leave_overlap', ACTIVE + " AND kind <> 'teletrabalho'")
        _exclude('excl_remote_overlap', ACTIVE + " AND kind = 'teletrabalho'")
    else:
        _forbid_overlaps("(r.kind='teletrabalho') = (NEW.kind='teletrabalho')")


def downgrade():
    connection = op.get_bind()
    if connection.execute(sa.text('SELECT count(*) FROM attendance_request')).scalar():
        raise RuntimeError('Attendance requests exist; use a verified backup instead of downgrading.')
    if connection.execute(sa.text(f'''SELECT count(*) FROM leave_request a JOIN leave_request b
          ON a.id < b.id AND a.user_id=b.user_id AND a.start_date <= b.end_date AND a.end_date >= b.start_date
          WHERE a.{ACTIVE} AND b.{ACTIVE}''')).scalar():
        raise RuntimeError('Remote work coincides with an absence, which the previous schema forbids.')
    if connection.dialect.name == 'postgresql':
        op.execute('ALTER TABLE leave_request DROP CONSTRAINT excl_remote_overlap')
        op.execute('ALTER TABLE leave_request DROP CONSTRAINT excl_leave_overlap')
        _exclude('excl_leave_overlap', ACTIVE)
    else:
        _forbid_overlaps('1=1')
    op.drop_table('attendance_request')
