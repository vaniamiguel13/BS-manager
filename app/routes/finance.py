"""The month in numbers, budgets, grants, repeating costs, travel rates and the bank statement."""
from datetime import timedelta

from flask import Blueprint, Response, abort, redirect, render_template, request, stream_with_context, url_for
from flask_login import current_user, login_required

from .. import db, files, history
from ..attendance_time import utc_now
from ..csv_files import decode
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import BankLine, Budget, Expense, Grant, GrantDeadline, GrantLine, Invoice, Payment, RecurringCost, TravelRate
from ..models.customers import search_key
from ..models.finance import VAT_RATES, ExpenseCategory
from ..models.subscriptions import INTERVALS
from ..money import edit_money
from ..services import bank, expenses, finance, invoices, notices, settings, subscriptions
from ..utils import area_required, parse_month, today
from .customers import submitted
from .expenses import can_manage, project_choices, read_amounts, shown_amounts
from .subscriptions import same_version

bp = Blueprint("finance", __name__, url_prefix="/financas")

PAGE = 50
STATEMENT_BYTES = 1024 * 1024


def locked(model, item_id):
    return db.session.get(model, item_id, with_for_update={"key_share": True} if request.method == "POST" else None, populate_existing=True) or abort(404)


def done(message, endpoint, **values):
    db.session.commit()
    flash(message, "success")
    return redirect(url_for(endpoint, **values))


def form_page(form, part, heading, back, subtitle=None, **values):
    return render_template("form.html", form=form, part=f"finance/{part}.html", heading=heading, subtitle=subtitle,
                           back=local_target(request.values.get("next"), back), **values), form.status


# ── The month ──

@bp.route("/")
@login_required
@area_required("financas")
def index():
    day = today()
    subscriptions.bring_up_to_date(day)
    expenses.bring_up_to_date(day)
    first, following = parse_month(request.args.get("mes"))
    last = following - timedelta(days=1)
    past = finance.by_month(last)
    outlook, statement = finance.outlook(day)
    return render_template("finance/index.html", first=first, previous=(first - timedelta(days=1)).replace(day=1), following=following, day=day, month=past[-1], past=past,
                           categories=finance.by_category(first, last), outlook=outlook, statement=statement, tight=expenses.tight_budgets(day))


@bp.route("/contabilista")
@login_required
@area_required("financas")
def accountant():
    first, following = parse_month(request.args.get("mes"))
    name = f"contabilidade-{first:%Y-%m}.zip"
    # The documents are read from the database while the file is being sent.
    return Response(stream_with_context(finance.accountant_pack(first, following - timedelta(days=1), today())), mimetype="application/zip",
                    headers={"Content-Disposition": f"attachment; filename={name}", "Cache-Control": "no-store"})


# ── Budgets ──

@bp.route("/orcamentos")
@login_required
@area_required("financas")
def budgets():
    day = today()
    found = expenses.budget_usage(Budget.query.options(db.joinedload(Budget.project)).order_by(Budget.last_on.desc(), Budget.id))
    return render_template("finance/budgets.html", current=[item for item in found if item.budget.last_on >= day], past=[item for item in found if item.budget.last_on < day],
                           can_manage=can_manage())


@bp.route("/orcamentos/novo", methods=["GET", "POST"])
@bp.route("/orcamentos/<int:budget_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
def edit_budget(budget_id=None):
    day, budget = today(), locked(Budget, budget_id) if budget_id else None
    offered = project_choices(budget and budget.project)
    initial = {"scope": "projeto" if budget.project_id else "categoria", "category": budget.category, "project_id": budget.project_id, "first_on": budget.first_on, "last_on": budget.last_on,
               "amount": edit_money(budget.amount_cents)} if budget else {"scope": "categoria", "first_on": day.replace(month=1, day=1), "last_on": day.replace(month=12, day=31)}
    categories = ExpenseCategory.offered(budget and budget.category)
    form = Form(initial, submitted(), budget and budget.version)
    if form.submitted is not None:
        by_project = form.choice("scope", {"categoria": "", "projeto": ""}) == "projeto"
        values = {"category": None if by_project else form.choice("category", categories), "project": form.record("project_id", offered, required=True) if by_project else None,
                  "first_on": form.date("first_on", required=True), "last_on": form.date("last_on", required=True), "amount_cents": form.money("amount", required=True)}
        if values["first_on"] and values["last_on"] and values["last_on"] < values["first_on"]:
            form.fail("last_on", "O fim não pode ser anterior ao início.")
        if values["amount_cents"] == 0:
            form.fail("amount", "Indique um valor superior a zero.")
        if form.accepted(budget and budget.version):
            history.save(budget or Budget(), **values)
            return done("Orçamento guardado.", "finance.budgets")
    return form_page(form, "_budget", _("Editar orçamento") if budget else _("Novo orçamento"), url_for("finance.budgets"), categories=categories, projects=offered)


@bp.route("/orcamentos/<int:budget_id>/apagar", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def delete_budget(budget_id):
    budget = locked(Budget, budget_id)
    same_version(budget)
    history.record("apagou", budget)
    db.session.delete(budget)
    return done("Orçamento apagado.", "finance.budgets")


# ── Costs that repeat ──

@bp.route("/recorrentes")
@login_required
@area_required("financas")
def recurring():
    day = today()
    return render_template("finance/recurring.html", costs=RecurringCost.query.options(db.joinedload(RecurringCost.project)).order_by(RecurringCost.description, RecurringCost.id).all(), day=day, can_manage=can_manage(),
                           categories=ExpenseCategory.names(), intervals=INTERVALS)


@bp.route("/recorrentes/nova", methods=["GET", "POST"])
@bp.route("/recorrentes/<int:cost_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
def edit_recurring(cost_id=None):
    day, cost = today(), locked(RecurringCost, cost_id) if cost_id else None
    offered = project_choices(cost and cost.project)
    names = ("description", "supplier", "category", "project_id", "interval", "starts_on", "ends_on", "payment_days")
    initial = {name: getattr(cost, name) for name in names} | shown_amounts(cost) if cost else {"interval": "mensal", "starts_on": day, "payment_days": 0, "vat_rate": settings.get(settings.VAT_RATE)}
    categories = ExpenseCategory.offered(cost and cost.category)
    form = Form(initial, submitted(), cost and cost.version)
    if form.submitted is not None:
        # Starting far in the past would create many costs that were paid long ago.
        earliest = min(cost.starts_on, day - timedelta(days=31)) if cost else day - timedelta(days=31)
        values = {"description": form.text("description", 200, required=True), "supplier": form.text("supplier", 200), "category": form.choice("category", categories),
                  "project": form.record("project_id", offered), "interval": form.choice("interval", INTERVALS), "starts_on": form.day("starts_on", earliest, day + timedelta(days=366 * 3)),
                  "ends_on": form.date("ends_on"), "payment_days": form.integer("payment_days", 0, 365), **read_amounts(form)}
        if values["starts_on"] and values["ends_on"] and values["ends_on"] < values["starts_on"]:
            form.fail("ends_on", "O fim não pode ser anterior ao início.")
        if form.accepted(cost and cost.version):
            cost = cost or RecurringCost(created_by_id=current_user.id)
            history.save(cost, **values)
            expenses.refill(cost, day)
            return done("Despesa recorrente guardada.", "finance.recurring")
    return form_page(form, "_recurring", _("Editar despesa recorrente") if cost else _("Nova despesa recorrente"), url_for("finance.recurring"), categories=categories,
                     vat_rates=VAT_RATES, intervals=INTERVALS, projects=offered, suppliers=expenses.suppliers(), cost=cost)


# ── Travel rates ──

@bp.route("/deslocacoes")
@login_required
@area_required("financas")
def rates():
    return render_template("finance/rates.html", rates=TravelRate.query.order_by(TravelRate.archived_at.is_not(None), TravelRate.name).all(), units=TravelRate.UNITS, can_manage=can_manage())


@bp.route("/deslocacoes/nova", methods=["GET", "POST"])
@bp.route("/deslocacoes/<int:rate_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
def edit_rate(rate_id=None):
    rate = locked(TravelRate, rate_id) if rate_id else None
    form = Form({"name": rate.name, "unit": rate.unit, "amount": edit_money(rate.cents)} if rate else {"unit": "km"}, submitted(), rate and rate.version)
    if form.submitted is not None:
        values = {"name": form.text("name", 120, required=True), "unit": form.choice("unit", TravelRate.UNITS), "cents": form.money("amount", required=True)}
        if values["cents"] == 0:
            form.fail("amount", "Indique um valor superior a zero.")
        if form.accepted(rate and rate.version):
            history.save(rate or TravelRate(), **values)
            return done("Valor guardado. Os pedidos já enviados mantêm o valor do seu dia.", "finance.rates")
    return form_page(form, "_rate", _("Editar valor de deslocação") if rate else _("Novo valor de deslocação"), url_for("finance.rates"), units=TravelRate.UNITS)


@bp.route("/deslocacoes/<int:rate_id>/arquivar", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def archive_rate(rate_id):
    rate = locked(TravelRate, rate_id)
    same_version(rate)
    restore = rate.archived_at is not None
    rate.archived_at = None if restore else utc_now()
    history.record("reativou" if restore else "arquivou", rate)
    return done("Valor reativado." if restore else "Valor arquivado. Deixa de aparecer em novos pedidos.", "finance.rates")


@bp.route("/categorias")
@login_required
@area_required("financas")
def categories():
    return render_template("finance/categories.html", categories=ExpenseCategory.ordered(), can_manage=can_manage())


@bp.route("/categorias/nova", methods=["GET", "POST"])
@bp.route("/categorias/<int:category_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
def edit_category(category_id=None):
    if request.method == "POST" and db.engine.dialect.name == "postgresql":
        # Two people adding the same category at once would both find that it does not exist.
        db.session.execute(db.text("LOCK TABLE expense_category IN SHARE ROW EXCLUSIVE MODE"))
    item = locked(ExpenseCategory, category_id) if category_id else None
    form = Form({"name": _(item.name)} if item else {}, submitted(), item and item.version)
    if form.submitted is not None:
        name = " ".join(form.text("name", 60, required=True).split())
        if any(search_key(name) in (search_key(other.name), search_key(_(other.name))) for other in ExpenseCategory.query if other is not item):
            form.fail("name", "Já existe uma categoria com este nome.")
        if form.accepted(item and item.version):
            # Saved as it was, the name keeps its translation.
            if item is None or name != _(item.name):
                history.save(item or ExpenseCategory(), name=name)
            return done("Categoria guardada.", "finance.categories")
    return form_page(form, "_category", _("Mudar o nome da categoria") if item else _("Nova categoria"), url_for("finance.categories"))


@bp.route("/categorias/<int:category_id>/arquivar", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def archive_category(category_id):
    item = locked(ExpenseCategory, category_id)
    same_version(item)
    restore = item.archived_at is not None
    item.archived_at = None if restore else utc_now()
    history.record("reativou" if restore else "arquivou", item)
    return done("Categoria reativada." if restore else "Categoria arquivada. Deixa de aparecer em novas despesas.", "finance.categories")


# ── Grants ──

def _grant_spent(line_ids):
    """Approved net/eligible spend per grant line, in one query."""
    if not line_ids:
        return {}
    amount = db.func.coalesce(Expense.eligible_cents, Expense.total_cents - Expense.vat_cents)
    rows = db.session.query(Expense.grant_line_id, db.func.sum(amount)).filter(
        Expense.grant_line_id.in_(line_ids), Expense.status == Expense.APPROVED
    ).group_by(Expense.grant_line_id).all()
    return {line_id: int(cents or 0) for line_id, cents in rows}


def _grant_use(grant, spent=None):
    """Each budget line with what was approved for it."""
    if spent is None:
        spent = _grant_spent([line.id for line in grant.lines])
    rows = []
    for line in grant.lines:
        used = spent.get(line.id, 0)
        rows.append({"line": line, "used": used, "left": line.amount_cents - used, "percent": 100 * used // line.amount_cents})
    return rows


@bp.route("/financiamentos")
@login_required
@area_required("financas")
def grants():
    found = Grant.query.options(db.selectinload(Grant.lines), db.selectinload(Grant.deadlines)) \
        .order_by(Grant.archived_at.is_not(None), Grant.ends_on, Grant.id).all()
    spent = _grant_spent([line.id for item in found for line in item.lines])
    rows = [{"grant": item, "total": sum(line.amount_cents for line in item.lines), "used": sum(row["used"] for row in _grant_use(item, spent)),
             "next": next((deadline for deadline in item.deadlines if not deadline.done_on), None)} for item in found]
    return render_template("finance/grants.html", rows=rows, day=today(), can_manage=can_manage())


@bp.route("/financiamentos/<int:grant_id>")
@login_required
@area_required("financas")
def grant(grant_id):
    found = db.get_or_404(Grant, grant_id)
    lines = [line.id for line in found.lines]
    linked = Expense.query.filter(Expense.grant_line_id.in_(lines), Expense.status.in_((Expense.APPROVED, Expense.PENDING))).order_by(Expense.spent_on.desc(), Expense.id.desc()).all()
    return render_template("finance/grant.html", grant=found, rows=_grant_use(found), expenses=linked, states=Expense.STATES, day=today(), can_manage=can_manage() and not found.archived_at,
                           may_restore=can_manage())


@bp.route("/financiamentos/novo", methods=["GET", "POST"])
@bp.route("/financiamentos/<int:grant_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
def edit_grant(grant_id=None):
    found = locked(Grant, grant_id) if grant_id else None
    names = ("name", "funder", "reference", "starts_on", "ends_on", "note")
    form = Form({name: getattr(found, name) for name in names} if found else {}, submitted(), found and found.version)
    if form.submitted is not None:
        values = {"name": form.text("name", 200, required=True), "funder": form.text("funder", 200), "reference": form.text("reference", 100),
                  "starts_on": form.date("starts_on", required=True), "ends_on": form.date("ends_on", required=True), "note": form.text("note", 1000)}
        if values["starts_on"] and values["ends_on"] and values["ends_on"] < values["starts_on"]:
            form.fail("ends_on", "O fim não pode ser anterior ao início.")
        if form.accepted(found and found.version):
            found = found or Grant()
            history.save(found, **values)
            return done("Financiamento guardado.", "finance.grant", grant_id=found.id)
    return form_page(form, "_grant", _("Editar financiamento") if found else _("Novo financiamento"), url_for("finance.grant", grant_id=grant_id) if found else url_for("finance.grants"))


@bp.route("/financiamentos/<int:grant_id>/arquivar", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def archive_grant(grant_id):
    found = locked(Grant, grant_id)
    same_version(found)
    restore = found.archived_at is not None
    found.archived_at = None if restore else utc_now()
    history.record("reativou" if restore else "arquivou", found)
    if not restore:
        notices.settle(*(f"deadline:{item.id}" for item in found.deadlines))
    return done("Financiamento reativado." if restore else "Financiamento arquivado.", "finance.grant", grant_id=found.id)


def _open_grant(grant_id):
    found = locked(Grant, grant_id)
    if found.archived_at:
        abort(409)
    return found


@bp.route("/financiamentos/<int:grant_id>/rubricas/nova", methods=["GET", "POST"])
@bp.route("/rubricas/<int:line_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
def edit_grant_line(grant_id=None, line_id=None):
    found = _open_grant(db.get_or_404(GrantLine, line_id).grant_id if line_id else grant_id)
    line = locked(GrantLine, line_id) if line_id else None
    form = Form({"name": line.name, "amount": edit_money(line.amount_cents)} if line else {}, submitted(), line and line.version)
    if form.submitted is not None:
        values = {"name": form.text("name", 200, required=True), "amount_cents": form.money("amount", required=True)}
        if values["amount_cents"] == 0:
            form.fail("amount", "Indique um valor superior a zero.")
        if form.accepted(line and line.version):
            history.save(line or GrantLine(grant_id=found.id), **values)
            return done("Rubrica guardada.", "finance.grant", grant_id=found.id)
    return form_page(form, "_grant_line", _("Editar rubrica") if line else _("Nova rubrica"), url_for("finance.grant", grant_id=found.id), subtitle=found.name)


@bp.route("/financiamentos/<int:grant_id>/prazos/novo", methods=["GET", "POST"])
@bp.route("/prazos/<int:deadline_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
def edit_deadline(grant_id=None, deadline_id=None):
    found = _open_grant(db.get_or_404(GrantDeadline, deadline_id).grant_id if deadline_id else grant_id)
    deadline = locked(GrantDeadline, deadline_id) if deadline_id else None
    form = Form({"title": deadline.title, "due_on": deadline.due_on} if deadline else {}, submitted(), deadline and deadline.version)
    if form.submitted is not None:
        values = {"title": form.text("title", 200, required=True), "due_on": form.date("due_on", required=True)}
        if form.accepted(deadline and deadline.version):
            previous_due = deadline.due_on if deadline else None
            saved = deadline or GrantDeadline(grant_id=found.id)
            history.save(saved, **values)
            if deadline and saved.due_on > today() + timedelta(days=30):
                notices.settle(f"deadline:{saved.id}")
            elif previous_due and previous_due != saved.due_on:
                notices.settle(f"deadline:{saved.id}:{previous_due}")
            return done("Prazo guardado.", "finance.grant", grant_id=found.id)
    return form_page(form, "_deadline", _("Editar prazo") if deadline else _("Novo prazo"), url_for("finance.grant", grant_id=found.id), subtitle=found.name)


@bp.route("/prazos/<int:deadline_id>/concluir", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def finish_deadline(deadline_id):
    deadline = db.get_or_404(GrantDeadline, deadline_id)
    _open_grant(deadline.grant_id)
    deadline = locked(GrantDeadline, deadline_id)
    same_version(deadline)
    reopening = deadline.done_on is not None
    history.save(deadline, done_on=None if reopening else today())
    if not reopening:
        notices.settle(f"deadline:{deadline.id}")
    return done("Prazo reaberto." if reopening else "Prazo cumprido.", "finance.grant", grant_id=deadline.grant_id)


# ── Bank statement ──

@bp.route("/banco")
@login_required
@area_required("financas")
def bank_lines():
    state = request.args.get("estado", "porconferir")
    state = state if state in BankLine.STATES else "porconferir"
    ignored, matched = BankLine.ignored_reason.is_not(None), db.or_(BankLine.payment_id.is_not(None), BankLine.expense_id.is_not(None))
    conditions = {"ignorado": ignored, "conferido": matched, "porconferir": db.not_(db.or_(ignored, matched))}
    found = BankLine.query.filter(conditions[state]).order_by(BankLine.booked_on.desc(), BankLine.id.desc())
    if state == "conferido":
        found = found.options(db.joinedload(BankLine.payment).joinedload(Payment.invoice).joinedload(Invoice.organisation), db.joinedload(BankLine.expense))
    page = found.paginate(per_page=20 if state == "porconferir" else PAGE, error_out=False)
    return render_template("finance/bank.html", page=page, state=state, states=BankLine.STATES, any_items=BankLine.query.first() is not None, newest=bank.last_balance(),
                           suggestions=bank.suggestions_for(page.items) if state == "porconferir" and can_manage() else {}, can_manage=can_manage())


@bp.route("/banco/importar", methods=["GET", "POST"])
@login_required
@area_required("financas", edit=True)
@files.accepts_upload(2 * STATEMENT_BYTES)
def import_statement():
    """First show the movements found, then save them from the same text, which the preview sends back."""
    form, lines, text = Form({}, submitted()), None, ""
    if form.submitted is not None:
        upload, confirmed = request.files.get("file"), form.checked("confirmed")
        data = b"" if confirmed or upload is None else upload.stream.read(STATEMENT_BYTES + 1)
        text = request.form.get("text", "") if confirmed else decode(data)
        if not text.strip():
            form.fail("file", "Escolha um ficheiro CSV com dados.")
        elif len(data) > STATEMENT_BYTES or len(text) > STATEMENT_BYTES:
            form.fail("file", "O ficheiro tem mais de 1 MB. Divida-o em partes.")
        else:
            try:
                if confirmed:
                    bank.lock_import()
                lines = bank.read_statement(text)
            except bank.StatementError as error:
                form.fail("file", error.args[0], **({"rows": error.args[1]} if len(error.args) > 1 else {}))
        if form.accepted() and confirmed:
            count = bank.save(lines, current_user)
            return done(_("{n} movimentos importados.", n=count), "finance.bank_lines")
    return render_template("finance/bank_import.html", form=form, lines=lines, text=text), 200 if lines is not None else form.status


def _bank_page():
    return redirect(local_target(request.form.get("next"), url_for("finance.bank_lines")))


@bp.route("/banco/<int:line_id>/conferir", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def match_line(line_id):
    line = locked(BankLine, line_id)
    same_version(line)
    kind, _separator, item_id = request.form.get("record", "").partition(":")
    model = {"invoice": Invoice, "payment": Payment, "expense": Expense}.get(kind)
    if model is None or not (item_id.isascii() and item_id.isdigit() and len(item_id) < 10):
        abort(400)
    if model is Payment:
        # Payments change under the lock of their subscription and invoice, in the same order everywhere.
        invoices.lock_invoice(db.get_or_404(Payment, int(item_id)).invoice_id) or abort(404)
        item = locked(Payment, int(item_id))
    elif model is Invoice:
        item = invoices.lock_invoice(int(item_id)) or abort(404)
    else:
        item = locked(model, int(item_id))
    try:
        bank.match(line, kind, item, current_user, today())
    except (bank.StatementError, invoices.InvoiceError) as error:
        db.session.rollback()
        flash(str(error), "error")
        return _bank_page()
    db.session.commit()
    flash("Movimento conferido.", "success")
    return _bank_page()


@bp.route("/banco/<int:line_id>/ignorar", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def ignore_line(line_id):
    line, reason = locked(BankLine, line_id), request.form.get("reason", "").strip()
    same_version(line)
    if line.state != "porconferir":
        abort(409)
    if not reason or len(reason) > 200:
        flash("Escreva porque não precisa de registo, por exemplo «transferência entre contas».", "error")
        return _bank_page()
    line.ignored_reason = reason
    db.session.commit()
    flash("Movimento marcado como sem registo.", "success")
    return _bank_page()


@bp.route("/banco/<int:line_id>/desligar", methods=["POST"])
@login_required
@area_required("financas", edit=True)
def release_line(line_id):
    """Undo the link. A payment or expense that it recorded stays, and can be removed on its own page."""
    line = locked(BankLine, line_id)
    same_version(line)
    if line.state == "porconferir":
        abort(409)
    line.payment, line.expense, line.ignored_reason = None, None, None
    db.session.commit()
    flash("Movimento de novo por conferir.", "success")
    return _bank_page()
