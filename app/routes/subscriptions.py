"""Plans, subscriptions, expected payments and recurring revenue."""
from datetime import timedelta
from types import SimpleNamespace

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db, history
from ..attendance_time import utc_now
from ..csv_files import csv_response, csv_text
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import Charge, Invoice, Organisation, Plan, RecordChange, Subscription, SubscriptionChange
from ..models.subscriptions import INTERVALS
from ..money import MAXIMUM, edit_money, format_money
from ..services import customers, notices, settings, subscriptions
from ..utils import area_required, today
from .customers import active, can_edit, submitted

bp = Blueprint("subscriptions", __name__, url_prefix="/subscricoes")

PAGE = 50
SEEN_BY = ("comercial", "financas")
STATES = {"": "Em vigor", **Subscription.STATES, "todas": "Todas"}
CHARGES = {"": "Por receber", "atraso": "Em atraso", "paga": "Pagas", "anulada": "Anuladas"}
CHARGE_COLUMNS = ("Organização", "Plano", "Início do período", "Fim do período", "Vencimento", "Valor sem IVA", "Estado", "Recebido em", "Nota")
OUTCOMES = {"prevista": "Por receber", "paga": "Recebido", "anulada": "Anulado"}
PER = {"mensal": "por mês", "trimestral": "por trimestre", "anual": "por ano"}
# Longest reach of a date typed by hand, before and after today.
PAST, AHEAD = timedelta(days=366 * 20), timedelta(days=366 * 3)


def can_charge():
    return can_edit() or current_user.can("financas", edit=True)


def can_invoice():
    return current_user.can("financas", edit=True)


def agreement(subscription_id, archived=False):
    """A subscription, locked after its organisation while this request changes it. Archived customers are for looking up only."""
    found = db.get_or_404(Subscription, subscription_id)
    if request.method == "POST":
        org_id = found.organisation_id
        for _attempt in range(2):
            db.session.get(Organisation, org_id, with_for_update={"key_share": True}, populate_existing=True)
            found = db.session.get(Subscription, subscription_id, with_for_update={"key_share": True}, populate_existing=True) or abort(404)
            if found.organisation_id == org_id:
                break
            org_id = found.organisation_id
            db.session.rollback()
    if found.organisation.archived_at and not archived:
        abort(409)
    return found


def same_version(item):
    if request.form.get("version", type=int) != item.version:
        abort(409)


def done(message, subscription_id, anchor=None):
    db.session.commit()
    flash(message, "success")
    return redirect(local_target(request.form.get("next"), url_for("subscriptions.show", subscription_id=subscription_id, _anchor=anchor)))


@bp.app_template_global()
def price(cents, interval):
    return f"{format_money(cents)} {_(PER[interval])}"


# ── Subscriptions ──

@bp.route("/")
@login_required
@area_required(*SEEN_BY)
def index():
    day = today()
    subscriptions.bring_up_to_date(day)
    chosen = request.args.get("estado", "")
    chosen = chosen if chosen in STATES else ""
    everything = subscriptions.all_subscriptions()
    rows = [SimpleNamespace(item=item, state=subscriptions.state_on(item, day), terms=subscriptions.terms_on(item, day) or item.changes[0],
                            next=next(iter(subscriptions.scheduled(item, day)), None), renewal=subscriptions.next_renewal(item, day))
            for item in everything]
    return render_template(
        "subscriptions/index.html", chosen=chosen, states=STATES, any_items=bool(rows), can_edit=can_edit(),
        rows=[row for row in rows if chosen == "todas" or (row.state == chosen if chosen else row.state != "cancelada")],
        attention=subscriptions.renewals(everything, day), yearly=sum(subscriptions.yearly_on(item, day) for item in everything),
        count=sum(row.state == "ativa" for row in rows), late=subscriptions.total(subscriptions.expected_payments(day, "atraso")),
        subscription_states=Subscription.STATES, actions=SubscriptionChange.ACTIONS)


@bp.route("/<int:subscription_id>")
@login_required
@area_required(*SEEN_BY)
def show(subscription_id):
    day = today()
    subscriptions.bring_up_to_date(day)
    item = db.session.get(Subscription, subscription_id, options=(
        db.joinedload(Subscription.organisation),
        db.selectinload(Subscription.changes).joinedload(SubscriptionChange.plan),
        db.selectinload(Subscription.changes).joinedload(SubscriptionChange.actor),
        db.selectinload(Subscription.charges).joinedload(Charge.invoice),
    ), populate_existing=True) or abort(404)
    state = subscriptions.state_on(item, day)
    changed = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter(db.or_(
        db.and_(RecordChange.kind == "subscription", RecordChange.record_id == item.id),
        db.and_(RecordChange.kind == "charge", RecordChange.record_id.in_([charge.id for charge in item.charges])))).order_by(RecordChange.id.desc())
    renewal = subscriptions.next_renewal(item, day) if state != "teste" else None
    return render_template(
        "subscriptions/show.html", subscription=item, state=state, states=Subscription.STATES, day=day, renewal=renewal,
        terms=subscriptions.terms_on(item, day) or item.changes[0], last=item.changes[-1], actions=SubscriptionChange.ACTIONS,
        scheduled=subscriptions.scheduled(item, day), last_state=item.changes[-1].state, paid=subscriptions.last_paid_period(item),
        history=[history.describe(entry) for entry in changed.limit(100)], charge_states=Charge.STATES,
        can_edit=can_edit() and not item.organisation.archived_at, can_charge=can_charge(), can_invoice=can_invoice(), sees_customers=current_user.can("comercial"))


def _plans(*current):
    """Plans on offer with their prices in the label, keeping whichever is already in use."""
    found = Plan.query.filter(Plan.archived_at.is_(None)).order_by(Plan.name, Plan.id).all()
    found += [plan for plan in current if plan not in found]
    return [SimpleNamespace(id=plan.id, plan=plan, name=f"{plan.name} · " + " · ".join(price(cents, interval) for interval, cents in plan.prices.items()))
            for plan in found]


def _read_terms(form, plans, last=None):
    """The plan, quantity and price typed. Without a price, the agreed one stays while plan and period are the same."""
    chosen, interval = form.record("plan_id", plans, required=True), form.choice("interval", INTERVALS)
    quantity, unit, discount = form.integer("quantity", 1, 100000), form.money("unit"), form.percent("discount")
    plan = chosen and chosen.plan
    if unit is None and plan and interval and "unit" not in form.errors:
        kept = last is not None and (last.plan_id, last.interval) == (plan.id, interval)
        unit = last.unit_cents if kept else plan.prices.get(interval)
        if unit is None:
            form.fail("unit", "Este plano não tem preço para esta periodicidade. Indique o preço.")
    if form.errors:
        return None
    terms = SimpleNamespace(plan=plan, interval=interval, quantity=quantity, unit_cents=unit, discount_points=discount)
    if subscriptions.period_amount(quantity, unit, discount) > MAXIMUM:
        form.fail("quantity", "O valor é demasiado alto.")
    return terms


def _terms_shown(terms):
    return {"plan_id": terms.plan_id, "interval": terms.interval, "quantity": terms.quantity,
            "discount": edit_money(terms.discount_points) if terms.discount_points else ""}


def _read_conditions(form):
    return {"term_months": form.integer("term_months", 1, 120), "notice_days": form.integer("notice_days", 0, 365),
            "payment_days": form.integer("payment_days", 0, 365), "charges_from": form.date("charges_from"), "note": form.text("note", 1000)}


@bp.route("/nova", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def new():
    day = today()
    plans, organisations = _plans(), customers.search().with_entities(Organisation.id, Organisation.name).all()
    form = Form({"organisation_id": request.args.get("organizacao", type=int), "interval": "mensal", "quantity": 1, "starts_on": day,
                 **{name: settings.get(f"subscriptions.{name}") for name in ("term_months", "notice_days", "payment_days")}}, submitted())
    if form.submitted is not None:
        chosen = form.record("organisation_id", organisations, required=True)
        starts_on, trial_ends_on = form.day("starts_on", day - PAST, day + AHEAD), form.date("trial_ends_on")
        if starts_on and trial_ends_on:
            if trial_ends_on < starts_on:
                form.fail("trial_ends_on", "O fim do teste não pode ser anterior ao início.")
            elif trial_ends_on > starts_on + AHEAD:
                form.fail("trial_ends_on", "Indique uma data entre {first} e {last}.", first=starts_on.strftime("%d/%m/%Y"), last=(starts_on + AHEAD).strftime("%d/%m/%Y"))
        conditions, terms = _read_conditions(form), _read_terms(form, plans)
        if form.accepted():
            organisation = active(chosen.id)
            item = Subscription(organisation=organisation, trial_ends_on=trial_ends_on, **conditions)
            db.session.add(item)
            db.session.flush()
            subscriptions.add_change(item, SubscriptionChange.TRIAL if trial_ends_on else SubscriptionChange.START, starts_on, terms)
            history.record("criou", item)
            message = _("Subscrição guardada.") + ("" if trial_ends_on else customers.becomes_customer(organisation))
            return done(message, item.id)
    return render_template("subscriptions/new.html", form=form, plans=plans, organisations=organisations, intervals=INTERVALS,
                           back=local_target(request.values.get("next"), url_for("subscriptions.index"))), form.status


def _renewal_on(item, day):
    found = subscriptions.renewals([item], day)
    return found[0].on if found else None


def _settle_renewal(item, previous_on, day):
    current_on = _renewal_on(item, day)
    if current_on is None:
        notices.settle(f"renewal:{item.id}")
    elif previous_on and previous_on != current_on:
        notices.settle(f"renewal:{item.id}:{previous_on}")


@bp.route("/<int:subscription_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def edit(subscription_id):
    """Conditions that do not change the price: length, notice, payment deadline and notes."""
    item = agreement(subscription_id)
    names = ("term_months", "notice_days", "payment_days", "charges_from", "note", "trial_ends_on")
    form = Form({name: getattr(item, name) for name in names}, submitted(), item.version)
    in_trial = item.changes[-1].action == SubscriptionChange.TRIAL
    if form.submitted is not None:
        values = _read_conditions(form)
        if in_trial:
            starts_on = item.changes[0].effective_on
            values["trial_ends_on"] = form.day("trial_ends_on", starts_on, starts_on + AHEAD)
        if form.accepted(item.version):
            day = today()
            previous_on = _renewal_on(item, day)
            history.save(item, **values)
            db.session.flush()
            subscriptions.sync_charges(item, day)
            _settle_renewal(item, previous_on, day)
            return done("Condições guardadas.", item.id)
    return render_template("subscriptions/edit.html", form=form, subscription=item, in_trial=in_trial,
                           back=url_for("subscriptions.show", subscription_id=item.id)), form.status


STEPS = {
    # Address: action, heading, states it starts from, button.
    "alterar": (SubscriptionChange.CHANGE, "Alterar plano, quantidade ou preço", ("ativa",), "Guardar alteração"),
    "converter": (SubscriptionChange.CONVERT, "Passar a subscrição paga", ("teste",), "Passar a paga"),
    "pausar": (SubscriptionChange.PAUSE, "Pausar subscrição", ("ativa",), "Pausar"),
    "retomar": (SubscriptionChange.RESUME, "Retomar subscrição", ("pausada",), "Retomar"),
    "cancelar": (SubscriptionChange.CANCEL, "Cancelar subscrição", ("ativa", "teste", "pausada"), "Cancelar subscrição"),
}
STEP_DONE = {"alterar": "Alteração guardada.", "converter": "A subscrição passou a paga.", "pausar": "Pausa marcada.",
             "retomar": "Retoma marcada.", "cancelar": "Cancelamento marcado."}


@bp.route("/<int:subscription_id>/<any(alterar,converter,pausar,retomar,cancelar):step>", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def change(subscription_id, step):
    action, heading, states, button = STEPS[step]
    item, day = agreement(subscription_id), today()
    last = item.changes[-1]
    if last.state not in states:
        flash("A última alteração marcada já não permite este passo. Desfaça-a primeiro, se for o caso.", "error")
        return redirect(url_for("subscriptions.show", subscription_id=item.id))
    with_terms = action in (SubscriptionChange.CHANGE, SubscriptionChange.CONVERT, SubscriptionChange.RESUME)
    # While periods are being charged, changes start with a period. Otherwise any day will do.
    days = subscriptions.change_days(item, day, include_last=action == SubscriptionChange.CHANGE)
    first = last.effective_on + timedelta(days=0 if action == SubscriptionChange.CHANGE else 1)
    usual = subscriptions.usual_day(days, day)
    if not last.amount_cents:
        after_trial = item.trial_ends_on + timedelta(days=1) if action == SubscriptionChange.CONVERT else day
        usual = max(day, first, after_trial)
    form = Form({"effective_on": usual, **_terms_shown(last)}, submitted(), item.version)
    plans = _plans(last.plan) if with_terms else []
    if form.submitted is not None:
        if last.amount_cents:
            options = {value.isoformat(): value for value in days}
            effective_on = options.get(form.choice("effective_on", options))
        else:
            effective_on = form.day("effective_on", first, max(day, first) + AHEAD)
        terms = _read_terms(form, plans, last) if with_terms else last
        reason = form.text("reason", 500, required=action in (SubscriptionChange.CHANGE, SubscriptionChange.PAUSE, SubscriptionChange.CANCEL))
        if form.accepted(item.version):
            subscriptions.add_change(item, action, effective_on, terms, reason)
            if action in (SubscriptionChange.CONVERT, SubscriptionChange.PAUSE, SubscriptionChange.CANCEL):
                notices.settle(f"renewal:{item.id}")
            message = _(STEP_DONE[step]) + (customers.becomes_customer(item.organisation) if action == SubscriptionChange.CONVERT else "")
            return done(message, item.id)
    return render_template("subscriptions/change.html", form=form, subscription=item, step=step, heading=_(heading), button=_(button), last=last,
                           with_terms=with_terms, plans=plans, intervals=INTERVALS, days=days, charging=bool(last.amount_cents), day=day,
                           back=url_for("subscriptions.show", subscription_id=item.id)), form.status


@bp.route("/<int:subscription_id>/desfazer", methods=["POST"])
@login_required
@area_required("comercial", edit=True)
def undo(subscription_id):
    item = agreement(subscription_id)
    same_version(item)
    day = today()
    previous_on = _renewal_on(item, day)
    try:
        subscriptions.undo_last(item)
    except subscriptions.SubscriptionError as error:
        flash(str(error), "error")
        return redirect(url_for("subscriptions.show", subscription_id=item.id))
    _settle_renewal(item, previous_on, day)
    return done("Última alteração desfeita.", item.id)


@bp.route("/<int:subscription_id>/renovacao", methods=["POST"])
@login_required
@area_required("comercial", edit=True)
def confirm_renewal(subscription_id):
    """Somebody dealt with the next renewal, so it stops asking for attention."""
    item = agreement(subscription_id)
    same_version(item)
    renewal = subscriptions.next_renewal(item, today())
    if renewal is None or request.args.get("data") != renewal.isoformat():
        abort(409)
    history.save(item, renewal_confirmed_on=renewal)
    notices.settle(f"renewal:{item.id}")
    return done(_("Renovação de {date} confirmada.", date=renewal.strftime("%d/%m/%Y")), item.id)


@bp.route("/<int:subscription_id>/apagar", methods=["POST"])
@login_required
@area_required("comercial", edit=True)
def delete(subscription_id):
    """Only for a subscription created by mistake. One that was ever paid is cancelled instead."""
    item = agreement(subscription_id)
    same_version(item)
    if subscriptions.last_paid_period(item) or Invoice.query.filter_by(subscription_id=item.id).first():
        flash("Já há faturas ou pagamentos ligados a esta subscrição. Cancele-a em vez de a apagar.", "error")
        return redirect(url_for("subscriptions.show", subscription_id=item.id))
    history.record("apagou", item)
    notices.forget(f"renewal:{item.id}", *(f"charge-late:{charge.id}" for charge in item.charges))
    db.session.delete(item)
    db.session.commit()
    flash("Subscrição apagada.", "success")
    return redirect(url_for("subscriptions.index"))


# ── Expected payments ──

@bp.route("/pagamentos")
@login_required
@area_required(*SEEN_BY)
def charges():
    day = today()
    subscriptions.bring_up_to_date(day)
    state = request.args.get("estado", "")
    state = state if state in CHARGES else ""
    query = subscriptions.expected_payments(day, state)
    return render_template("subscriptions/charges.html", page=query.paginate(per_page=PAGE, error_out=False), state=state, states=CHARGES, day=day,
                           total=subscriptions.total(query), late=subscriptions.total(subscriptions.expected_payments(day, "atraso")),
                           any_items=Charge.query.first() is not None, charge_states=Charge.STATES, can_charge=can_charge(), can_invoice=can_invoice())


@bp.route("/pagamentos/exportar")
@login_required
@area_required(*SEEN_BY)
def export_charges():
    day, state = today(), request.args.get("estado", "")
    subscriptions.bring_up_to_date(day)
    rows = ([csv_text(item.subscription.organisation.name), csv_text(item.subscription.title), item.period_start.isoformat(), item.period_end.isoformat(), item.due_on.isoformat(),
             edit_money(item.amount_cents), _(Charge.STATES[item.state(day)]), item.paid_on.isoformat() if item.paid_on else "", csv_text(item.note)]
            for item in subscriptions.expected_payments(day, state if state in CHARGES else ""))
    return csv_response(f"pagamentos-{day}", [_(name) for name in CHARGE_COLUMNS], rows)


def payment(charge_id):
    """An expected payment, read again after its subscription is locked. A former customer can still pay."""
    agreement(db.get_or_404(Charge, charge_id).subscription_id, archived=True)
    return db.session.get(Charge, charge_id, populate_existing=True) or abort(404)


def _paid(message, item):
    db.session.flush()
    if item.settled:
        notices.settle(f"charge-late:{item.id}")
    subscriptions.sync_charges(item.subscription, today())
    return done(message, item.subscription_id, "pagamentos")


@bp.route("/pagamentos/<int:charge_id>/recebido", methods=["POST"])
@login_required
@area_required(*SEEN_BY, edit=True)
def mark_paid(charge_id):
    item = payment(charge_id)
    same_version(item)
    if item.settled:
        abort(409)
    history.save(item, paid_on=today())
    return _paid("Pagamento marcado como recebido hoje.", item)


@bp.route("/pagamentos/<int:charge_id>/editar", methods=["GET", "POST"])
@login_required
@area_required(*SEEN_BY, edit=True)
def edit_charge(charge_id):
    item, day = payment(charge_id), today()
    if item.invoice_id:
        # What is received for an invoice is recorded there.
        return redirect(url_for("invoices.show", invoice_id=item.invoice_id)) if current_user.can("financas") else abort(409)
    state = "anulada" if item.voided_on else "paga" if item.paid_on else "prevista"
    form = Form({"state": state, "paid_on": item.paid_on or day, "note": item.note}, submitted(), item.version)
    if form.submitted is not None:
        state, note = form.choice("state", OUTCOMES), form.text("note", 200)
        paid_on = form.day("paid_on", item.period_start - PAST, day) if state == "paga" else None
        if state == "anulada" and not note:
            form.fail("note", "Explique porque não é para receber.")
        if form.accepted(item.version):
            history.save(item, paid_on=paid_on, voided_on=(item.voided_on or day) if state == "anulada" else None, note=note)
            return _paid("Pagamento guardado.", item)
    return render_template("subscriptions/charge.html", form=form, charge=item, options=OUTCOMES,
                           back=local_target(request.values.get("next"), url_for("subscriptions.show", subscription_id=item.subscription_id))), form.status


# ── Revenue ──

@bp.route("/receita")
@login_required
@area_required(*SEEN_BY)
def revenue():
    day = today()
    everything = subscriptions.all_subscriptions()
    states = [subscriptions.state_on(item, day) for item in everything]
    return render_template(
        "subscriptions/revenue.html", day=day, any_items=bool(everything), yearly=sum(subscriptions.yearly_on(item, day) for item in everything),
        paying=sum(subscriptions.yearly_on(item, day) > 0 for item in everything), trials=states.count("teste"),
        past=subscriptions.revenue(everything, day), future=subscriptions.forecast(everything, day))


# ── Plans ──

@bp.route("/planos")
@login_required
@area_required(*SEEN_BY)
def plans():
    day = today()
    in_use = [subscriptions.terms_on(item, day) for item in subscriptions.all_subscriptions()]
    in_use = [terms.plan_id for terms in in_use if terms and terms.state != "cancelada"]
    return render_template("subscriptions/plans.html", plans=Plan.query.order_by(Plan.archived_at.is_not(None), Plan.name, Plan.id).all(),
                           in_use=in_use, can_edit=can_edit())


def _locked_plan(plan_id):
    return db.session.get(Plan, plan_id, with_for_update={"key_share": True} if request.method == "POST" else None, populate_existing=True) or abort(404)


@bp.route("/planos/novo", methods=["GET", "POST"])
@bp.route("/planos/<int:plan_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def edit_plan(plan_id=None):
    plan = _locked_plan(plan_id) if plan_id else None
    prices = {"monthly": "monthly_cents", "quarterly": "quarterly_cents", "yearly": "yearly_cents"}
    initial = {"name": plan.name, "description": plan.description, **{name: edit_money(getattr(plan, column)) for name, column in prices.items()}} if plan else {}
    form = Form(initial, submitted(), plan and plan.version)
    if form.submitted is not None:
        values = {"name": form.text("name", 120, required=True), "description": form.text("description", 500),
                  **{column: form.money(name) for name, column in prices.items()}}
        if not form.errors and all(values[column] is None for column in prices.values()):
            form.fail("monthly", "Indique pelo menos um preço.")
        if form.accepted(plan and plan.version):
            history.save(plan or Plan(), **values)
            db.session.commit()
            flash("Plano guardado. As subscrições existentes mantêm o preço acordado." if plan else "Plano guardado.", "success")
            return redirect(url_for("subscriptions.plans"))
    return render_template("subscriptions/plan.html", form=form, plan=plan, back=url_for("subscriptions.plans")), form.status


@bp.route("/planos/<int:plan_id>/arquivar", methods=["POST"])
@login_required
@area_required("comercial", edit=True)
def archive_plan(plan_id):
    plan = _locked_plan(plan_id)
    same_version(plan)
    restore = plan.archived_at is not None
    plan.archived_at = None if restore else utc_now()
    history.record("reativou" if restore else "arquivou", plan)
    db.session.commit()
    flash("Plano reativado." if restore else "Plano arquivado. Deixa de aparecer em novas subscrições.", "success")
    return redirect(url_for("subscriptions.plans"))
