"""Office days, breaks, half days, closed months, leave carried over, holidays, repeating events, guests and calendar links.

Revision ID: 0011_time
Revises: 0010_people
"""
import sqlalchemy as sa
from alembic import op

revision = '0011_time'
down_revision = '0010_people'
branch_labels = depends_on = None

TABLES = ('calendar_feed', 'event_skip', 'event_guest', 'setting', 'company_holiday', 'leave_document', 'leave_carryover', 'month_closure', 'office_day')
# Added in place: rebuilding these tables on SQLite would touch every record that points to them.
COLUMNS = (
    ('user', "daily_minutes INTEGER DEFAULT 480 NOT NULL CONSTRAINT ck_user_daily_minutes CHECK (daily_minutes BETWEEN 1 AND 1440)"),
    ('user', "office_weekdays VARCHAR(13) DEFAULT '' NOT NULL"),
    ('work_session', 'break_after BOOLEAN DEFAULT false NOT NULL'),
    ('leave_request', "half VARCHAR(10) CONSTRAINT ck_leave_half CHECK (half IS NULL OR (half IN ('manha','tarde') AND start_date = end_date))"),
    ('event', "repeats VARCHAR(10) DEFAULT '' NOT NULL CONSTRAINT ck_event_repeats CHECK (repeats IN ('','diaria','semanal','quinzenal','mensal'))"),
    ('event', 'repeats_until DATE'),
    ('event', 'version INTEGER DEFAULT 1 NOT NULL'),
)
ACTIVE = "status IN ('pendente','aprovado')"
WHOLE_DAYS = "daterange(start_date,end_date,'[]')"
# Midday divides a day, so a morning and an afternoon do not overlap.
HALF_DAYS = """tsrange(start_date + CASE WHEN half = 'tarde' THEN interval '12 hours' ELSE interval '0 hours' END,
      end_date + CASE WHEN half = 'manha' THEN interval '12 hours' ELSE interval '24 hours' END)"""


def _limit_overlaps(period, same_part):
    """Recreate what stops two requests of one person from overlapping."""
    if op.get_bind().dialect.name == 'postgresql':
        for name, kind in (('excl_leave_overlap', "kind <> 'teletrabalho'"), ('excl_remote_overlap', "kind = 'teletrabalho'")):
            op.execute(f'ALTER TABLE leave_request DROP CONSTRAINT {name}')
            op.execute(f'''ALTER TABLE leave_request ADD CONSTRAINT {name} EXCLUDE USING gist
              ((int8range(user_id::bigint,user_id::bigint,'[]')) WITH &&, ({period}) WITH &&) WHERE ({ACTIVE} AND {kind})''')
        return
    for action in ('INSERT', 'UPDATE'):
        op.execute(f'DROP TRIGGER leave_overlap_{action.lower()}')
        op.execute(f'''CREATE TRIGGER leave_overlap_{action.lower()} BEFORE {action} ON leave_request
           WHEN NEW.{ACTIVE} AND EXISTS (SELECT 1 FROM leave_request r
           WHERE {('r.id != NEW.id' if action == 'UPDATE' else '1=1')} AND r.user_id=NEW.user_id AND (r.kind='teletrabalho') = (NEW.kind='teletrabalho')
           AND {same_part} AND r.{ACTIVE} AND r.start_date <= NEW.end_date AND r.end_date >= NEW.start_date)
           BEGIN SELECT RAISE(ABORT,'Leave requests overlap'); END''')


def _person(key=False, index=False):
    return sa.Column('user_id', sa.Integer(), sa.ForeignKey('user.id'), nullable=False, primary_key=key)


def upgrade():
    for table, column in COLUMNS:
        op.execute(f'ALTER TABLE "{table}" ADD COLUMN {column}')
    _limit_overlaps(HALF_DAYS, '(r.half IS NULL OR NEW.half IS NULL OR r.half = NEW.half)')
    op.create_table('office_day', _person(key=True), sa.Column('day', sa.Date(), primary_key=True), sa.Column('present', sa.Boolean(), nullable=False))
    op.create_index('ix_office_day_day', 'office_day', ['day'])
    op.create_table('month_closure',
        sa.Column('id', sa.Integer(), primary_key=True), _person(), sa.Column('month', sa.Date(), nullable=False), sa.Column('status', sa.String(20), nullable=False),
        sa.Column('days', sa.JSON(), nullable=False), sa.Column('confirmed_at', sa.DateTime(timezone=True)), sa.Column('closed_at', sa.DateTime(timezone=True)),
        sa.Column('closed_by_id', sa.Integer(), sa.ForeignKey('user.id')), sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.UniqueConstraint('user_id', 'month', name='uq_month_closure'), sa.CheckConstraint("status IN ('aberto','confirmado','fechado')", name='ck_month_closure_status'))
    op.create_index('ix_month_closure_user_id', 'month_closure', ['user_id'])
    op.create_table('leave_carryover', _person(key=True), sa.Column('year', sa.Integer(), primary_key=True), sa.Column('half_days', sa.Integer(), nullable=False),
        sa.Column('until', sa.Date(), nullable=False), sa.CheckConstraint('half_days BETWEEN 1 AND 732', name='ck_leave_carryover_days'))
    op.create_table('leave_document', sa.Column('id', sa.Integer(), primary_key=True), sa.Column('leave_id', sa.Integer(), sa.ForeignKey('leave_request.id'), nullable=False),
        sa.Column('file_id', sa.Integer(), sa.ForeignKey('stored_file.id'), nullable=False, unique=True))
    op.create_index('ix_leave_document_leave_id', 'leave_document', ['leave_id'])
    op.create_table('company_holiday', sa.Column('id', sa.Integer(), primary_key=True), sa.Column('name', sa.String(120), nullable=False), sa.Column('day', sa.Date(), nullable=False),
        sa.Column('yearly', sa.Boolean(), nullable=False), sa.Column('version', sa.Integer(), nullable=False, server_default='1'))
    op.create_table('setting', sa.Column('name', sa.String(40), primary_key=True), sa.Column('value', sa.String(200), nullable=False))
    op.create_table('event_guest', sa.Column('event_id', sa.Integer(), sa.ForeignKey('event.id'), primary_key=True), _person(key=True), sa.Column('reply', sa.String(10)),
        sa.Column('replied_at', sa.DateTime(timezone=True)), sa.CheckConstraint("reply IN ('sim','talvez','nao')", name='ck_event_guest_reply'))
    op.create_index('ix_event_guest_user_id', 'event_guest', ['user_id'])
    op.create_table('event_skip', sa.Column('event_id', sa.Integer(), sa.ForeignKey('event.id'), primary_key=True), sa.Column('day', sa.Date(), primary_key=True))
    op.create_table('calendar_feed', _person(key=True), sa.Column('token_hash', sa.String(64), nullable=False, unique=True), sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_used_at', sa.DateTime(timezone=True)))


def downgrade():
    connection = op.get_bind()
    used = [table for table in TABLES if connection.execute(sa.text(f'SELECT count(*) FROM {table}')).scalar()]
    changed = [column for table, column, plain in (('leave_request', 'half', 'half IS NULL'), ('event', 'repeats', "repeats = ''"), ('work_session', 'break_after', 'NOT break_after'),
                                                   ('user', 'daily_minutes', 'daily_minutes = 480'), ('user', 'office_weekdays', "office_weekdays = ''"))
               if connection.execute(sa.text(f'SELECT count(*) FROM "{table}" WHERE NOT ({plain})')).scalar()]
    if used or changed:
        raise RuntimeError(f"Records use {', '.join(used + changed)}; use a verified backup instead of downgrading.")
    for table in TABLES:
        op.drop_table(table)
    # The overlap rule reads the half day, so it is replaced before that column goes.
    _limit_overlaps(WHOLE_DAYS, '1=1')
    for table, column in reversed(COLUMNS):
        name = column.split()[0]
        op.execute(f'ALTER TABLE "{table}" DROP COLUMN {name}')
