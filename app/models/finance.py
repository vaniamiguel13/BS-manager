"""Money in and out, for internal control. Invoices themselves are issued elsewhere."""
import secrets

from flask import g
from sqlalchemy.orm import validates

from .. import db
from ..attendance_time import utc_now
from ..db_types import UTCDateTime
from ..i18n import gettext as _
from .customers import search_key
from .shared import one_of, typed_project
from .subscriptions import INTERVALS

# Mainland rates. Any other rate, or a receipt with several, is entered with its own VAT amount.
VAT_RATES = {"23": "23%", "13": "13%", "6": "6%", "0": "Isento ou 0%", "outra": "Outra ou várias taxas"}


class ExpenseCategory(db.Model):
    """What money is spent on. The names that come with the app are translated; a name written here is shown as it is."""
    TRAVEL = "deslocacoes"  # Kilometres and daily allowances always go here.

    id = db.Column(db.Integer, primary_key=True)
    # What the records keep, so another name needs no change to them.
    code = db.Column(db.String(20), nullable=False, unique=True, default=lambda: secrets.token_hex(8))
    name = db.Column(db.String(60), nullable=False)
    archived_at = db.Column(UTCDateTime())
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}

    @classmethod
    def ordered(cls):
        """By name in the reader's language, with "Other" at the end."""
        return sorted(cls.query, key=lambda item: (item.code == "outros", search_key(_(item.name))))

    @classmethod
    def names(cls):
        """The name of every category by code, also of those no longer offered."""
        if "category_names" not in g:
            g.category_names = {item.code: item.name for item in cls.ordered()}
        return g.category_names

    @classmethod
    def offered(cls, current=None):
        """What someone can choose: everything not archived, and what the record already has."""
        return {item.code: item.name for item in cls.ordered() if item.archived_at is None or item.code == current}


def typed_category(**options):
    """The category when the list was fixed. Nothing reads it any more; it stays for the same reason as typed_project."""
    return db.Column("category", db.String(20), **options)


class TravelRate(db.Model):
    """What is repaid for each kilometre or day. Set by Finance; claims keep the rate of their day."""
    UNITS = {"km": "Quilómetro", "dia": "Dia"}

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    unit = db.Column(db.String(10), nullable=False)
    cents = db.Column(db.BigInteger, nullable=False)
    archived_at = db.Column(UTCDateTime())
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (one_of("unit", UNITS, "ck_travel_rate_unit"), db.CheckConstraint("cents > 0", name="ck_travel_rate_positive"))


class RecurringCost(db.Model):
    """A cost that repeats, such as rent. Each period becomes an expense waiting to be paid."""
    id = db.Column(db.Integer, primary_key=True)
    description = db.Column(db.String(200), nullable=False)
    supplier = db.Column(db.String(200), nullable=False, default="")
    category = db.Column("category_code", db.String(20))
    typed_category = typed_category(nullable=False, default="outros")
    project_id = db.Column(db.Integer, db.ForeignKey("project.id", name="fk_recurring_cost_project"))
    typed_project = typed_project(nullable=False)
    total_cents = db.Column(db.BigInteger, nullable=False)
    vat_rate = db.Column(db.String(10), nullable=False)
    vat_cents = db.Column(db.BigInteger, nullable=False)
    interval = db.Column(db.String(20), nullable=False)
    starts_on = db.Column(db.Date, nullable=False)
    ends_on = db.Column(db.Date)
    payment_days = db.Column(db.Integer, nullable=False, default=0)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    # Expenses exist for every period that starts up to this day.
    filled_until = db.Column(db.Date)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (one_of("vat_rate", VAT_RATES, "ck_recurring_cost_vat_rate"),
                      one_of("interval", INTERVALS, "ck_recurring_cost_interval"),
                      db.CheckConstraint("total_cents > 0 AND vat_cents BETWEEN 0 AND total_cents AND payment_days BETWEEN 0 AND 365",
                                         name="ck_recurring_cost_values"),
                      db.CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name="ck_recurring_cost_dates"))
    title = db.synonym("description")
    project = db.relationship("Project")


class Expense(db.Model):
    """Any cost: paid by the company, or paid by a person who asks to be repaid."""
    COMPANY, CLAIM, TRAVEL = "empresa", "reembolso", "deslocacao"
    KINDS = {COMPANY: "Paga pela empresa", CLAIM: "Reembolso", TRAVEL: "Deslocação"}
    PENDING, APPROVED, REJECTED, CANCELLED = "pendente", "aprovada", "rejeitada", "cancelada"
    STATES = {PENDING: "Por aprovar", "porpagar": "Por pagar", "atraso": "Em atraso", "paga": "Paga", REJECTED: "Rejeitada", CANCELLED: "Cancelada"}

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(20), nullable=False)
    # Who asks to be repaid, or who recorded a company expense.
    person_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    description = db.Column(db.String(200), nullable=False)
    supplier = db.Column(db.String(200), nullable=False, default="")
    category = db.Column("category_code", db.String(20))
    typed_category = typed_category(nullable=False, default="outros")
    project_id = db.Column(db.Integer, db.ForeignKey("project.id", name="fk_expense_project"), index=True)
    typed_project = typed_project(nullable=False, index=True)
    spent_on = db.Column(db.Date, nullable=False, index=True)
    total_cents = db.Column(db.BigInteger, nullable=False)
    vat_rate = db.Column(db.String(10), nullable=False)
    vat_cents = db.Column(db.BigInteger, nullable=False)
    travel_rate_id = db.Column(db.Integer, db.ForeignKey("travel_rate.id"))
    travel_units = db.Column(db.Integer)  # Hundredths of a kilometre or day.
    travel_cents = db.Column(db.BigInteger)  # The rate when it was submitted.
    file_id = db.Column(db.Integer, db.ForeignKey("stored_file.id"))
    due_on = db.Column(db.Date, index=True)
    paid_on = db.Column(db.Date, index=True)
    status = db.Column(db.String(20), nullable=False, index=True)
    decided_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    decided_at = db.Column(UTCDateTime())
    decision_note = db.Column(db.String(500), nullable=False, default="")
    recurring_id = db.Column(db.Integer, db.ForeignKey("recurring_cost.id"))
    grant_line_id = db.Column(db.Integer, db.ForeignKey("grant_line.id"), index=True)
    eligible_cents = db.Column(db.BigInteger)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        one_of("kind", KINDS, "ck_expense_kind"), one_of("vat_rate", VAT_RATES, "ck_expense_vat_rate"),
        one_of("status", (PENDING, APPROVED, REJECTED, CANCELLED), "ck_expense_status"),
        db.CheckConstraint("total_cents > 0 AND vat_cents BETWEEN 0 AND total_cents", name="ck_expense_amounts"),
        db.CheckConstraint("paid_on IS NULL OR status = 'aprovada'", name="ck_expense_paid"),
        db.CheckConstraint("(travel_units IS NOT NULL) = (kind = 'deslocacao') AND (travel_cents IS NOT NULL) = (kind = 'deslocacao')", name="ck_expense_travel"),
        db.CheckConstraint("eligible_cents IS NULL OR (grant_line_id IS NOT NULL AND eligible_cents BETWEEN 0 AND total_cents)", name="ck_expense_eligible"),
        db.UniqueConstraint("recurring_id", "spent_on", name="uq_expense_recurring_day"),
    )
    project = db.relationship("Project")
    person = db.relationship("User", foreign_keys=[person_id])
    decided_by = db.relationship("User", foreign_keys=[decided_by_id])
    travel_rate = db.relationship("TravelRate")
    file = db.relationship("StoredFile")
    recurring = db.relationship("RecurringCost")
    grant_line = db.relationship("GrantLine", back_populates="expenses")
    bank_line = db.relationship("BankLine", back_populates="expense", uselist=False)
    title = db.synonym("description")

    @property
    def is_claim(self):
        return self.kind != self.COMPANY

    @property
    def net_cents(self):
        return self.total_cents - self.vat_cents

    def state(self, day):
        if self.status != self.APPROVED:
            return self.status
        return "paga" if self.paid_on else "atraso" if self.due_on and self.due_on < day else "porpagar"


class Invoice(db.Model):
    """An invoice issued in the certified program, copied here to follow its payment."""
    STATES = {"porreceber": "Por receber", "atraso": "Em atraso", "parcial": "Paga em parte", "paga": "Paga", "anulada": "Anulada"}

    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.String(60), nullable=False, unique=True)
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), nullable=False, index=True)
    subscription_id = db.Column(db.Integer, db.ForeignKey("subscription.id"), index=True)
    issued_on = db.Column(db.Date, nullable=False, index=True)
    due_on = db.Column(db.Date, nullable=False, index=True)
    net_cents = db.Column(db.BigInteger, nullable=False)
    vat_rate = db.Column(db.String(10), nullable=False)
    vat_cents = db.Column(db.BigInteger, nullable=False)
    total_cents = db.Column(db.BigInteger, nullable=False)
    paid_cents = db.Column(db.BigInteger, nullable=False, default=0)  # Payments and credit notes together.
    note = db.Column(db.String(500), nullable=False, default="")
    file_id = db.Column(db.Integer, db.ForeignKey("stored_file.id"))
    voided_on = db.Column(db.Date)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        one_of("vat_rate", VAT_RATES, "ck_invoice_vat_rate"),
        db.CheckConstraint("net_cents > 0 AND vat_cents >= 0 AND total_cents = net_cents + vat_cents", name="ck_invoice_amounts"),
        db.CheckConstraint("paid_cents BETWEEN 0 AND total_cents AND (voided_on IS NULL OR paid_cents = 0)", name="ck_invoice_paid"),
        db.CheckConstraint("due_on >= issued_on", name="ck_invoice_dates"),
    )
    organisation = db.relationship("Organisation", backref=db.backref("invoices", order_by="Invoice.issued_on.desc()"))
    subscription = db.relationship("Subscription")
    file = db.relationship("StoredFile")
    payments = db.relationship("Payment", back_populates="invoice", cascade="all, delete-orphan", order_by="Payment.paid_on, Payment.id")
    charges = db.relationship("Charge", back_populates="invoice", order_by="Charge.period_start")
    title = db.synonym("number")

    @validates("number")
    def _clean_number(self, _key, value):
        return " ".join(value.split())

    @property
    def balance_cents(self):
        return 0 if self.voided_on else self.total_cents - self.paid_cents

    def state(self, day):
        if self.voided_on:
            return "anulada"
        if not self.balance_cents:
            return "paga"
        return "atraso" if self.due_on < day else "parcial" if self.paid_cents else "porreceber"


class Payment(db.Model):
    """Money received for an invoice, or a credit note that lowers what is owed."""
    RECEIVED, CREDIT = "recebido", "credito"
    KINDS = {RECEIVED: "Pagamento", CREDIT: "Nota de crédito"}

    id = db.Column(db.Integer, primary_key=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey("invoice.id"), nullable=False, index=True)
    kind = db.Column(db.String(20), nullable=False)
    paid_on = db.Column(db.Date, nullable=False, index=True)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    note = db.Column(db.String(200), nullable=False, default="")
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    __table_args__ = (one_of("kind", KINDS, "ck_payment_kind"), db.CheckConstraint("amount_cents > 0", name="ck_payment_positive"))
    invoice = db.relationship("Invoice", back_populates="payments")
    created_by = db.relationship("User")
    bank_line = db.relationship("BankLine", back_populates="payment", uselist=False)


class Budget(db.Model):
    """A limit for one category or one project between two dates. Amounts include VAT."""
    id = db.Column(db.Integer, primary_key=True)
    category = db.Column("category_code", db.String(20))
    typed_category = typed_category()
    project_id = db.Column(db.Integer, db.ForeignKey("project.id", name="fk_budget_project"), index=True)
    typed_project = typed_project(default=None)
    first_on = db.Column(db.Date, nullable=False)
    last_on = db.Column(db.Date, nullable=False)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (db.CheckConstraint("(category_code IS NULL) <> (project_id IS NULL)", name="ck_budget_target"),
                      db.CheckConstraint("amount_cents > 0 AND last_on >= first_on", name="ck_budget_values"))
    project = db.relationship("Project")

    @property
    def title(self):
        return ExpenseCategory.names()[self.category] if self.category else self.project.name


class Grant(db.Model):
    """Public or private funding that pays for certain expenses and expects reports."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    funder = db.Column(db.String(200), nullable=False, default="")
    reference = db.Column(db.String(100), nullable=False, default="")
    starts_on = db.Column(db.Date, nullable=False)
    ends_on = db.Column(db.Date, nullable=False)
    note = db.Column(db.String(1000), nullable=False, default="")
    archived_at = db.Column(UTCDateTime())
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (db.CheckConstraint("ends_on >= starts_on", name="ck_grant_dates"),)
    # "grant" is a reserved word in SQL.
    __tablename__ = "funding_grant"
    lines = db.relationship("GrantLine", back_populates="grant", order_by="GrantLine.id")
    deadlines = db.relationship("GrantDeadline", back_populates="grant", order_by="GrantDeadline.due_on, GrantDeadline.id")


class GrantLine(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    grant_id = db.Column(db.Integer, db.ForeignKey("funding_grant.id"), nullable=False, index=True)
    name = db.Column(db.String(200), nullable=False)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (db.CheckConstraint("amount_cents > 0", name="ck_grant_line_positive"),)
    grant = db.relationship("Grant", back_populates="lines")
    expenses = db.relationship("Expense", back_populates="grant_line")


class GrantDeadline(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    grant_id = db.Column(db.Integer, db.ForeignKey("funding_grant.id"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    due_on = db.Column(db.Date, nullable=False, index=True)
    done_on = db.Column(db.Date)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    grant = db.relationship("Grant", back_populates="deadlines")


class BankLine(db.Model):
    """One movement of an imported statement. A person says what it was."""
    STATES = {"porconferir": "Por conferir", "conferido": "Conferido", "ignorado": "Sem registo"}

    id = db.Column(db.Integer, primary_key=True)
    booked_on = db.Column(db.Date, nullable=False, index=True)
    description = db.Column(db.String(300), nullable=False)
    amount_cents = db.Column(db.BigInteger, nullable=False)
    balance_cents = db.Column(db.BigInteger)
    # Date, amount, text and position among equal lines, so importing a file twice adds nothing.
    fingerprint = db.Column(db.String(64), nullable=False, unique=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payment.id"), unique=True)
    expense_id = db.Column(db.Integer, db.ForeignKey("expense.id"), unique=True)
    ignored_reason = db.Column(db.String(200))
    imported_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    imported_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        db.CheckConstraint("amount_cents <> 0", name="ck_bank_line_amount"),
        db.CheckConstraint("(CASE WHEN payment_id IS NULL THEN 0 ELSE 1 END) + (CASE WHEN expense_id IS NULL THEN 0 ELSE 1 END)"
                           " + (CASE WHEN ignored_reason IS NULL THEN 0 ELSE 1 END) <= 1", name="ck_bank_line_match"),
    )
    payment = db.relationship("Payment", back_populates="bank_line")
    expense = db.relationship("Expense", back_populates="bank_line")
    title = db.synonym("description")

    @property
    def state(self):
        return "ignorado" if self.ignored_reason is not None else "conferido" if self.payment_id or self.expense_id else "porconferir"
