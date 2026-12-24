"""Projects, tasks, comments, milestones and timers. Project names typed until now become projects.

Revision ID: 0009_projects
Revises: 0008_finance
"""
from collections import Counter
from datetime import datetime, timezone
import unicodedata

import sqlalchemy as sa
from alembic import op

revision = '0009_projects'
down_revision = '0008_finance'
branch_labels = depends_on = None

TABLES = ('timer', 'task_mention', 'task_comment', 'checklist_item', 'task', 'milestone', 'project_member', 'project')
# Records that had a project name, with who typed it. Finance also typed names, on the company's own
# expenses, without working on those projects.
NAMED = {'task_entry': 'user_id', 'expense': 'person_id', 'recurring_cost': None, 'budget': None}
INDEXED = ('task_entry', 'expense', 'budget')


def _id():
    return sa.Column('id', sa.Integer(), primary_key=True)


def _to(name, target, required=True, key=False):
    return sa.Column(name, sa.Integer(), sa.ForeignKey(target + '.id'), nullable=not required, primary_key=key)


def _text(name, size, required=True):
    return sa.Column(name, sa.String(size), nullable=not required)


def _moment(name, required=True):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=not required)


def _version():
    return sa.Column('version', sa.Integer(), nullable=False, server_default='1')


def _indexes(table, *columns):
    for column in columns:
        op.create_index(f'ix_{table}_{column}', table, [column])


def _key(name):
    """The comparison key of app.models.customers.search_key when this migration was written."""
    text = unicodedata.normalize('NFKD', name)
    return ' '.join(''.join(c for c in text if not unicodedata.combining(c)).casefold().split())


def upgrade():
    op.create_table('project',
        _id(), _text('name', 120), _text('name_key', 240), _text('status', 20), _to('organisation_id', 'organisation', False), _to('lead_id', 'user', False),
        sa.Column('starts_on', sa.Date()), sa.Column('ends_on', sa.Date()), sa.Column('budget_hours', sa.Integer()), sa.Column('value_cents', sa.BigInteger()),
        _text('description', 4000), _moment('created_at'), _version(),
        sa.CheckConstraint("status IN ('planeado','ativo','pausado','concluido','modelo')", name='ck_project_status'),
        sa.CheckConstraint('ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on', name='ck_project_dates'),
        sa.CheckConstraint('budget_hours > 0 AND value_cents >= 0', name='ck_project_amounts'))
    _indexes('project', 'name_key', 'status', 'organisation_id')
    op.create_table('project_member', _to('project_id', 'project', key=True), _to('user_id', 'user', key=True))
    _indexes('project_member', 'user_id')
    op.create_table('milestone',
        _id(), _to('project_id', 'project'), _text('title', 200), sa.Column('due_on', sa.Date(), nullable=False), sa.Column('done_on', sa.Date()), _version())
    _indexes('milestone', 'project_id', 'due_on')
    op.create_table('task',
        _id(), _to('project_id', 'project', False), _to('milestone_id', 'milestone', False), _text('title', 200), _text('description', 4000),
        _text('status', 20), _text('priority', 20), _to('assignee_id', 'user', False), sa.Column('due_on', sa.Date()), sa.Column('estimate_hours', sa.Float()),
        _text('repeats', 20, False), sa.Column('repeat_day', sa.Integer()), _moment('done_at', False), _to('created_by_id', 'user'), _moment('created_at'), _version(),
        sa.CheckConstraint("status IN ('porfazer','emcurso','espera','feito')", name='ck_task_status'),
        sa.CheckConstraint("priority IN ('urgente','alta','normal','baixa')", name='ck_task_priority'),
        sa.CheckConstraint("repeats IN ('diaria','semanal','quinzenal','mensal','trimestral','anual')", name='ck_task_repeats'),
        sa.CheckConstraint("(done_at IS NOT NULL) = (status = 'feito')", name='ck_task_done'),
        sa.CheckConstraint('repeats IS NULL OR due_on IS NOT NULL', name='ck_task_repeat_date'),
        sa.CheckConstraint('estimate_hours > 0', name='ck_task_estimate'))
    _indexes('task', 'project_id', 'milestone_id', 'status', 'assignee_id', 'due_on')
    op.create_table('checklist_item', _id(), _to('task_id', 'task'), _text('title', 200), sa.Column('done', sa.Boolean(), nullable=False))
    _indexes('checklist_item', 'task_id')
    op.create_table('task_comment', _id(), _to('task_id', 'task'), _to('author_id', 'user'), _text('body', 4000), _moment('created_at'))
    _indexes('task_comment', 'task_id')
    op.create_table('task_mention', _to('comment_id', 'task_comment', key=True), _to('user_id', 'user', key=True), _moment('seen_at', False))
    _indexes('task_mention', 'user_id')
    op.create_table('timer', _to('user_id', 'user', key=True), _to('task_id', 'task'), _moment('started_at'))
    _indexes('timer', 'task_id')

    # Added in place: other records point to these tables, so SQLite must not rebuild them.
    for table in NAMED:
        op.execute(f'ALTER TABLE {table} ADD COLUMN project_id INTEGER CONSTRAINT fk_{table}_project REFERENCES project (id)')
        if table in INDEXED:
            _indexes(table, 'project_id')
    op.execute('ALTER TABLE task_entry ADD COLUMN task_id INTEGER CONSTRAINT fk_task_entry_task REFERENCES task (id)')
    _indexes('task_entry', 'task_id')
    _projects_from_names()
    with op.batch_alter_table('budget') as batch:
        batch.drop_constraint('ck_budget_target', type_='check')
        batch.create_check_constraint('ck_budget_target', '(category IS NULL) <> (project_id IS NULL)')


def _projects_from_names():
    """One project per name, ignoring capitals, accents and extra spaces. The most used spelling stays,
    and whoever used it becomes a member, so everyone still finds the projects they work on."""
    connection = op.get_bind()
    integer, text = sa.Integer(), sa.String()
    named = {table: sa.table(table, sa.column('project', text), sa.column('project_id', integer), *(sa.column(name, kind) for name, kind in (
        (person, integer), ('kind', text)) if person)) for table, person in NAMED.items()}
    spellings, people = {}, {}
    for name, table in named.items():
        for typed, count in connection.execute(sa.select(table.c.project, sa.func.count()).where(table.c.project.is_not(None)).group_by(table.c.project)).all():
            if key := _key(typed):
                spellings.setdefault(key, Counter())[typed] += count
        if NAMED[name]:
            worked = sa.select(table.c.project, table.c[NAMED[name]]).where(table.c.project.is_not(None)).distinct()
            for typed, user_id in connection.execute(worked.where(table.c.kind != 'empresa') if name == 'expense' else worked).all():
                people.setdefault(_key(typed), set()).add(user_id)
    project = sa.table('project', sa.column('id', integer), *(sa.column(name, text) for name in ('name', 'name_key', 'status', 'description')),
                       sa.column('created_at', sa.DateTime(timezone=True)))
    member = sa.table('project_member', sa.column('project_id', integer), sa.column('user_id', integer))
    # SQLite keeps UTC instants without a time zone.
    created = datetime.now(timezone.utc)
    created = created.replace(tzinfo=None) if connection.dialect.name == 'sqlite' else created
    for key, counts in sorted(spellings.items()):
        name = max(counts, key=lambda typed: (counts[typed], typed)).strip()
        connection.execute(project.insert().values(name=name, name_key=key[:240], status='ativo', description='', created_at=created))
        project_id = connection.execute(sa.select(sa.func.max(project.c.id))).scalar()
        for table in named.values():
            connection.execute(table.update().where(table.c.project.in_(list(counts))).values(project_id=project_id))
        for user_id in sorted(people.get(key, ())):
            connection.execute(member.insert().values(project_id=project_id, user_id=user_id))


def downgrade():
    connection = op.get_bind()
    for table in TABLES:
        if connection.execute(sa.text(f'SELECT count(*) FROM {table}')).scalar():
            raise RuntimeError(f'Records exist in {table}; use a verified backup instead of downgrading.')
    with op.batch_alter_table('budget') as batch:
        batch.drop_constraint('ck_budget_target', type_='check')
        batch.create_check_constraint('ck_budget_target', '(category IS NULL) <> (project IS NULL)')
    for table in NAMED:  # The link to the project goes with its column.
        with op.batch_alter_table(table) as batch:
            if table == 'task_entry':
                batch.drop_index('ix_task_entry_task_id')
                batch.drop_column('task_id')
            if table in INDEXED:
                batch.drop_index(f'ix_{table}_project_id')
            batch.drop_column('project_id')
    for table in TABLES:
        op.drop_table(table)
