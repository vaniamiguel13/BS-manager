"""Plans, subscriptions with their dated changes, and expected payments.

Revision ID: 0007_subscriptions
Revises: 0006_customers
"""
import sqlalchemy as sa
from alembic import op

revision = '0007_subscriptions'
down_revision = '0006_customers'
branch_labels = depends_on = None

TABLES = ('charge', 'subscription_change', 'subscription', 'plan')


def _id():
    return sa.Column('id', sa.Integer(), primary_key=True)


def _to(name, target, required=True):
    return sa.Column(name, sa.Integer(), sa.ForeignKey(target + '.id'), nullable=not required)


def _version():
    return sa.Column('version', sa.Integer(), nullable=False, server_default='1')


def upgrade():
    op.create_table('plan',
        _id(),
        sa.Column('name', sa.String(120), nullable=False),
        sa.Column('description', sa.String(500), nullable=False),
        sa.Column('monthly_cents', sa.BigInteger()),
        sa.Column('quarterly_cents', sa.BigInteger()),
        sa.Column('yearly_cents', sa.BigInteger()),
        sa.Column('archived_at', sa.DateTime(timezone=True)),
        _version(),
        sa.CheckConstraint('coalesce(monthly_cents, quarterly_cents, yearly_cents) IS NOT NULL', name='ck_plan_price'),
        sa.CheckConstraint('monthly_cents >= 0 AND quarterly_cents >= 0 AND yearly_cents >= 0', name='ck_plan_positive'))
    op.create_table('subscription',
        _id(), _to('organisation_id', 'organisation'),
        sa.Column('trial_ends_on', sa.Date()),
        sa.Column('term_months', sa.Integer(), nullable=False),
        sa.Column('notice_days', sa.Integer(), nullable=False),
        sa.Column('payment_days', sa.Integer(), nullable=False),
        sa.Column('note', sa.String(1000), nullable=False),
        sa.Column('charges_from', sa.Date()),
        sa.Column('renewal_confirmed_on', sa.Date()),
        sa.Column('charged_until', sa.Date()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        _version(),
        sa.CheckConstraint('term_months BETWEEN 1 AND 120 AND notice_days BETWEEN 0 AND 365 AND payment_days BETWEEN 0 AND 365',
                           name='ck_subscription_terms'))
    for column in ('organisation_id', 'charged_until'):
        op.create_index(f'ix_subscription_{column}', 'subscription', [column])
    op.create_table('subscription_change',
        _id(), _to('subscription_id', 'subscription'),
        sa.Column('action', sa.String(20), nullable=False),
        sa.Column('effective_on', sa.Date(), nullable=False),
        _to('plan_id', 'plan'),
        sa.Column('interval', sa.String(20), nullable=False),
        sa.Column('quantity', sa.Integer(), nullable=False),
        sa.Column('unit_cents', sa.BigInteger(), nullable=False),
        sa.Column('discount_points', sa.Integer(), nullable=False),
        sa.Column('amount_cents', sa.BigInteger(), nullable=False),
        sa.Column('reason', sa.String(500), nullable=False),
        _to('actor_id', 'user', False),
        sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('subscription_id', 'effective_on', name='uq_subscription_change_day'),
        sa.CheckConstraint("action IN ('teste','inicio','conversao','alteracao','pausa','retoma','cancelamento')", name='ck_subscription_change_action'),
        sa.CheckConstraint("interval IN ('mensal','trimestral','anual')", name='ck_subscription_change_interval'),
        sa.CheckConstraint('quantity >= 1 AND unit_cents >= 0 AND amount_cents >= 0 AND discount_points BETWEEN 0 AND 10000',
                           name='ck_subscription_change_amounts'),
        sa.CheckConstraint("amount_cents = 0 OR action IN ('inicio','conversao','alteracao','retoma')", name='ck_subscription_change_free'))
    op.create_index('ix_subscription_change_plan_id', 'subscription_change', ['plan_id'])
    op.create_table('charge',
        _id(), _to('subscription_id', 'subscription'),
        sa.Column('period_start', sa.Date(), nullable=False),
        sa.Column('period_end', sa.Date(), nullable=False),
        sa.Column('due_on', sa.Date(), nullable=False),
        sa.Column('amount_cents', sa.BigInteger(), nullable=False),
        sa.Column('paid_on', sa.Date()),
        sa.Column('voided_on', sa.Date()),
        sa.Column('note', sa.String(200), nullable=False),
        _version(),
        sa.UniqueConstraint('subscription_id', 'period_start', name='uq_charge_period'),
        sa.CheckConstraint('amount_cents > 0 AND period_end >= period_start', name='ck_charge_values'),
        sa.CheckConstraint('paid_on IS NULL OR voided_on IS NULL', name='ck_charge_state'))
    for column in ('due_on', 'paid_on'):
        op.create_index(f'ix_charge_{column}', 'charge', [column])


def downgrade():
    connection = op.get_bind()
    for table in TABLES:
        if connection.execute(sa.text(f'SELECT count(*) FROM {table}')).scalar():
            raise RuntimeError(f'Records exist in {table}; use a verified backup instead of downgrading.')
    for table in TABLES:
        op.drop_table(table)
