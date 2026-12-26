"""The month in numbers, what is expected next and the monthly file for the accountant."""
from datetime import timedelta
import io
import re
from types import SimpleNamespace
import zipfile

from .. import db
from ..csv_files import csv, csv_text
from ..i18n import gettext as _
from ..models import Charge, Expense, GrantDeadline, Grant, Invoice, Organisation, Payment, RecurringCost, StoredFile, Subscription
from ..models.finance import VAT_RATES, ExpenseCategory
from ..money import edit_money, vat_added
from . import bank, expenses, invoices, subscriptions
from .subscriptions import add_months


def with_vat(cents, country):
    """What a customer is expected to pay for an amount agreed before VAT."""
    return cents + (vat_added(cents, 23) if country == "PT" else 0)


def received(first, last):
    """(day, cents) of everything received between two dates."""
    yield from db.session.query(Payment.paid_on, Payment.amount_cents).filter(Payment.kind == Payment.RECEIVED, Payment.paid_on.between(first, last))
    # Subscription payments marked as received without an invoice in the register.
    loose = db.session.query(Charge.paid_on, Charge.amount_cents, Organisation.country).select_from(Charge).join(Subscription).join(Organisation).filter(
        Charge.invoice_id.is_(None), Charge.paid_on.between(first, last))
    yield from ((day, with_vat(cents, country)) for day, cents, country in loose)


def month_of(day):
    return day.replace(day=1)


def by_month(day, months=12):
    """Money in and out in each month up to this one."""
    first = add_months(month_of(day), 1 - months, 1)
    rows = {add_months(first, index, 1): [0, 0] for index in range(months)}
    last = add_months(month_of(day), 1, 1) - timedelta(days=1)
    for paid_on, cents in received(first, last):
        rows[month_of(paid_on)][0] += cents
    for paid_on, cents in db.session.query(Expense.paid_on, Expense.total_cents).filter(Expense.paid_on.between(first, last)):
        rows[month_of(paid_on)][1] += cents
    return [SimpleNamespace(month=month, received=received, spent=spent, result=received - spent) for month, (received, spent) in rows.items()]


def by_category(first, last):
    """Money out by category, the largest first."""
    names = ExpenseCategory.names()
    found = db.session.query(Expense.category, db.func.sum(Expense.total_cents)).filter(Expense.paid_on.between(first, last)).group_by(Expense.category)
    return sorted(((names[code], int(cents)) for code, cents in found), key=lambda item: -item[1])


def expected(day, months=3):
    """What should come in and go out from today on. Anything late counts in the first month."""
    first = month_of(day)
    rows = {add_months(first, index, 1): [0, 0] for index in range(months)}
    end = add_months(first, months, 1) - timedelta(days=1)

    def count(due_on, cents, side):
        if due_on <= end:
            rows[max(first, month_of(due_on))][side] += cents

    for invoice in Invoice.query.filter(Invoice.voided_on.is_(None), Invoice.paid_cents < Invoice.total_cents):
        count(invoice.due_on, invoice.balance_cents, 0)
    for item in subscriptions.all_subscriptions(with_charges=True):
        known = {charge.period_start for charge in item.charges}
        terms_days, country = timedelta(days=item.payment_days), item.organisation.country
        for charge in item.charges:
            if not charge.settled:
                count(charge.due_on, with_vat(charge.amount_cents, country), 0)
        for start, _end, change in subscriptions.periods(item.changes, end):
            if start > day and start not in known and (item.charges_from is None or start >= item.charges_from):
                count(start + terms_days, with_vat(change.amount_cents, country), 0)
    for expense in Expense.query.filter(Expense.status == Expense.APPROVED, Expense.paid_on.is_(None)):
        count(expense.due_on or expense.spent_on, expense.total_cents, 1)
    for cost in RecurringCost.query:
        for spent_on in expenses.occurrences(cost, cost.filled_until, end):
            count(spent_on + timedelta(days=cost.payment_days), cost.total_cents, 1)
    return [SimpleNamespace(month=month, received=received, spent=spent, result=received - spent) for month, (received, spent) in rows.items()]


def outlook(day):
    """The expected months, with the bank balance carried forward when a statement gave one."""
    rows, newest = expected(day), bank.last_balance()
    balance = newest.balance_cents if newest else None
    for row in rows:
        balance = None if balance is None else balance + row.result
        row.balance = balance
    return rows, newest


def attention(user, day):
    """What Finance has to deal with, for the home page: (text, amount, address and its values, late)."""
    subscriptions.bring_up_to_date(day)
    expenses.bring_up_to_date(day)
    claims = expenses.total(Expense.query.filter(Expense.status == Expense.PENDING, Expense.person_id != user.id))
    repay = expenses.total(Expense.query.filter(Expense.status == Expense.APPROVED, Expense.kind != Expense.COMPANY, Expense.paid_on.is_(None)))
    bills = expenses.total(Expense.query.filter(Expense.status == Expense.APPROVED, Expense.kind == Expense.COMPANY, Expense.paid_on.is_(None),
                                                Expense.due_on <= day + timedelta(days=7)))
    late = invoices.total(invoices.query("atraso", day))
    charges = subscriptions.total(subscriptions.expected_payments(day, "atraso").filter(Charge.invoice_id.is_(None)))
    rows = [
        (_("Despesas por aprovar"), claims[0], claims[1], "expenses.company", {"estado": "pendente"}, False),
        (_("Reembolsos por pagar"), repay[0], repay[1], "expenses.company", {"estado": "porpagar"}, False),
        (_("Contas a pagar nos próximos 7 dias"), bills[0], bills[1], "expenses.company", {"estado": "porpagar"}, False),
        (_("Faturas em atraso"), late[0], late[2], "invoices.index", {"estado": "atraso"}, True),
        (_("Subscrições em atraso"), charges[0], charges[1], "subscriptions.charges", {"estado": "atraso"}, True),
    ]
    return [SimpleNamespace(text=text, count=count, cents=cents, endpoint=endpoint, values=values, late=is_late)
            for text, count, cents, endpoint, values, is_late in rows if count]


def next_deadlines(day, days=30):
    return GrantDeadline.query.join(Grant).filter(Grant.archived_at.is_(None), GrantDeadline.done_on.is_(None), GrantDeadline.due_on <= day + timedelta(days=days)) \
        .options(db.contains_eager(GrantDeadline.grant)).order_by(GrantDeadline.due_on, GrantDeadline.id).all()


# ── For the accountant ──

INVOICE_COLUMNS = ("Número", "Data", "Vencimento", "Cliente", "NIF", "Valor sem IVA", "Taxa de IVA", "IVA", "Total", "Recebido", "Nota de crédito", "Estado", "Ficheiro")
EXPENSE_COLUMNS = ("Data", "Tipo", "Fornecedor", "Descrição", "Categoria", "Projeto", "Valor sem IVA", "Taxa de IVA", "IVA", "Total", "Pago em", "Pessoa", "Ficheiro")
VAT_COLUMNS = ("Movimento", "Taxa de IVA", "Valor sem IVA", "IVA", "Total")


class _Chunks(io.RawIOBase):
    """Collects what the archive writes, so it can be sent while it is being made."""

    def __init__(self):
        self.parts, self.position = [], 0

    def writable(self):
        return True

    def write(self, data):
        self.parts.append(bytes(data))
        self.position += len(data)
        return len(data)

    def tell(self):
        return self.position

    def take(self):
        parts, self.parts = self.parts, []
        return b"".join(parts)


def _cell(value):
    """Whole numbers are cents. Texts are kept from running as a formula; amounts made here may start with a minus."""
    if isinstance(value, int):
        return ("-" if value < 0 else "") + edit_money(abs(value))
    return csv_text(value)


def _table(columns, rows):
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow([_(name) for name in columns])
    writer.writerows([_cell(value) for value in row] for row in rows)
    return ("\N{ZERO WIDTH NO-BREAK SPACE}" + out.getvalue()).encode()


def _credit_totals(first, last):
    """Allocate VAT on cumulative credits per invoice so split credits reverse the original cents."""
    affected = db.select(Payment.invoice_id).where(Payment.kind == Payment.CREDIT, Payment.paid_on.between(first, last))
    before = db.func.sum(db.case((Payment.paid_on < first, Payment.amount_cents), else_=0))
    totals = db.session.query(Invoice, before, db.func.sum(Payment.amount_cents)).join(Payment).filter(
        Payment.kind == Payment.CREDIT, Payment.paid_on <= last, Invoice.id.in_(affected)).group_by(Invoice.id).order_by(Invoice.id)
    for invoice, previous, current in totals:
        amount = int(current) - int(previous)
        vat = _credited_vat(invoice, int(current)) - _credited_vat(invoice, int(previous))
        yield invoice.vat_rate, amount, vat


def _credited_vat(invoice, cents):
    return (2 * cents * invoice.vat_cents + invoice.total_cents) // (2 * invoice.total_cents)


def accountant_pack(first, last, day):
    """Yield a ZIP with the month's invoices, expenses, VAT totals and documents."""
    issued = Invoice.query.join(Organisation).options(db.contains_eager(Invoice.organisation), db.selectinload(Invoice.payments), db.joinedload(Invoice.file)) \
        .filter(Invoice.issued_on.between(first, last)).order_by(Invoice.issued_on, Invoice.id).all()
    costs = Expense.query.options(db.joinedload(Expense.person), db.joinedload(Expense.file), db.joinedload(Expense.project)).filter(
        Expense.status == Expense.APPROVED, Expense.spent_on.between(first, last)).order_by(Expense.spent_on, Expense.id).all()
    documents, totals = [], {}

    def document(folder, label, stored):
        if stored is None:
            return ""
        name, extension = re.sub(r"[^\w-]+", "-", label).strip("-")[:60], stored.name.rpartition(".")[2]
        path = f"{folder}/{name}-{stored.id}.{extension}"
        documents.append((path, stored.id))
        return path

    def add(side, rate, net, vat):
        row = totals.setdefault((side, rate), [0, 0])
        row[0] += net
        row[1] += vat

    names, invoice_rows, expense_rows = ExpenseCategory.names(), [], []
    for item in issued:
        credit = sum(payment.amount_cents for payment in item.payments if payment.kind == Payment.CREDIT)
        if not item.voided_on:
            add("Faturas emitidas", item.vat_rate, item.net_cents, item.vat_cents)
        invoice_rows.append([item.number, item.issued_on.isoformat(), item.due_on.isoformat(), item.organisation.name, item.organisation.tax_number,
                             item.net_cents, _(VAT_RATES[item.vat_rate]), item.vat_cents, item.total_cents, item.paid_cents - credit,
                             credit, _(Invoice.STATES[item.state(day)]), document("faturas", item.number, item.file)])
    for rate, amount, vat in _credit_totals(first, last):
        add("Notas de crédito", rate, vat - amount, -vat)
    for item in costs:
        add("Despesas", item.vat_rate, item.net_cents, item.vat_cents)
        expense_rows.append([item.spent_on.isoformat(), _(Expense.KINDS[item.kind]), item.supplier, item.description, _(names[item.category]), item.project.name if item.project else "",
                             item.net_cents, _(VAT_RATES[item.vat_rate]), item.vat_cents, item.total_cents,
                             item.paid_on.isoformat() if item.paid_on else "", item.person.name if item.is_claim else "",
                             document("despesas", f"{item.spent_on}-{item.supplier or item.description}", item.file)])
    vat_rows = [[_(side), _(VAT_RATES[rate]), net, vat, net + vat] for (side, rate), (net, vat) in totals.items()]
    tables = ((_("faturas"), INVOICE_COLUMNS, invoice_rows), (_("despesas"), EXPENSE_COLUMNS, expense_rows), (_("iva"), VAT_COLUMNS, vat_rows))
    contents = [(f"{name}.csv", _table(columns, rows)) for name, columns, rows in tables]

    def stream():
        chunks = _Chunks()
        with zipfile.ZipFile(chunks, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in contents:
                archive.writestr(name, data)
                yield chunks.take()
            stamp = (min(max(first.year, 1980), 2107), first.month, first.day, 0, 0, 0)
            for path, stored_id in documents:
                # One document in memory at a time.
                data = db.session.scalar(db.select(StoredFile.data).where(StoredFile.id == stored_id))
                if data is not None:
                    archive.writestr(zipfile.ZipInfo(path, stamp), data)
                    yield chunks.take()
        yield chunks.take()

    return stream()
