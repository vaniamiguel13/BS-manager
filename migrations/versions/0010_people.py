"""Staff records, equipment, documents, training, checklists and announcements. Only new tables.

Revision ID: 0010_people
Revises: 0009_projects
"""
import sqlalchemy as sa
from alembic import op

revision = '0010_people'
down_revision = '0009_projects'
branch_labels = depends_on = None

TABLES = ('announcement', 'checklist_template', 'staff_step', 'staff_checklist', 'training', 'document_reading', 'document_edition', 'document',
          'equipment_loan', 'equipment', 'staff_record')


def _id():
    return sa.Column('id', sa.Integer(), primary_key=True)


def _to(name, target, required=True, key=False, unique=False):
    return sa.Column(name, sa.Integer(), sa.ForeignKey(target + '.id'), nullable=not required, primary_key=key, unique=unique or None)


def _text(name, size, required=True):
    return sa.Column(name, sa.String(size), nullable=not required)


def _day(name, required=False):
    return sa.Column(name, sa.Date(), nullable=not required)


def _moment(name, required=True):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=not required)


def _flag(name):
    return sa.Column(name, sa.Boolean(), nullable=False)


def _version():
    return sa.Column('version', sa.Integer(), nullable=False, server_default='1')


def _indexes(table, *columns):
    for column in columns:
        op.create_index(f'ix_{table}_{column}', table, [column])


def upgrade():
    op.create_table('staff_record',
        _id(), _to('user_id', 'user', unique=True), _text('job_title', 120), _text('department', 120), _text('phone', 40), _to('manager_id', 'user', False),
        _day('starts_on'), _text('contract', 20, False), _day('contract_ends_on'), _day('probation_ends_on'),
        _text('emergency_name', 120), _text('emergency_relation', 60), _text('emergency_phone', 40), _day('birthday'), _flag('shares_anniversary'), _version(),
        sa.CheckConstraint("contract IN ('semtermo','certo','incerto','servicos','bolsa','estagio')", name='ck_staff_record_contract'),
        sa.CheckConstraint('manager_id <> user_id', name='ck_staff_record_manager'),
        sa.CheckConstraint('contract_ends_on >= starts_on AND probation_ends_on >= starts_on', name='ck_staff_record_dates'))
    _indexes('staff_record', 'manager_id')
    op.create_table('equipment',
        _id(), _text('kind', 20), _text('name', 120), _text('serial', 80), _day('bought_on'), _day('warranty_until'), _text('note', 1000), _day('retired_on'), _version(),
        sa.CheckConstraint("kind IN ('portatil','telemovel','monitor','acessorio','chave','outro')", name='ck_equipment_kind'))
    op.create_table('equipment_loan',
        _id(), _to('equipment_id', 'equipment'), _to('user_id', 'user'), _day('from_on', True), _day('until_on'), _text('note', 500),
        sa.CheckConstraint('until_on >= from_on', name='ck_equipment_loan_dates'))
    _indexes('equipment_loan', 'equipment_id', 'user_id')
    op.create_index('uq_equipment_loan_open', 'equipment_loan', ['equipment_id'], unique=True,
                    postgresql_where=sa.text('until_on IS NULL'), sqlite_where=sa.text('until_on IS NULL'))
    op.create_table('document',
        _id(), _text('title', 200), _to('user_id', 'user', False), _flag('needs_reading'), sa.Column('edition', sa.Integer(), nullable=False), sa.Column('read_from', sa.Integer(), nullable=False), _moment('archived_at', False), _version())
    _indexes('document', 'user_id')
    op.create_table('document_edition',
        _to('document_id', 'document', key=True), sa.Column('number', sa.Integer(), primary_key=True, autoincrement=False), sa.Column('body', sa.Text(), nullable=False),
        _to('file_id', 'stored_file', False), _moment('published_at'), _to('published_by_id', 'user'))
    op.create_table('document_reading',
        _to('document_id', 'document', key=True), _to('user_id', 'user', key=True), sa.Column('edition', sa.Integer(), primary_key=True, autoincrement=False), _moment('read_at'))
    _indexes('document_reading', 'user_id')
    op.create_table('training',
        _id(), _to('user_id', 'user'), _text('title', 200), _text('provider', 120), _day('done_on', True), _day('expires_on'), _to('file_id', 'stored_file', False), _version(),
        sa.CheckConstraint('expires_on >= done_on', name='ck_training_dates'))
    _indexes('training', 'user_id', 'expires_on')
    op.create_table('staff_checklist',
        _id(), _to('user_id', 'user'), _text('kind', 10), _day('due_on', True), _to('created_by_id', 'user'), _moment('created_at'),
        sa.CheckConstraint("kind IN ('entrada','saida')", name='ck_staff_checklist_kind'))
    _indexes('staff_checklist', 'user_id')
    op.create_table('staff_step', _id(), _to('checklist_id', 'staff_checklist'), _text('title', 200), _moment('done_at', False), _to('done_by_id', 'user', False))
    _indexes('staff_step', 'checklist_id')
    op.create_table('checklist_template', sa.Column('kind', sa.String(10), primary_key=True), sa.Column('steps', sa.Text(), nullable=False))
    op.create_table('announcement',
        _id(), _text('title', 200), _text('body', 2000), _day('starts_on', True), _day('ends_on', True), _to('created_by_id', 'user'), _version(),
        sa.CheckConstraint('ends_on >= starts_on', name='ck_announcement_dates'))
    _indexes('announcement', 'ends_on')


def downgrade():
    connection = op.get_bind()
    for table in TABLES:
        if connection.execute(sa.text(f'SELECT count(*) FROM {table}')).scalar():
            raise RuntimeError(f'Records exist in {table}; use a verified backup instead of downgrading.')
    for table in TABLES:
        op.drop_table(table)
