"""Expenses, travel rates, recurring costs, invoices, payments, budgets, grants and bank statements.

Revision ID: 0008_finance
Revises: 0007_subscriptions
"""
import sqlalchemy as sa
from alembic import op

revision = '0008_finance'
down_revision = '0007_subscriptions'
branch_labels = depends_on = None

TABLES = ('bank_line', 'expense', 'payment', 'invoice', 'grant_deadline', 'grant_line', 'funding_grant', 'budget', 'recurring_cost', 'travel_rate')
VAT_RATE = "vat_rate IN ('23','13','6','0','outra')"
CATEGORY = ("category IN ('software','equipamento','servicos','instalacoes','comunicacoes','deslocacoes','alojamento','refeicoes',"
            "'eventos','formacao','impostos','pessoal','outros')")


def _id():
    return sa.Column('id', sa.Integer(), primary_key=True)


def _to(name, target, required=True):
    return sa.Column(name, sa.Integer(), sa.ForeignKey(target + '.id'), nullable=not required)


def _text(name, size, required=True):
    return sa.Column(name, sa.String(size), nullable=not required)


def _day(name, required=True):
    return sa.Column(name, sa.Date(), nullable=not required)


def _cents(name, required=True):
    return sa.Column(name, sa.BigInteger(), nullable=not required)


def _moment(name, required=True):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=not required)


def _version():
    return sa.Column('version', sa.Integer(), nullable=False, server_default='1')


def _indexes(table, *columns):
    for column in columns:
        op.create_index(f'ix_{table}_{column}', table, [column])


def upgrade():
    op.create_table('travel_rate',
        _id(), _text('name', 120), _text('unit', 10), _cents('cents'), _moment('archived_at', False), _version(),
        sa.CheckConstraint("unit IN ('km','dia')", name='ck_travel_rate_unit'),
        sa.CheckConstraint('cents > 0', name='ck_travel_rate_positive'))
    op.create_table('recurring_cost',
        _id(), _text('description', 200), _text('supplier', 200), _text('category', 20), _text('project', 120),
        _cents('total_cents'), _text('vat_rate', 10), _cents('vat_cents'), _text('interval', 20), _day('starts_on'), _day('ends_on', False),
        sa.Column('payment_days', sa.Integer(), nullable=False), _to('created_by_id', 'user'), _day('filled_until', False), _version(),
        sa.CheckConstraint(CATEGORY, name='ck_recurring_cost_category'),
        sa.CheckConstraint(VAT_RATE, name='ck_recurring_cost_vat_rate'),
        sa.CheckConstraint("interval IN ('mensal','trimestral','anual')", name='ck_recurring_cost_interval'),
        sa.CheckConstraint('total_cents > 0 AND vat_cents BETWEEN 0 AND total_cents AND payment_days BETWEEN 0 AND 365', name='ck_recurring_cost_values'),
        sa.CheckConstraint('ends_on IS NULL OR ends_on >= starts_on', name='ck_recurring_cost_dates'))
    op.create_table('budget',
        _id(), _text('category', 20, False), _text('project', 120, False), _day('first_on'), _day('last_on'), _cents('amount_cents'), _version(),
        sa.CheckConstraint(CATEGORY, name='ck_budget_category'),
        sa.CheckConstraint('(category IS NULL) <> (project IS NULL)', name='ck_budget_target'),
        sa.CheckConstraint('amount_cents > 0 AND last_on >= first_on', name='ck_budget_values'))
    op.create_table('funding_grant',
        _id(), _text('name', 200), _text('funder', 200), _text('reference', 100), _day('starts_on'), _day('ends_on'), _text('note', 1000),
        _moment('archived_at', False), _version(),
        sa.CheckConstraint('ends_on >= starts_on', name='ck_grant_dates'))
    op.create_table('grant_line',
        _id(), _to('grant_id', 'funding_grant'), _text('name', 200), _cents('amount_cents'), _version(),
        sa.CheckConstraint('amount_cents > 0', name='ck_grant_line_positive'))
    _indexes('grant_line', 'grant_id')
    op.create_table('grant_deadline',
        _id(), _to('grant_id', 'funding_grant'), _text('title', 200), _day('due_on'), _day('done_on', False), _version())
    _indexes('grant_deadline', 'grant_id', 'due_on')
    op.create_table('invoice',
        _id(), _text('number', 60), _to('organisation_id', 'organisation'), _to('subscription_id', 'subscription', False), _day('issued_on'), _day('due_on'),
        _cents('net_cents'), _text('vat_rate', 10), _cents('vat_cents'), _cents('total_cents'), _cents('paid_cents'), _text('note', 500),
        _to('file_id', 'stored_file', False), _day('voided_on', False), _moment('created_at'), _version(),
        sa.UniqueConstraint('number'),
        sa.CheckConstraint(VAT_RATE, name='ck_invoice_vat_rate'),
        sa.CheckConstraint('net_cents > 0 AND vat_cents >= 0 AND total_cents = net_cents + vat_cents', name='ck_invoice_amounts'),
        sa.CheckConstraint('paid_cents BETWEEN 0 AND total_cents AND (voided_on IS NULL OR paid_cents = 0)', name='ck_invoice_paid'),
        sa.CheckConstraint('due_on >= issued_on', name='ck_invoice_dates'))
    _indexes('invoice', 'organisation_id', 'subscription_id', 'issued_on', 'due_on')
    op.create_table('payment',
        _id(), _to('invoice_id', 'invoice'), _text('kind', 20), _day('paid_on'), _cents('amount_cents'), _text('note', 200),
        _to('created_by_id', 'user'), _moment('created_at'),
        sa.CheckConstraint("kind IN ('recebido','credito')", name='ck_payment_kind'),
        sa.CheckConstraint('amount_cents > 0', name='ck_payment_positive'))
    _indexes('payment', 'invoice_id', 'paid_on')
    op.create_table('expense',
        _id(), _text('kind', 20), _to('person_id', 'user'), _text('description', 200), _text('supplier', 200), _text('category', 20), _text('project', 120),
        _day('spent_on'), _cents('total_cents'), _text('vat_rate', 10), _cents('vat_cents'),
        _to('travel_rate_id', 'travel_rate', False), sa.Column('travel_units', sa.Integer()), _cents('travel_cents', False),
        _to('file_id', 'stored_file', False), _day('due_on', False), _day('paid_on', False), _text('status', 20),
        _to('decided_by_id', 'user', False), _moment('decided_at', False), _text('decision_note', 500),
        _to('recurring_id', 'recurring_cost', False), _to('grant_line_id', 'grant_line', False), _cents('eligible_cents', False),
        _moment('created_at'), _version(),
        sa.CheckConstraint("kind IN ('empresa','reembolso','deslocacao')", name='ck_expense_kind'),
        sa.CheckConstraint(CATEGORY, name='ck_expense_category'),
        sa.CheckConstraint(VAT_RATE, name='ck_expense_vat_rate'),
        sa.CheckConstraint("status IN ('pendente','aprovada','rejeitada','cancelada')", name='ck_expense_status'),
        sa.CheckConstraint('total_cents > 0 AND vat_cents BETWEEN 0 AND total_cents', name='ck_expense_amounts'),
        sa.CheckConstraint("paid_on IS NULL OR status = 'aprovada'", name='ck_expense_paid'),
        sa.CheckConstraint("(travel_units IS NOT NULL) = (kind = 'deslocacao') AND (travel_cents IS NOT NULL) = (kind = 'deslocacao')", name='ck_expense_travel'),
        sa.CheckConstraint('eligible_cents IS NULL OR (grant_line_id IS NOT NULL AND eligible_cents BETWEEN 0 AND total_cents)', name='ck_expense_eligible'),
        sa.UniqueConstraint('recurring_id', 'spent_on', name='uq_expense_recurring_day'))
    _indexes('expense', 'person_id', 'project', 'spent_on', 'due_on', 'paid_on', 'status', 'grant_line_id')
    op.create_table('bank_line',
        _id(), _day('booked_on'), _text('description', 300), _cents('amount_cents'), _cents('balance_cents', False), _text('fingerprint', 64),
        _to('payment_id', 'payment', False), _to('expense_id', 'expense', False), _text('ignored_reason', 200, False),
        _to('imported_by_id', 'user'), _moment('imported_at'), _version(),
        sa.UniqueConstraint('fingerprint'), sa.UniqueConstraint('payment_id'), sa.UniqueConstraint('expense_id'),
        sa.CheckConstraint('amount_cents <> 0', name='ck_bank_line_amount'),
        sa.CheckConstraint('(CASE WHEN payment_id IS NULL THEN 0 ELSE 1 END) + (CASE WHEN expense_id IS NULL THEN 0 ELSE 1 END)'
                           ' + (CASE WHEN ignored_reason IS NULL THEN 0 ELSE 1 END) <= 1', name='ck_bank_line_match'))
    _indexes('bank_line', 'booked_on')
    with op.batch_alter_table('charge') as batch:
        batch.add_column(sa.Column('invoice_id', sa.Integer(), nullable=True))
        batch.create_foreign_key('fk_charge_invoice', 'invoice', ['invoice_id'], ['id'])
        batch.create_index('ix_charge_invoice_id', ['invoice_id'])


def downgrade():
    connection = op.get_bind()
    for table in TABLES:
        if connection.execute(sa.text(f'SELECT count(*) FROM {table}')).scalar():
            raise RuntimeError(f'Records exist in {table}; use a verified backup instead of downgrading.')
    with op.batch_alter_table('charge') as batch:
        batch.drop_index('ix_charge_invoice_id')
        batch.drop_constraint('fk_charge_invoice', type_='foreignkey')
        batch.drop_column('invoice_id')
    for table in TABLES:
        op.drop_table(table)
