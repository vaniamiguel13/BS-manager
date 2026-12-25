"""Costs: what people ask to be repaid and what the company pays directly."""
from datetime import timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db, files, history
from ..csv_files import csv_response, csv_text
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import BankLine, Expense, Grant, GrantLine, Project, RecordChange, TravelRate
from ..models.finance import VAT_RATES, ExpenseCategory
from ..money import MAXIMUM, edit_money, format_money, vat_within
from ..services import bank, expenses, notices, projects, settings
from ..utils import area_required, parse_date, today
from .customers import submitted
from .subscriptions import same_version

bp = Blueprint("expenses", __name__, url_prefix="/despesas")

PAGE = 50
PAST = timedelta(days=366 * 5)
STATES = {"": "Em vigor", **Expense.STATES}
EXPORT_COLUMNS = ("Data", "Tipo", "Descrição", "Fornecedor", "Categoria", "Projeto", "Total", "IVA", "Estado", "Vencimento", "Pago em", "Pessoa")


def can_manage():
    return current_user.can("financas", edit=True)


def expense_or_404(expense_id):
    """An expense this person may see, locked while the request changes it."""
    found = db.session.get(Expense, expense_id, with_for_update={"key_share": True} if request.method == "POST" else None, populate_existing=True) or abort(404)
    if not expenses.sees(current_user, found):
        abort(403)
    return found


def done(message, expense, anchor=None):
    db.session.commit()
    flash(message, "success")
    return redirect(local_target(request.form.get("next"), url_for("expenses.show", expense_id=expense.id, _anchor=anchor)))


def read_amounts(form):
    """The total paid and the VAT inside it."""
    total, rate = form.money("total", required=True), form.choice("vat_rate", VAT_RATES)
    if total == 0:
        form.fail("total", "Indique um valor superior a zero.")
    vat = form.money("vat", required=True) if rate == "outra" else None
    if None not in (total, vat) and vat > total:
        form.fail("vat", "O IVA não pode ser maior do que o total.")
    if rate not in (None, "outra") and total is not None:
        vat = vat_within(total, int(rate))
    return {"total_cents": total, "vat_rate": rate, "vat_cents": vat}


def shown_amounts(item):
    return {"total": edit_money(item.total_cents), "vat_rate": item.vat_rate, "vat": edit_money(item.vat_cents) if item.vat_rate == "outra" else ""}


def _grant_lines(current=None):
    """Budget lines of open grants, by grant."""
    found = GrantLine.query.join(Grant).filter(db.or_(Grant.archived_at.is_(None), GrantLine.id == (current or 0))) \
        .options(db.contains_eager(GrantLine.grant)).order_by(Grant.name, GrantLine.id).all()
    return {str(line.id): f"{line.grant.name} · {line.name}" for line in found}


def project_choices(*current):
    return projects.choices(*current, finance=True)


def _read_labels(form, categories, lines, offered, total):
    """What the expense is for. Only the part a grant accepts counts towards it."""
    values = {"category": form.choice("category", categories), "project": form.record("project_id", offered), "grant_line": None, "eligible_cents": None}
    if line := form.choice("grant_line_id", lines, required=False):
        values["grant_line"], values["eligible_cents"] = db.session.get(GrantLine, int(line)), form.money("eligible")
        if None not in (values["eligible_cents"], total) and values["eligible_cents"] > total:
            form.fail("eligible", "Não pode ser maior do que o total.")
    return values


def _warn(expense):
    """Say when an expense brings a budget close to its limit or past it."""
    for item in expenses.budgets_of(expense):
        if item.level:
            message = "O orçamento de {title} foi ultrapassado: {percent}% usado." if item.level == "over" else "O orçamento de {title} está quase no limite: {percent}% usado."
            title = _(item.budget.title) if item.budget.category else item.budget.title
            flash(_(message, title=title, percent=item.percent), "info")


# ── What each person asks to be repaid ──

@bp.route("/")
@login_required
def index():
    mine = Expense.query.filter(Expense.person_id == current_user.id, Expense.kind != Expense.COMPANY)
    waiting = expenses.total(mine.filter(Expense.status == Expense.PENDING))
    repay = expenses.total(mine.filter(Expense.status == Expense.APPROVED, Expense.paid_on.is_(None)))
    page = mine.options(db.joinedload(Expense.project)).order_by(Expense.spent_on.desc(), Expense.id.desc()).paginate(per_page=PAGE, error_out=False)
    return render_template("expenses/index.html", page=page, waiting=waiting, repay=repay, day=today(), states=Expense.STATES, categories=ExpenseCategory.names(),
                           has_rates=TravelRate.query.filter(TravelRate.archived_at.is_(None)).first() is not None)


def _claim_page(form, expense, heading, travel, **values):
    back = url_for("expenses.show", expense_id=expense.id) if expense else url_for("expenses.index")
    return render_template("form.html", form=form, heading=heading, part="expenses/_travel.html" if travel else "expenses/_claim.html", upload=True,
                           button=_("Guardar") if expense else _("Enviar para aprovação"), back=local_target(request.values.get("next"), back), expense=expense,
                           vat_rates=VAT_RATES, suppliers=expenses.suppliers(), **values), form.status


def _save_claim(form, expense, kind, values, stored):
    new = expense is None
    replaced = expense.file if expense and stored else None
    expense = expense or Expense(kind=kind, person_id=current_user.id, status=Expense.PENDING)
    if stored:
        values["file"] = stored
    history.save(expense, **values)
    if replaced:
        db.session.flush()
        db.session.delete(replaced)
    if new:
        db.session.flush()
        expenses.claimed(expense)
    return done("Despesa guardada.", expense)


def _own_claim(expense_id, kind):
    expense = expense_or_404(expense_id)
    if expense.kind != kind:
        abort(404)
    if not expenses.may_edit(current_user, expense):
        abort(409 if expense.person_id == current_user.id else 403)
    return expense


@bp.route("/nova", methods=["GET", "POST"])
@bp.route("/<int:expense_id>/editar", methods=["GET", "POST"])
@login_required
@files.accepts_upload()
def edit(expense_id=None):
    expense = _own_claim(expense_id, Expense.CLAIM) if expense_id else None
    offered, categories = project_choices(expense and expense.project), ExpenseCategory.offered(expense and expense.category)
    initial = {name: getattr(expense, name) for name in ("description", "supplier", "category", "project_id", "spent_on")} | shown_amounts(expense) if expense else \
        {"spent_on": today(), "vat_rate": settings.get(settings.VAT_RATE)}
    form = Form(initial, submitted(), expense and expense.version)
    if form.submitted is not None:
        values = {"description": form.text("description", 200, required=True), "supplier": form.text("supplier", 200), "project": form.record("project_id", offered),
                  "category": form.choice("category", categories), "spent_on": form.day("spent_on", today() - PAST, today()), **read_amounts(form)}
        stored = files.read_upload(form, "file", required=False)
        if form.accepted(expense and expense.version):
            return _save_claim(form, expense, Expense.CLAIM, values, stored)
    return _claim_page(form, expense, _("Editar despesa") if expense else _("Pedir reembolso"), travel=False, projects=offered, categories=categories)


@bp.route("/deslocacao", methods=["GET", "POST"])
@bp.route("/<int:expense_id>/deslocacao", methods=["GET", "POST"])
@login_required
@files.accepts_upload()
def travel(expense_id=None):
    expense = _own_claim(expense_id, Expense.TRAVEL) if expense_id else None
    offered = project_choices(expense and expense.project)
    rates = TravelRate.query.filter(db.or_(TravelRate.archived_at.is_(None), TravelRate.id == (expense.travel_rate_id if expense else 0))).order_by(TravelRate.name).all()
    initial = {"description": expense.description, "project_id": expense.project_id, "spent_on": expense.spent_on, "rate_id": expense.travel_rate_id,
               "units": edit_money(expense.travel_units)} if expense else {"spent_on": today()}
    form = Form(initial, submitted(), expense and expense.version)
    if form.submitted is not None:
        rate, units = form.record("rate_id", rates, required=True), form.quantity("units")
        values = {"description": form.text("description", 200, required=True), "project": form.record("project_id", offered), "category": ExpenseCategory.TRAVEL,
                  "spent_on": form.day("spent_on", today() - PAST, today()), "vat_rate": "0", "vat_cents": 0}
        cents = (expense.travel_cents if expense and expense.travel_rate_id == rate.id else rate.cents) if rate else None
        total = max(1, (units * cents + 50) // 100) if None not in (units, cents) else None
        if total is not None and total > MAXIMUM:
            form.fail("units", "O valor é demasiado alto.")
        stored = files.read_upload(form, "file", required=False)
        if form.accepted(expense and expense.version):
            values |= {"travel_rate": rate, "travel_units": units, "travel_cents": cents, "total_cents": total}
            return _save_claim(form, expense, Expense.TRAVEL, values, stored)
    return _claim_page(form, expense, _("Editar deslocação") if expense else _("Nova deslocação"), travel=True, projects=offered,
                       rates={str(rate.id): f"{rate.name} · {format_money(rate.cents)} / {_('km') if rate.unit == 'km' else _('dia')}" for rate in rates})


@bp.route("/<int:expense_id>")
@login_required
def show(expense_id):
    expense, day = expense_or_404(expense_id), today()
    changes = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter_by(kind="expense", record_id=expense.id).order_by(RecordChange.id.desc())
    return render_template(
        "expenses/show.html", expense=expense, state=expense.state(day), states=Expense.STATES, kinds=Expense.KINDS, categories=ExpenseCategory.names(), vat_rates=VAT_RATES,
        history=[history.describe(item) for item in changes], can_edit=expenses.may_edit(current_user, expense), can_decide=expenses.may_decide(current_user, expense),
        can_manage=can_manage(), sees_finance=current_user.can("financas"), mine=expense.is_claim and expense.person_id == current_user.id, day=day,
        budgets=expenses.budgets_of(expense) if current_user.can("financas") else [])


@bp.route("/<int:expense_id>/documento")
@login_required
def receipt(expense_id):
    return files.send(expense_or_404(expense_id).file or abort(404))


@bp.route("/<int:expense_id>/cancelar", methods=["POST"])
@login_required
def cancel(expense_id):
    """Withdraw a claim, or remove a company expense recorded by mistake. The record stays."""
    expense = expense_or_404(expense_id)
    if not expenses.may_edit(current_user, expense):
        abort(409 if expense.person_id == current_user.id else 403)
    same_version(expense)
    if expense.bank_line:
        flash("Esta despesa está ligada a um movimento do banco. Desligue-o primeiro.", "error")
        return redirect(url_for("expenses.show", expense_id=expense.id))
    history.save(expense, status=Expense.CANCELLED, paid_on=None)
    notices.settle(f"expense:{expense.id}", f"bill:{expense.id}")
    return done("Despesa cancelada.", expense)


# ── Finance ──

@bp.route("/<int:expense_id>/decidir", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def decide(expense_id):
    expense, note = expense_or_404(expense_id), request.form.get("note", "").strip()
    if not expenses.may_decide(current_user, expense):
        abort(403 if expense.person_id == current_user.id else 409)
    same_version(expense)
    decision = request.form.get("decision")
    if decision not in ("aprovar", "rejeitar") or len(note) > 500:
        abort(400)
    if decision == "rejeitar" and not note:
        flash("Escreva o motivo para rejeitar.", "error")
        return redirect(url_for("expenses.show", expense_id=expense.id))
    expenses.decide(expense, decision == "aprovar", note)
    db.session.flush()
    if decision == "aprovar":
        _warn(expense)
    return done("Despesa aprovada." if decision == "aprovar" else "Despesa rejeitada.", expense)


@bp.route("/<int:expense_id>/pagamento", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def pay(expense_id):
    """Record the day it was paid, or take that back."""
    expense = expense_or_404(expense_id)
    same_version(expense)
    if expense.status != Expense.APPROVED:
        abort(409)
    if expense.paid_on:
        if expense.bank_line:
            flash("Esta despesa está ligada a um movimento do banco. Desligue-o primeiro.", "error")
            return redirect(url_for("expenses.show", expense_id=expense.id))
        history.save(expense, paid_on=None)
        return done("Pagamento retirado.", expense)
    raw_paid = request.form.get("paid_on")
    paid_on = parse_date(raw_paid) if raw_paid else today()
    if paid_on is None or not today() - PAST <= paid_on <= today():
        flash("A data não pode ser no futuro." if paid_on and paid_on > today() else "Indique uma data válida.", "error")
        return redirect(url_for("expenses.show", expense_id=expense.id))
    history.save(expense, paid_on=paid_on)
    expenses.repaid(expense)
    return done("Despesa marcada como paga.", expense)


@bp.route("/<int:expense_id>/classificar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
def classify(expense_id):
    """Finance sorts a claim without changing what the person asked for."""
    expense = expense_or_404(expense_id)
    if not expense.is_claim or expense.status not in (Expense.PENDING, Expense.APPROVED):
        abort(409)
    lines, offered, categories = _grant_lines(expense.grant_line_id), project_choices(expense.project), ExpenseCategory.offered(expense.category)
    form = Form({"category": expense.category, "project_id": expense.project_id, "grant_line_id": expense.grant_line_id, "eligible": edit_money(expense.eligible_cents)},
                submitted(), expense.version)
    if form.submitted is not None:
        values = _read_labels(form, categories, lines, offered, expense.total_cents)
        if form.accepted(expense.version):
            history.save(expense, **values)
            return done("Despesa guardada.", expense)
    return render_template("form.html", form=form, heading=_("Classificar despesa"), subtitle=f"{expense.person.name} · {expense.description}", part="expenses/_labels.html",
                           back=url_for("expenses.show", expense_id=expense.id), categories=categories, projects=offered, grant_lines=lines), form.status


def _company_filters():
    state, category = request.args.get("estado", ""), request.args.get("categoria", "")
    return {"state": state if state in STATES else "", "category": category if category in ExpenseCategory.names() else "", "project_id": request.args.get("projeto", type=int),
            "first": parse_date(request.args.get("de")), "last": parse_date(request.args.get("ate"))}


@bp.route("/empresa")
@login_required
@area_required("financas")
def company():
    day = today()
    expenses.bring_up_to_date(day)
    filters = _company_filters()
    found = expenses.query(day=day, **filters)
    pending = Expense.query.filter(Expense.status == Expense.PENDING, Expense.person_id != current_user.id).options(db.joinedload(Expense.person)) \
        .order_by(Expense.created_at).all() if can_manage() else []
    used = Project.query.filter(Project.id.in_(db.select(Expense.project_id).where(Expense.project_id.is_not(None)))).order_by(Project.name_key).all()
    return render_template("expenses/company.html", page=found.paginate(per_page=PAGE, error_out=False), total=expenses.total(found), filters=filters, states=STATES,
                           expense_states=Expense.STATES, categories=ExpenseCategory.names(), kinds=Expense.KINDS, projects=used, pending=pending, day=day,
                           can_manage=can_manage(), any_items=Expense.query.first() is not None)


@bp.route("/empresa/exportar")
@login_required
@area_required("financas")
def export():
    day, names = today(), ExpenseCategory.names()
    rows = ([item.spent_on.isoformat(), _(Expense.KINDS[item.kind]), csv_text(item.description), csv_text(item.supplier), csv_text(_(names[item.category])), csv_text(item.project.name if item.project else ""),
             edit_money(item.total_cents), edit_money(item.vat_cents), _(Expense.STATES[item.state(day)]), item.due_on.isoformat() if item.due_on else "",
             item.paid_on.isoformat() if item.paid_on else "", csv_text(item.person.name)] for item in expenses.query(day=day, **_company_filters()))
    return csv_response(f"despesas-{day}", [_(name) for name in EXPORT_COLUMNS], rows)


@bp.route("/empresa/nova", methods=["GET", "POST"])
@bp.route("/empresa/<int:expense_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
@files.accepts_upload()
def edit_company(expense_id=None):
    day, expense, line = today(), expense_or_404(expense_id) if expense_id else None, None
    if expense:
        if expense.kind != Expense.COMPANY:
            abort(404)
        if expense.status != Expense.APPROVED:
            abort(409)
        initial = {name: getattr(expense, name) for name in ("description", "supplier", "category", "project_id", "spent_on", "due_on", "paid_on", "grant_line_id")}
        initial |= shown_amounts(expense) | {"eligible": edit_money(expense.eligible_cents)}
    else:
        initial = {"spent_on": day, "vat_rate": settings.get(settings.VAT_RATE)}
        # A movement of the bank statement can start a new expense, already paid.
        line_id = request.values.get("linha", type=int)
        if line_id:
            line = db.session.get(BankLine, line_id, with_for_update=True if request.method == "POST" else None, populate_existing=True)
            if line is None or line.amount_cents >= 0 or line.state != "porconferir":
                abort(409)
            initial |= {"description": line.description[:200], "spent_on": line.booked_on, "paid_on": line.booked_on, "total": edit_money(-line.amount_cents)}
    lines, offered = _grant_lines(expense and expense.grant_line_id), project_choices(expense and expense.project)
    categories = ExpenseCategory.offered(expense and expense.category)
    form = Form(initial, submitted(), expense and expense.version)
    if form.submitted is not None:
        amounts = read_amounts(form)
        values = {"description": form.text("description", 200, required=True), "supplier": form.text("supplier", 200), **amounts,
                  "spent_on": form.day("spent_on", day - PAST, day + timedelta(days=366)), "due_on": form.date("due_on"), "paid_on": form.date("paid_on"),
                  **_read_labels(form, categories, lines, offered, amounts["total_cents"])}
        if values["paid_on"] and values["paid_on"] > day:
            form.fail("paid_on", "A data não pode ser no futuro.")
        if values["paid_on"] is None and values["due_on"] is None:
            values["due_on"] = values["spent_on"]
        matched = line or (expense and expense.bank_line)
        if matched and not form.errors and (values["total_cents"] != -matched.amount_cents or values["paid_on"] is None):
            form.fail("total", "O total e a data de pagamento têm de corresponder ao movimento do banco.")
        stored = files.read_upload(form, "file", required=False)
        if form.accepted(expense and expense.version):
            replaced = expense.file if expense and stored else None
            previous_due = expense.due_on if expense else None
            if stored:
                values["file"] = stored
            expense = expense or Expense(kind=Expense.COMPANY, status=Expense.APPROVED, person_id=current_user.id)
            history.save(expense, **values)
            if replaced:
                db.session.flush()
                db.session.delete(replaced)
            if line:
                bank.match(line, "expense", expense, current_user, day)
            elif expense.paid_on:
                expenses.repaid(expense)
            elif expense.due_on is None or expense.due_on > day + timedelta(days=7):
                notices.settle(f"bill:{expense.id}")
            elif previous_due and previous_due != expense.due_on:
                notices.settle(f"bill:{expense.id}:{previous_due}")
            _warn(expense)
            return done("Despesa guardada.", expense)
    return render_template("form.html", form=form, heading=_("Editar despesa") if expense else _("Nova despesa da empresa"), part="expenses/_company.html", upload=True,
                           back=local_target(request.values.get("next"), url_for("expenses.show", expense_id=expense.id) if expense else url_for("expenses.company")),
                           expense=expense, line=line, categories=categories, vat_rates=VAT_RATES, projects=offered, suppliers=expenses.suppliers(),
                           grant_lines=lines), form.status
