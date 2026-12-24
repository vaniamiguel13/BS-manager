"""Organisations, contacts, opportunities, pilots, documents and the history of changes.

Revision ID: 0006_customers
Revises: 0005_feedback
"""
import sqlalchemy as sa
from alembic import op

revision = '0006_customers'
down_revision = '0005_feedback'
branch_labels = depends_on = None


def _id():
    return sa.Column('id', sa.Integer(), primary_key=True)


def _moment(name, required=True):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=not required)


def _to(name, target, required=True):
    return sa.Column(name, sa.Integer(), sa.ForeignKey(target + '.id'), nullable=not required)


def _version():
    return sa.Column('version', sa.Integer(), nullable=False, server_default='1')


def upgrade():
    op.create_table('organisation',
        _id(),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('name_key', sa.String(400), nullable=False),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('tax_number', sa.String(20), nullable=False),
        sa.Column('country', sa.String(2), nullable=False),
        sa.Column('address', sa.String(500), nullable=False),
        _to('owner_id', 'user', False),
        _moment('created_at'),
        _moment('archived_at', False),
        _to('merged_into_id', 'organisation', False),
        _version(),
        sa.CheckConstraint("kind IN ('potencial','cliente','parceiro','fornecedor')", name='ck_organisation_kind'))
    for column in ('name_key', 'kind', 'tax_number', 'owner_id', 'merged_into_id'):
        op.create_index(f'ix_organisation_{column}', 'organisation', [column])
    op.create_table('organisation_tag',
        sa.Column('organisation_id', sa.Integer(), sa.ForeignKey('organisation.id'), primary_key=True),
        sa.Column('tag', sa.String(40), primary_key=True))
    op.create_index('ix_organisation_tag_tag', 'organisation_tag', ['tag'])
    op.create_table('contact',
        _id(), _to('organisation_id', 'organisation'),
        sa.Column('name', sa.String(120), nullable=False),
        sa.Column('name_key', sa.String(240), nullable=False),
        sa.Column('role', sa.String(120), nullable=False),
        sa.Column('email', sa.String(255), nullable=False),
        sa.Column('phone', sa.String(40), nullable=False),
        sa.Column('do_not_contact', sa.Boolean(), nullable=False),
        _moment('created_at'), _version())
    for column in ('organisation_id', 'name_key', 'email'):
        op.create_index(f'ix_contact_{column}', 'contact', [column])
    op.create_table('opportunity',
        _id(), _to('organisation_id', 'organisation'),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('stage', sa.String(20), nullable=False),
        sa.Column('value_cents', sa.BigInteger()),
        sa.Column('expected_on', sa.Date()),
        _to('owner_id', 'user', False),
        sa.Column('lost_reason', sa.String(20)),
        sa.Column('lost_note', sa.String(500), nullable=False),
        _moment('created_at'),
        sa.Column('closed_on', sa.Date()),
        _version(),
        sa.CheckConstraint("stage IN ('novo','contactado','demonstracao','piloto','proposta','ganho','perdido')", name='ck_opportunity_stage'),
        sa.CheckConstraint("lost_reason IN ('preco','orcamento','concorrente','momento','adequacao','resposta','outro')", name='ck_opportunity_lost_reason'),
        sa.CheckConstraint('value_cents >= 0', name='ck_opportunity_value'),
        sa.CheckConstraint("(closed_on IS NOT NULL) = (stage IN ('ganho','perdido'))", name='ck_opportunity_closed'),
        sa.CheckConstraint("(lost_reason IS NOT NULL) = (stage = 'perdido')", name='ck_opportunity_lost'))
    for column in ('organisation_id', 'stage', 'owner_id', 'closed_on'):
        op.create_index(f'ix_opportunity_{column}', 'opportunity', [column])
    op.create_table('activity',
        _id(), _to('organisation_id', 'organisation'),
        sa.Column('kind', sa.String(20), nullable=False),
        _moment('happened_at'),
        sa.Column('body', sa.String(4000), nullable=False),
        _to('author_id', 'user'), _moment('created_at'),
        sa.CheckConstraint("kind IN ('chamada','reuniao','email','nota')", name='ck_activity_kind'))
    op.create_index('ix_activity_organisation', 'activity', ['organisation_id', 'happened_at'])
    op.create_table('follow_up',
        _id(), _to('organisation_id', 'organisation'),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('due_on', sa.Date(), nullable=False),
        _to('assignee_id', 'user'), _moment('done_at', False), _to('done_by_id', 'user', False),
        _moment('created_at'), _version())
    op.create_index('ix_follow_up_organisation_id', 'follow_up', ['organisation_id'])
    op.create_index('ix_follow_up_assignee', 'follow_up', ['assignee_id', 'due_on'])
    op.create_table('pilot',
        _id(), _to('organisation_id', 'organisation'),
        sa.Column('title', sa.String(200), nullable=False),
        sa.Column('sites', sa.String(1000), nullable=False),
        sa.Column('starts_on', sa.Date(), nullable=False),
        sa.Column('ends_on', sa.Date()),
        sa.Column('criteria', sa.String(2000), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('outcome', sa.String(2000), nullable=False),
        _moment('created_at'), _version(),
        sa.CheckConstraint("status IN ('planeado','curso','sucesso','insucesso','cancelado')", name='ck_pilot_status'),
        sa.CheckConstraint('ends_on >= starts_on', name='ck_pilot_dates'))
    op.create_index('ix_pilot_organisation_id', 'pilot', ['organisation_id'])
    op.create_table('stored_file',
        _id(),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('content_type', sa.String(50), nullable=False),
        sa.Column('size', sa.Integer(), nullable=False),
        sa.Column('data', sa.LargeBinary(), nullable=False),
        _to('uploaded_by_id', 'user'), _moment('uploaded_at'))
    op.create_table('organisation_file',
        _id(), _to('organisation_id', 'organisation'),
        sa.Column('file_id', sa.Integer(), sa.ForeignKey('stored_file.id'), nullable=False, unique=True),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('expires_on', sa.Date()),
        sa.CheckConstraint("kind IN ('contrato','proposta','confidencialidade','outro')", name='ck_organisation_file_kind'))
    op.create_index('ix_organisation_file_organisation_id', 'organisation_file', ['organisation_id'])
    op.create_index('ix_organisation_file_expires_on', 'organisation_file', ['expires_on'])
    op.create_table('record_change',
        _id(),
        sa.Column('kind', sa.String(40), nullable=False),
        sa.Column('record_id', sa.Integer(), nullable=False),
        sa.Column('title', sa.String(200), nullable=False),
        _to('organisation_id', 'organisation', False),
        sa.Column('action', sa.String(20), nullable=False),
        sa.Column('changes', sa.JSON(), nullable=False),
        _to('actor_id', 'user', False), _moment('recorded_at'))
    op.create_index('ix_record_change_record', 'record_change', ['kind', 'record_id'])
    op.create_index('ix_record_change_organisation_id', 'record_change', ['organisation_id'])
    op.create_index('ix_record_change_recorded_at', 'record_change', ['recorded_at'])
    with op.batch_alter_table('event') as batch:
        batch.add_column(sa.Column('organisation_id', sa.Integer()))
        batch.create_foreign_key('fk_event_organisation', 'organisation', ['organisation_id'], ['id'])
        batch.create_index('ix_event_organisation_id', ['organisation_id'])


TABLES = ('record_change', 'organisation_file', 'stored_file', 'pilot', 'follow_up', 'activity', 'opportunity', 'contact',
          'organisation_tag', 'organisation')


def downgrade():
    connection = op.get_bind()
    for table in TABLES:
        if connection.execute(sa.text(f'SELECT count(*) FROM {table}')).scalar():
            raise RuntimeError(f'Records exist in {table}; use a verified backup instead of downgrading.')
    with op.batch_alter_table('event') as batch:
        batch.drop_index('ix_event_organisation_id')
        batch.drop_constraint('fk_event_organisation', type_='foreignkey')
        batch.drop_column('organisation_id')
    for table in TABLES:
        op.drop_table(table)
