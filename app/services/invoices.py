"""Rules for the invoice register: balances and the subscription payments they settle."""
from .. import db, history
from ..models import Charge, Invoice, Organisation, Payment, Subscription
from . import notices, subscriptions


class InvoiceError(ValueError):
    """A payment that does not fit the invoice."""


def settle(invoice, day):
    """Work out the balance again and pass the result on to the subscription payments it covers."""
    db.session.flush()
    invoice.paid_cents = sum(item.amount_cents for item in invoice.payments)
    done_on = None if invoice.balance_cents or not invoice.payments else max(item.paid_on for item in invoice.payments)
    for charge in invoice.charges:
        history.save(charge, paid_on=done_on)
    if invoice.balance_cents == 0:
        notices.settle(f"invoice-late:{invoice.id}", *(f"charge-late:{charge.id}" for charge in invoice.charges))
    elif invoice.due_on >= day:
        notices.settle(f"invoice-late:{invoice.id}")
    db.session.flush()


def add_payment(invoice, kind, paid_on, amount_cents, note, person, day):
    if invoice.voided_on:
        raise InvoiceError("Esta fatura está anulada.")
    if amount_cents > invoice.balance_cents:
        raise InvoiceError("O valor é maior do que o que falta receber.")
    payment = Payment(kind=kind, paid_on=paid_on, amount_cents=amount_cents, note=note, created_by_id=person.id)
    invoice.payments.append(payment)
    settle(invoice, day)
    history.record("recebeu" if kind == Payment.RECEIVED else "creditou", invoice, {"amount_cents": [None, amount_cents], "paid_on": [None, paid_on.isoformat()]})
    return payment


def remove_payment(payment, day):
    if payment.bank_line:
        raise InvoiceError("Este pagamento está ligado a um movimento do banco. Desligue-o primeiro.")
    invoice = payment.invoice
    history.record("retirou", invoice, {"amount_cents": [payment.amount_cents, None], "paid_on": [payment.paid_on.isoformat(), None]})
    invoice.payments.remove(payment)
    settle(invoice, day)


def link_charge(invoice, charge):
    """From now on, what is received for this period is recorded on the invoice."""
    charge.invoice = invoice
    notices.settle(f"charge-late:{charge.id}")
    db.session.flush()


def release_charges(invoice, day):
    """Give the periods back to the subscription, for example after voiding the invoice."""
    for charge in list(invoice.charges):
        charge.invoice, charge.paid_on = None, None
        db.session.flush()
        subscriptions.sync_charges(charge.subscription, day)


def query(state="", day=None, text="", organisation_id=None):
    """Invoices that match every filter. Those still to receive come first by date, the others newest first."""
    found = Invoice.query.join(Organisation).options(db.contains_eager(Invoice.organisation))
    waiting = db.and_(Invoice.voided_on.is_(None), Invoice.paid_cents < Invoice.total_cents)
    conditions = {"porreceber": waiting, "atraso": db.and_(waiting, Invoice.due_on < day), "anulada": Invoice.voided_on.is_not(None),
                  "paga": db.and_(Invoice.voided_on.is_(None), Invoice.paid_cents == Invoice.total_cents)}
    if state in conditions:
        found = found.filter(conditions[state])
    if text:
        found = found.filter(db.or_(Invoice.number.icontains(text, autoescape=True), Organisation.name.icontains(text, autoescape=True)))
    if organisation_id:
        found = found.filter(Invoice.organisation_id == organisation_id)
    if state in ("porreceber", "atraso"):
        return found.order_by(Invoice.due_on, Invoice.id)
    return found.order_by(Invoice.issued_on.desc(), Invoice.id.desc())


def total(found):
    """How many invoices, their sum and what is still to receive, in cents."""
    open_cents = db.case((Invoice.voided_on.is_(None), Invoice.total_cents - Invoice.paid_cents), else_=0)
    count, cents, owed = found.order_by(None).with_entities(db.func.count(Invoice.id), db.func.sum(Invoice.total_cents), db.func.sum(open_cents)).one()
    return count, int(cents or 0), int(owed or 0)


def lock_invoice(invoice_id):
    """Lock linked subscriptions before the invoice, matching subscriptions.* and open_charge()."""
    sub_ids = sorted({
        sid for sid in (
            db.session.scalar(db.select(Invoice.subscription_id).where(Invoice.id == invoice_id)),
            *db.session.scalars(db.select(Charge.subscription_id).where(Charge.invoice_id == invoice_id)),
        ) if sid is not None
    })
    if sub_ids:
        Subscription.query.filter(Subscription.id.in_(sub_ids)).order_by(Subscription.id).with_for_update(key_share=True).populate_existing().all()
    return db.session.get(Invoice, invoice_id, with_for_update={"key_share": True}, populate_existing=True)


def open_charge(charge_id, lock=False):
    """A period that can still be invoiced, locked under its subscription while it is linked to an invoice."""
    charge = db.session.get(Charge, charge_id or 0)
    if charge is None:
        return None
    if lock:
        db.session.get(Subscription, charge.subscription_id, with_for_update={"key_share": True}, populate_existing=True)
        charge = db.session.get(Charge, charge_id, with_for_update={"key_share": True}, populate_existing=True)
    return charge if charge and not charge.settled else None
