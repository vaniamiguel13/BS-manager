"""Plans, what each customer agreed to pay, and the payments expected from it."""
from .. import db
from ..attendance_time import utc_now
from ..db_types import UTCDateTime
from .shared import one_of

INTERVALS = {"mensal": "Mensal", "trimestral": "Trimestral", "anual": "Anual"}
MONTHS = {"mensal": 1, "trimestral": 3, "anual": 12}


class Plan(db.Model):
    """What we sell. Prices here are only the starting point for new subscriptions."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.String(500), nullable=False, default="")
    monthly_cents = db.Column(db.BigInteger)
    quarterly_cents = db.Column(db.BigInteger)
    yearly_cents = db.Column(db.BigInteger)
    archived_at = db.Column(UTCDateTime())
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (db.CheckConstraint("coalesce(monthly_cents, quarterly_cents, yearly_cents) IS NOT NULL", name="ck_plan_price"),
                      db.CheckConstraint("monthly_cents >= 0 AND quarterly_cents >= 0 AND yearly_cents >= 0", name="ck_plan_positive"))

    @property
    def prices(self):
        found = {"mensal": self.monthly_cents, "trimestral": self.quarterly_cents, "anual": self.yearly_cents}
        return {interval: cents for interval, cents in found.items() if cents is not None}


class Subscription(db.Model):
    """One customer's agreement. Its price and state live in the dated changes."""
    STATES = {"marcada": "Por começar", "teste": "Em teste", "ativa": "Ativa", "pausada": "Em pausa", "cancelada": "Cancelada"}

    id = db.Column(db.Integer, primary_key=True)
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), nullable=False, index=True)
    trial_ends_on = db.Column(db.Date)
    term_months = db.Column(db.Integer, nullable=False, default=12)
    notice_days = db.Column(db.Integer, nullable=False, default=30)
    payment_days = db.Column(db.Integer, nullable=False, default=30)
    note = db.Column(db.String(1000), nullable=False, default="")
    # Payments of an older agreement are followed only from this day on.
    charges_from = db.Column(db.Date)
    # The renewal that somebody already confirmed, so it no longer asks for attention.
    renewal_confirmed_on = db.Column(db.Date)
    # Expected payments exist for every period that starts up to this day.
    charged_until = db.Column(db.Date, index=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (db.CheckConstraint("term_months BETWEEN 1 AND 120 AND notice_days BETWEEN 0 AND 365 AND payment_days BETWEEN 0 AND 365",
                                         name="ck_subscription_terms"),)
    organisation = db.relationship("Organisation", backref=db.backref("subscriptions", order_by="Subscription.id.desc()"))
    changes = db.relationship("SubscriptionChange", back_populates="subscription", cascade="all, delete-orphan",
                              order_by="SubscriptionChange.effective_on")
    charges = db.relationship("Charge", back_populates="subscription", cascade="all, delete-orphan", order_by="Charge.period_start.desc()")

    @property
    def title(self):
        return self.changes[-1].plan.name if self.changes else ""


class SubscriptionChange(db.Model):
    """What applies from a day on. The last one up to today is the current agreement."""
    TRIAL, START, CONVERT, CHANGE = "teste", "inicio", "conversao", "alteracao"
    PAUSE, RESUME, CANCEL = "pausa", "retoma", "cancelamento"
    ACTIONS = {TRIAL: "Início do teste", START: "Início", CONVERT: "Passou a paga", CHANGE: "Alteração",
               PAUSE: "Pausa", RESUME: "Retoma", CANCEL: "Cancelamento"}
    # Actions that start counting periods from their own day.
    RESTARTS = (START, CONVERT, RESUME)

    id = db.Column(db.Integer, primary_key=True)
    subscription_id = db.Column(db.Integer, db.ForeignKey("subscription.id"), nullable=False)
    action = db.Column(db.String(20), nullable=False)
    effective_on = db.Column(db.Date, nullable=False)
    plan_id = db.Column(db.Integer, db.ForeignKey("plan.id"), nullable=False, index=True)
    interval = db.Column(db.String(20), nullable=False)
    quantity = db.Column(db.Integer, nullable=False)
    unit_cents = db.Column(db.BigInteger, nullable=False)
    discount_points = db.Column(db.Integer, nullable=False, default=0)  # Hundredths of a percent.
    amount_cents = db.Column(db.BigInteger, nullable=False)  # Charged each period; zero while nothing is due.
    reason = db.Column(db.String(500), nullable=False, default="")
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    recorded_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    __table_args__ = (
        db.UniqueConstraint("subscription_id", "effective_on", name="uq_subscription_change_day"),
        one_of("action", ACTIONS, "ck_subscription_change_action"), one_of("interval", INTERVALS, "ck_subscription_change_interval"),
        db.CheckConstraint("quantity >= 1 AND unit_cents >= 0 AND amount_cents >= 0 AND discount_points BETWEEN 0 AND 10000",
                           name="ck_subscription_change_amounts"),
        db.CheckConstraint("amount_cents = 0 OR action IN ('inicio','conversao','alteracao','retoma')", name="ck_subscription_change_free"),
    )
    subscription = db.relationship("Subscription", back_populates="changes")
    plan = db.relationship("Plan")
    actor = db.relationship("User")

    @property
    def state(self):
        """The state of the subscription from this change on."""
        return {self.TRIAL: "teste", self.PAUSE: "pausada", self.CANCEL: "cancelada"}.get(self.action, "ativa")

    @property
    def yearly_cents(self):
        return self.amount_cents * 12 // MONTHS[self.interval]


class Charge(db.Model):
    """The payment expected for one period."""
    STATES = {"prevista": "Prevista", "atraso": "Em atraso", "paga": "Paga", "anulada": "Anulada"}

    id = db.Column(db.Integer, primary_key=True)
    subscription_id = db.Column(db.Integer, db.ForeignKey("subscription.id"), nullable=False)
    period_start = db.Column(db.Date, nullable=False)
    period_end = db.Column(db.Date, nullable=False)
    due_on = db.Column(db.Date, nullable=False, index=True)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    paid_on = db.Column(db.Date, index=True)
    voided_on = db.Column(db.Date)
    note = db.Column(db.String(200), nullable=False, default="")
    # Once invoiced, what is received is recorded on the invoice.
    invoice_id = db.Column(db.Integer, db.ForeignKey("invoice.id", name="fk_charge_invoice"), index=True)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (db.UniqueConstraint("subscription_id", "period_start", name="uq_charge_period"),
                      db.CheckConstraint("amount_cents > 0 AND period_end >= period_start", name="ck_charge_values"),
                      db.CheckConstraint("paid_on IS NULL OR voided_on IS NULL", name="ck_charge_state"))
    subscription = db.relationship("Subscription", back_populates="charges")
    invoice = db.relationship("Invoice", back_populates="charges")

    # The history lists a payment under its customer, by the first day of its period.
    @property
    def organisation_id(self):
        return self.subscription.organisation_id

    @property
    def title(self):
        return self.period_start.strftime("%d/%m/%Y")

    @property
    def settled(self):
        return bool(self.paid_on or self.voided_on or self.invoice_id)

    def state(self, day):
        if self.voided_on:
            return "anulada"
        return "paga" if self.paid_on else "atraso" if self.due_on < day else "prevista"
