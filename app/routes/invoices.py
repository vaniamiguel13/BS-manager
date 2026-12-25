"""The register of invoices issued in the certified program, and what was received for them."""
from datetime import timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db, files, history
from ..csv_files import csv_response, csv_text
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import Invoice, Organisation, Payment, RecordChange
from ..models.finance import VAT_RATES
from ..money import MAXIMUM, edit_money, vat_added
from ..services import customers, invoices, notices, settings
from ..utils import area_required, today
from .customers import submitted
from .subscriptions import same_version

bp = Blueprint("invoices", __name__, url_prefix="/faturas")

PAGE = 50
PAST = timedelta(days=366 * 10)
STATES = {"": "Todas", "porreceber": "Por receber", "atraso": "Em atraso", "paga": "Pagas", "anulada": "Anuladas"}
EXPORT_COLUMNS = ("Número", "Data", "Vencimento", "Cliente", "Valor sem IVA", "IVA", "Total", "Por receber", "Estado")


def can_manage():
    return current_user.can("financas", edit=True)


def locked(invoice_id):
    if request.method == "POST":
        return invoices.lock_invoice(invoice_id) or abort(404)
    return db.session.get(Invoice, invoice_id, populate_existing=True) or abort(404)


def show_page(invoice):
    return redirect(url_for("invoices.show", invoice_id=invoice.id))


def done(message, invoice):
    db.session.commit()
    flash(message, "success")
    return show_page(invoice)


def _filters():
    state = request.args.get("estado", "")
    return {"state": state if state in STATES else "", "text": request.args.get("q", "").strip()[:200], "organisation_id": request.args.get("organizacao", type=int)}


@bp.route("/")
@login_required
@area_required("financas")
def index():
    day, filters = today(), _filters()
    found = invoices.query(day=day, **filters)
    return render_template("invoices/index.html", page=found.paginate(per_page=PAGE, error_out=False), total=invoices.total(found), late=invoices.total(invoices.query("atraso", day)),
                           filters=filters, states=STATES, invoice_states=Invoice.STATES, day=day, can_manage=can_manage(), any_items=Invoice.query.first() is not None,
                           organisation=db.session.get(Organisation, filters["organisation_id"] or 0))


@bp.route("/exportar")
@login_required
@area_required("financas")
def export():
    day = today()
    rows = ([csv_text(item.number), item.issued_on.isoformat(), item.due_on.isoformat(), csv_text(item.organisation.name), edit_money(item.net_cents), edit_money(item.vat_cents),
             edit_money(item.total_cents), edit_money(item.balance_cents), _(Invoice.STATES[item.state(day)])] for item in invoices.query(day=day, **_filters()))
    return csv_response(f"faturas-{day}", [_(name) for name in EXPORT_COLUMNS], rows)


@bp.route("/nova", methods=["GET", "POST"])
@bp.route("/<int:invoice_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
@files.accepts_upload()
def edit(invoice_id=None):
    day, invoice = today(), locked(invoice_id) if invoice_id else None
    if invoice and invoice.voided_on:
        abort(409)
    charge_id = None if invoice else request.values.get("pagamento", type=int)
    charge = invoices.open_charge(charge_id, lock=request.method == "POST")
    if charge_id and charge is None:
        abort(409)
    organisations = customers.search().with_entities(Organisation.id, Organisation.name).all()
    linked = invoice.organisation if invoice else (charge.subscription.organisation if charge else None)
    if linked and all(item.id != linked.id for item in organisations):
        organisations.append(linked)
    if invoice:
        initial = {name: getattr(invoice, name) for name in ("number", "organisation_id", "issued_on", "due_on", "vat_rate", "note")}
        initial |= {"net": edit_money(invoice.net_cents), "vat": edit_money(invoice.vat_cents) if invoice.vat_rate == "outra" else ""}
    else:
        initial = {"issued_on": day, "due_on": day + timedelta(days=settings.get(settings.INVOICE_DAYS)), "vat_rate": settings.get(settings.VAT_RATE),
                   "organisation_id": request.args.get("organizacao", type=int)}
        if charge:
            customer = charge.subscription.organisation
            initial |= {"organisation_id": customer.id, "net": edit_money(charge.amount_cents), "due_on": max(day, charge.due_on), "vat_rate": settings.get(settings.VAT_RATE) if customer.country == "PT" else "0",
                        "note": f"{charge.subscription.title}, {charge.period_start:%d/%m/%Y} – {charge.period_end:%d/%m/%Y}"}
    form = Form(initial, submitted(), invoice and invoice.version)
    if form.submitted is not None:
        organisation, rate, net = form.record("organisation_id", organisations, required=True), form.choice("vat_rate", VAT_RATES), form.money("net", required=True)
        values = {"number": " ".join(form.text("number", 60, required=True).split()), "issued_on": form.day("issued_on", day - PAST, day), "due_on": form.date("due_on", required=True),
                  "net_cents": net, "vat_rate": rate, "note": form.text("note", 500)}
        vat = form.money("vat", required=True) if rate == "outra" else vat_added(net, int(rate)) if rate and net is not None else None
        if net == 0:
            form.fail("net", "Indique um valor superior a zero.")
        if None not in (net, vat):
            values |= {"vat_cents": vat, "total_cents": net + vat}
            if net + vat > MAXIMUM:
                form.fail("net", "O valor é demasiado alto.")
            if invoice and net + vat < invoice.paid_cents:
                form.fail("net", "O total não pode ser menor do que o que já foi recebido.")
        if values["issued_on"] and values["due_on"] and values["due_on"] < values["issued_on"]:
            form.fail("due_on", "O vencimento não pode ser anterior à data da fatura.")
        if values["number"] and Invoice.query.filter(db.func.lower(Invoice.number) == values["number"].lower(), Invoice.id != (invoice_id or 0)).first():
            form.fail("number", "Já existe uma fatura com este número.")
        periods = [charge] if charge else invoice.charges if invoice else []
        if organisation and any(item.subscription.organisation_id != organisation.id for item in periods):
            form.fail("organisation_id", "O pagamento previsto é de outra organização.")
        stored = files.read_upload(form, "file", required=False)
        if form.accepted(invoice and invoice.version):
            replaced = invoice.file if invoice and stored else None
            previous_due = invoice.due_on if invoice else None
            if stored:
                values["file"] = stored
            values["organisation"] = db.session.get(Organisation, organisation.id)
            invoice = invoice or Invoice(paid_cents=0, subscription=charge.subscription if charge else None)
            history.save(invoice, **values)
            if replaced:
                db.session.flush()
                db.session.delete(replaced)
            if charge:
                invoices.link_charge(invoice, charge)
            invoices.settle(invoice, day)
            if previous_due and previous_due != invoice.due_on:
                notices.settle(f"invoice-late:{invoice.id}:{previous_due}")
            return done("Fatura guardada.", invoice)
    return render_template("form.html", form=form, heading=_("Editar fatura") if invoice else _("Registar fatura"), part="invoices/_form.html", upload=True,
                           subtitle=_("Emita primeiro a fatura no programa certificado. Aqui fica só o registo.") if not invoice else None,
                           back=local_target(request.values.get("next"), url_for("invoices.show", invoice_id=invoice.id) if invoice else url_for("invoices.index")),
                           invoice=invoice, charge=charge, organisations=organisations, vat_rates=VAT_RATES), form.status


@bp.route("/<int:invoice_id>")
@login_required
@area_required("financas")
def show(invoice_id):
    invoice = db.session.get(Invoice, invoice_id, options=(
        db.joinedload(Invoice.organisation), db.joinedload(Invoice.file),
        db.selectinload(Invoice.charges), db.selectinload(Invoice.payments).joinedload(Payment.bank_line),
    ), populate_existing=True) or abort(404)
    return _page(invoice, Form({"kind": Payment.RECEIVED, "paid_on": today()}, version=invoice.version))


def _page(invoice, form):
    day = today()
    changes = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter_by(kind="invoice", record_id=invoice.id).order_by(RecordChange.id.desc())
    if form.submitted is None and invoice.balance_cents:
        form.initial["amount"] = edit_money(invoice.balance_cents)
    return render_template("invoices/show.html", invoice=invoice, state=invoice.state(day), states=Invoice.STATES, kinds=Payment.KINDS, vat_rates=VAT_RATES, day=day,
                           history=[history.describe(item) for item in changes], can_manage=can_manage(), sees_customers=current_user.can("comercial"), payment_form=form), form.status


@bp.route("/<int:invoice_id>/documento")
@login_required
@area_required("financas")
def document(invoice_id):
    return files.send(locked(invoice_id).file or abort(404))


@bp.route("/<int:invoice_id>/pagamentos", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def add_payment(invoice_id):
    invoice, day = locked(invoice_id), today()
    if invoice.voided_on:
        abort(409)
    form = Form({}, submitted(), invoice.version)
    kind, amount, note = form.choice("kind", Payment.KINDS), form.money("amount", required=True), form.text("note", 200)
    paid_on = form.day("paid_on", day - PAST, day)
    if amount == 0:
        form.fail("amount", "Indique um valor superior a zero.")
    if form.accepted(invoice.version):
        try:
            invoices.add_payment(invoice, kind, paid_on, amount, note, current_user, day)
            return done("Nota de crédito registada." if kind == Payment.CREDIT else "Pagamento registado.", invoice)
        except invoices.InvoiceError as error:
            form.fail("amount", str(error))
            flash("Reveja os campos assinalados.", "error")
    return _page(invoice, form)


@bp.route("/pagamentos/<int:payment_id>/apagar", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def remove_payment(payment_id):
    invoice = locked(db.get_or_404(Payment, payment_id).invoice_id)
    payment = db.session.get(Payment, payment_id, populate_existing=True) or abort(404)
    try:
        invoices.remove_payment(payment, today())
    except invoices.InvoiceError as error:
        flash(str(error), "error")
        return show_page(invoice)
    return done("Pagamento apagado.", invoice)


@bp.route("/<int:invoice_id>/anular", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def void(invoice_id):
    """Mark an invoice as voided in the certified program, or take that back."""
    invoice, day = locked(invoice_id), today()
    same_version(invoice)
    if invoice.payments:
        flash("Apague primeiro os pagamentos desta fatura.", "error")
        return show_page(invoice)
    restore = invoice.voided_on is not None
    if not restore:
        invoices.release_charges(invoice, day)
        notices.settle(f"invoice-late:{invoice.id}")
    history.save(invoice, voided_on=None if restore else day)
    return done("Fatura reposta." if restore else "Fatura anulada.", invoice)


@bp.route("/<int:invoice_id>/apagar", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def delete(invoice_id):
    """Only for a record created by mistake. The number becomes free again."""
    invoice, day = locked(invoice_id), today()
    same_version(invoice)
    if invoice.payments:
        flash("Apague primeiro os pagamentos desta fatura.", "error")
        return show_page(invoice)
    invoices.release_charges(invoice, day)
    stored = invoice.file
    history.record("apagou", invoice)
    notices.forget(f"invoice-late:{invoice.id}")
    db.session.delete(invoice)
    if stored:
        db.session.flush()
        db.session.delete(stored)
    db.session.commit()
    flash("Fatura apagada do registo.", "success")
    return redirect(url_for("invoices.index"))
