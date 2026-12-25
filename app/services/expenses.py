"""Rules for costs: who decides, what repeats every month and how much of each budget is used."""
from datetime import timedelta
from types import SimpleNamespace

from flask_login import current_user

from .. import db, history
from ..attendance_time import utc_now
from ..models import Budget, Expense, Notification, RecurringCost, User
from ..models.subscriptions import MONTHS
from . import notices
from .subscriptions import AHEAD, add_months

# Share of a budget from which it is worth a warning.
NEAR = 80


def suppliers():
    """Suppliers already used, to suggest them again. Without Finance access, only this person's own."""
    found = db.session.query(Expense.supplier).filter(Expense.supplier != "")
    if not current_user.can("financas"):
        found = found.filter(Expense.person_id == current_user.id, Expense.kind != Expense.COMPANY)
    return [value for value, in found.distinct().order_by(Expense.supplier)]


def sees(user, expense):
    return user.can("financas") or (expense.is_claim and expense.person_id == user.id)


def may_decide(user, expense):
    """Nobody approves money for themselves."""
    return expense.is_claim and expense.status == Expense.PENDING and expense.person_id != user.id and user.can("financas", edit=True)


def may_edit(user, expense):
    """A person changes their own claim until it is decided. Finance keeps the company's expenses."""
    if expense.is_claim:
        return expense.person_id == user.id and expense.status == Expense.PENDING
    return user.can("financas", edit=True) and expense.status == Expense.APPROVED


def decide(expense, approve, note):
    changes = history.change(expense, status=Expense.APPROVED if approve else Expense.REJECTED, decision_note=note)
    expense.decided_by, expense.decided_at = current_user._get_current_object(), utc_now()
    history.record("aprovou" if approve else "rejeitou", expense, changes)
    notices.settle(f"expense:{expense.id}")
    _answer(expense, "A sua despesa foi aprovada: {title}" if approve else "A sua despesa foi rejeitada: {title}")


def _answer(expense, text):
    notices.tell([expense.person], Notification.DECISION, f"expense-answer:{expense.id}", text, "expenses.show", {"expense_id": expense.id}, title=expense.description)


def claimed(expense):
    """Tell whoever may approve it. Nobody approves money for themselves."""
    notices.tell([person for person in User.with_area("financas") if may_decide(person, expense)], Notification.DECIDE, f"expense:{expense.id}", "{name} pediu um reembolso: {title}",
                 "expenses.show", {"expense_id": expense.id}, name=expense.person.name, title=expense.description)


def repaid(expense):
    notices.settle(f"bill:{expense.id}")
    if expense.is_claim and expense.person_id != current_user.id:
        _answer(expense, "A sua despesa foi reembolsada: {title}")


def query(state="", day=None, category="", project_id=None, first=None, last=None):
    """Expenses that match every filter given, newest first."""
    found = Expense.query.options(db.joinedload(Expense.person), db.joinedload(Expense.bank_line), db.joinedload(Expense.project))
    approved = Expense.status == Expense.APPROVED
    late = db.and_(approved, Expense.paid_on.is_(None), Expense.due_on < day)
    conditions = {"porpagar": db.and_(approved, Expense.paid_on.is_(None)), "atraso": late, "paga": Expense.paid_on.is_not(None)}
    if state in conditions:
        found = found.filter(conditions[state])
    elif state:
        found = found.filter(Expense.status == state)
    else:
        found = found.filter(Expense.status.in_((Expense.PENDING, Expense.APPROVED)))
    if category:
        found = found.filter(Expense.category == category)
    if project_id:
        found = found.filter(Expense.project_id == project_id)
    if first:
        found = found.filter(Expense.spent_on >= first)
    if last:
        found = found.filter(Expense.spent_on <= last)
    if state in ("porpagar", "atraso"):
        return found.order_by(db.func.coalesce(Expense.due_on, Expense.spent_on), Expense.id)
    return found.order_by(Expense.spent_on.desc(), Expense.id.desc())


def total(found):
    """How many expenses and their sum in cents."""
    count, cents = found.order_by(None).with_entities(db.func.count(Expense.id), db.func.sum(Expense.total_cents)).one()
    return count, int(cents or 0)


# ── Costs that repeat ──

def occurrences(cost, after, until):
    """Days on which a repeating cost falls, after one day and up to another."""
    day, until = cost.starts_on, min(until, cost.ends_on or until)
    while day <= until:
        if after is None or day > after:
            yield day
        day = add_months(day, MONTHS[cost.interval], cost.starts_on.day)


def _fill(costs, day):
    ids, until = [cost.id for cost in costs], day + AHEAD
    # A paid, cancelled or documented expense may already occupy a future date.
    existing = set(db.session.query(Expense.recurring_id, Expense.spent_on).join(RecurringCost, Expense.recurring_id == RecurringCost.id).filter(
        Expense.recurring_id.in_(ids), Expense.spent_on <= until,
        db.or_(RecurringCost.filled_until.is_(None), Expense.spent_on > RecurringCost.filled_until)))
    for cost in costs:
        for spent_on in occurrences(cost, cost.filled_until, until):
            if (cost.id, spent_on) not in existing:
                db.session.add(Expense(
                    kind=Expense.COMPANY, status=Expense.APPROVED, recurring_id=cost.id, spent_on=spent_on, person_id=cost.created_by_id,
                    due_on=spent_on + timedelta(days=cost.payment_days), **{name: getattr(cost, name) for name in (
                        "description", "supplier", "category", "project_id", "total_cents", "vat_rate", "vat_cents")}))
    db.session.flush()
    # Not a change anybody made, so it must not invalidate a form that is open.
    db.session.execute(db.update(RecurringCost).where(RecurringCost.id.in_(ids)).values(filled_until=until, version=RecurringCost.version)
                       .execution_options(synchronize_session=False))


def bring_up_to_date(day, *, wait=False):
    """Add the costs of the coming month. Safe to run at the same time twice."""
    behind = RecurringCost.query.filter(db.or_(RecurringCost.filled_until.is_(None), RecurringCost.filled_until < day + AHEAD)) \
        .order_by(RecurringCost.id).with_for_update(skip_locked=not wait).populate_existing().all()
    if behind:
        _fill(behind, day)
        db.session.commit()


def refill(cost, day):
    """Replace the coming costs after a change. What is due, paid or already has a document stays."""
    coming = Expense.query.filter(Expense.recurring_id == cost.id, Expense.spent_on > day, Expense.paid_on.is_(None), Expense.file_id.is_(None),
                                  Expense.status == Expense.APPROVED)
    gone = [item_id for item_id, in coming.with_entities(Expense.id)]
    if gone:
        notices.forget(*(f"bill:{item_id}" for item_id in gone))
        coming.delete(synchronize_session=False)
    if cost.filled_until is not None:
        cost.filled_until = min(cost.filled_until, day)
        db.session.flush()
    _fill([cost], day)


# ── Budgets ──

def budget_usage(budgets):
    """Sum approved and pending expenses for each category or project, keeping the display order."""
    budgets = list(budgets)
    if not budgets:
        return []
    matches = db.and_(Expense.spent_on.between(Budget.first_on, Budget.last_on),
                      db.or_(Expense.category == Budget.category, Expense.project_id == Budget.project_id))
    rows = db.session.query(Budget.id, Expense.status, db.func.sum(Expense.total_cents)).join(Expense, matches).filter(
        Budget.id.in_([item.id for item in budgets]), Expense.status.in_((Expense.APPROVED, Expense.PENDING))).group_by(Budget.id, Expense.status)
    sums = {(key, status): int(total) for key, status, total in rows}
    return [_usage(item, sums.get((item.id, Expense.APPROVED), 0), sums.get((item.id, Expense.PENDING), 0)) for item in budgets]


def _usage(budget, spent, waiting):
    percent = 100 * spent // budget.amount_cents
    return SimpleNamespace(budget=budget, spent=spent, waiting=waiting, left=budget.amount_cents - spent, percent=percent,
                           level="over" if spent > budget.amount_cents else "near" if percent >= NEAR else "")


def budgets_of(expense):
    """Budgets that this expense counts towards."""
    return budget_usage(Budget.query.options(db.joinedload(Budget.project)).filter(
        Budget.first_on <= expense.spent_on, Budget.last_on >= expense.spent_on,
        db.or_(Budget.category == expense.category, Budget.project_id == expense.project_id) if expense.project_id else Budget.category == expense.category))


def budgets_for(project):
    return budget_usage(Budget.query.filter_by(project_id=project.id).order_by(Budget.first_on, Budget.id))


def tight_budgets(day):
    """Current budgets close to their limit or past it."""
    current = Budget.query.options(db.joinedload(Budget.project)).filter(Budget.first_on <= day, Budget.last_on >= day).order_by(Budget.id)
    return [item for item in budget_usage(current) if item.level]
