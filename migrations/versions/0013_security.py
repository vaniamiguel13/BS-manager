"""Sessions, two-step sign-in, expense categories, backup results and anonymised people.

Revision ID: 0013_security
Revises: 0012_notices
"""
import sqlalchemy as sa
from alembic import op

revision = '0013_security'
down_revision = '0012_notices'
branch_labels = depends_on = None

TABLES = ('backup_run', 'recovery_code', 'sign_in')
# Added in place: rebuilding these tables on SQLite would touch every record that points to them.
PERSON = ('two_step_salt VARCHAR(64)', 'two_step_since {moment}', 'two_step_last INTEGER', 'left_on DATE', 'anonymised_at {moment}')
SPENT = ('expense', 'recurring_cost', 'budget')
CATEGORIES = {
    'software': 'Software e serviços online', 'equipamento': 'Equipamento', 'servicos': 'Serviços externos', 'instalacoes': 'Instalações',
    'comunicacoes': 'Comunicações', 'deslocacoes': 'Deslocações', 'alojamento': 'Alojamento', 'refeicoes': 'Refeições',
    'eventos': 'Eventos e marketing', 'formacao': 'Formação', 'impostos': 'Impostos e taxas', 'pessoal': 'Salários e encargos', 'outros': 'Outros',
}
# Histories that never change: their texts, which table they belong to and the message when someone tries.
AUDITS = {
    'attendance_audit': (('note',), 'session_id', 'work_session', 'Attendance audit records are immutable'),
    'leave_audit': (('reason', 'review_note'), 'leave_id', 'leave_request', 'Leave history is immutable'),
}


def upgrade():
    moment = 'TIMESTAMP WITH TIME ZONE' if op.get_bind().dialect.name == 'postgresql' else 'DATETIME'
    for column in PERSON:
        op.execute(f'ALTER TABLE "user" ADD COLUMN {column.format(moment=moment)}')
    op.create_table('sign_in',
        sa.Column('id', sa.Integer(), primary_key=True), sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=False),
        sa.Column('token_hash', sa.String(64), nullable=False, unique=True), sa.Column('stamp', sa.String(64), nullable=False), sa.Column('device', sa.String(120), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False), sa.Column('last_seen_at', sa.DateTime(timezone=True), nullable=False))
    op.create_index('ix_sign_in_user_id', 'sign_in', ['user_id'])
    op.create_table('recovery_code', sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id'), primary_key=True), sa.Column('code_hash', sa.String(64), primary_key=True))
    op.create_table('backup_run',
        sa.Column('id', sa.Integer(), primary_key=True), sa.Column('finished_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.current_timestamp()),
        sa.Column('ok', sa.Boolean(), nullable=False), sa.Column('size', sa.BigInteger()), sa.Column('copied', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index('ix_backup_run_finished_at', 'backup_run', ['finished_at'])

    categories = op.create_table('expense_category', sa.Column('id', sa.Integer(), primary_key=True), sa.Column('code', sa.String(20), nullable=False, unique=True), sa.Column('name', sa.String(60), nullable=False),
        sa.Column('archived_at', sa.DateTime(timezone=True)), sa.Column('version', sa.Integer(), nullable=False, server_default='1'))
    op.bulk_insert(categories, [{'code': code, 'name': name} for code, name in CATEGORIES.items()])
    for table in SPENT:  # Without a foreign key, so that SQLite can take the column away again. Categories are never deleted.
        op.execute(f'ALTER TABLE {table} ADD COLUMN category_code VARCHAR(20)')
        op.execute(f'UPDATE {table} SET category_code = category')
    with op.batch_alter_table('budget') as batch:
        batch.drop_constraint('ck_budget_target', type_='check')
        batch.create_check_constraint('ck_budget_target', '(category_code IS NULL) <> (project_id IS NULL)')
    for table in AUDITS:
        _protect(table, erasable=True)


def _protect(table, erasable):
    """Nothing in these histories can change or be removed. The only exception is erasing what was written
    about someone who has been anonymised, which keeps every date, decision and author."""
    texts, key, record, message = AUDITS[table]
    same = [f'NEW.{name} IS NOT DISTINCT FROM OLD.{name}' for name in ('id', key, 'actor_id', 'action', 'recorded_at')]
    about = f'EXISTS (SELECT 1 FROM {record} r JOIN "user" u ON u.id = r.user_id WHERE r.id = OLD.{key} AND u.anonymised_at IS NOT NULL)'
    empty = ["NEW.reason = ''"] if table == 'attendance_audit' else []
    if op.get_bind().dialect.name == 'postgresql':
        def rest(row, side):
            value = f'{row}."{side}"::jsonb'
            return f"CASE WHEN jsonb_typeof({value}) = 'object' THEN {value} - ARRAY[{', '.join(repr(text) for text in texts)}] ELSE {value} END"
        for side in ('before', 'after'):
            same.append(f'({rest("NEW", side)}) IS NOT DISTINCT FROM ({rest("OLD", side)})')
            empty += [f"""COALESCE(NEW."{side}"::jsonb ->> '{text}', '') = ''""" for text in texts]
        allowed = f"IF TG_OP = 'UPDATE' AND {' AND '.join(same + empty + [about])} THEN RETURN NEW; END IF;" if erasable else ''
        op.execute(f'''CREATE OR REPLACE FUNCTION {table}_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN {allowed} RAISE EXCEPTION USING ERRCODE='23514', MESSAGE='{message}'; END; $$''')
        return
    paths = ', '.join(f"'$.{text}'" for text in texts)
    for side in ('before', 'after'):
        same.append(f'json_remove(NEW."{side}", {paths}) IS json_remove(OLD."{side}", {paths})')
        empty += [f"""COALESCE(json_extract(NEW."{side}", '$.{text}'), '') = ''""" for text in texts]
    # Older SQLite versions do not know IS NOT DISTINCT FROM.
    allowed = ' AND '.join(same + empty + [about]).replace('IS NOT DISTINCT FROM', 'IS')
    op.execute(f'DROP TRIGGER {table}_update')
    op.execute(f"CREATE TRIGGER {table}_update BEFORE UPDATE ON {table} {f'WHEN NOT ({allowed})' if erasable else ''} BEGIN SELECT RAISE(ABORT, '{message}'); END")


def downgrade():
    connection = op.get_bind()
    known = ', '.join(repr(code) for code in CATEGORIES)
    used = {'people who left, were anonymised or use two steps': 'SELECT count(*) FROM "user" WHERE two_step_since IS NOT NULL OR left_on IS NOT NULL OR anonymised_at IS NOT NULL',
            'expense categories': f'SELECT count(*) FROM expense_category WHERE version > 1 OR code NOT IN ({known})'}
    found = [name for name, query in used.items() if connection.execute(sa.text(query)).scalar()]
    if found:
        raise RuntimeError(f"Records use {', '.join(found)}; use a verified backup instead of downgrading.")
    for table in AUDITS:
        _protect(table, erasable=False)
    for table in SPENT:  # Nothing wrote the old column any more.
        op.execute(f'UPDATE {table} SET category = category_code')
    with op.batch_alter_table('budget') as batch:
        batch.drop_constraint('ck_budget_target', type_='check')
        batch.create_check_constraint('ck_budget_target', '(category IS NULL) <> (project_id IS NULL)')
    for table in SPENT:
        op.execute(f'ALTER TABLE {table} DROP COLUMN category_code')
    op.drop_table('expense_category')
    for table in TABLES:
        op.drop_table(table)
    for column in PERSON:
        op.execute(f'ALTER TABLE "user" DROP COLUMN {column.split()[0]}')
