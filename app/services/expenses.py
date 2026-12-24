"""Rules for costs: who decides, what repeats every month and how much of each budget is used."""
from datetime import timedelta
from types import SimpleNamespace

from flask_login import current_user

from .. import db, history
from ..attendance_time import utc_now
from ..models import Budget, Expense, RecurringCost, TaskEntry
from ..models.subscriptions import MONTHS
from .subscriptions import AHEAD, add_months

# Share of a budget from which it is worth a warning.
NEAR = 80


def names(column, owner):
    """Texts already used in a field, to suggest them again. Without Finance access, only this person's own."""
    found = db.session.query(column).filter(column != "")
    if not current_user.can("financas"):
        found = found.filter(owner == current_user.id)
    return [value for value, in found.distinct().order_by(column)]


def projects():
    return sorted({*names(Expense.project, Expense.person_id), *names(TaskEntry.project, TaskEntry.user_id)}, key=str.casefold)


def suppliers():
    return names(Expense.supplier, Expense.person_id)


def sees(user, expense):
    return expense.person_id == user.id or user.can("financas")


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


def query(state="", day=None, category="", project="", first=None, last=None):
    """Expenses that match every filter given, newest first."""
    found = Expense.query.options(db.joinedload(Expense.person), db.joinedload(Expense.bank_line))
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
    if project:
        found = found.filter(Expense.project == project)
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


def _fill(cost, day):
    existing = {spent_on for spent_on, in db.session.query(Expense.spent_on).filter_by(recurring_id=cost.id)}
    for spent_on in occurrences(cost, cost.filled_until, day + AHEAD):
        if spent_on not in existing:
            db.session.add(Expense(
                kind=Expense.COMPANY, status=Expense.APPROVED, recurring_id=cost.id, spent_on=spent_on, person_id=cost.created_by_id,
                due_on=spent_on + timedelta(days=cost.payment_days), **{name: getattr(cost, name) for name in (
                    "description", "supplier", "category", "project", "total_cents", "vat_rate", "vat_cents")}))
    db.session.flush()
    # Not a change anybody made, so it must not invalidate a form that is open.
    db.session.execute(db.update(RecurringCost).where(RecurringCost.id == cost.id).values(filled_until=day + AHEAD, version=RecurringCost.version)
                       .execution_options(synchronize_session=False))


def bring_up_to_date(day):
    """Add the costs of the coming month. Safe to run at the same time twice."""
    behind = RecurringCost.query.filter(db.or_(RecurringCost.filled_until.is_(None), RecurringCost.filled_until < day + AHEAD)) \
        .order_by(RecurringCost.id).with_for_update(skip_locked=True).all()
    for cost in behind:
        _fill(cost, day)
    if behind:
        db.session.commit()


def refill(cost, day):
    """Replace the coming costs after a change. What is due, paid or already has a document stays."""
    Expense.query.filter(Expense.recurring_id == cost.id, Expense.spent_on > day, Expense.paid_on.is_(None), Expense.file_id.is_(None),
                         Expense.status == Expense.APPROVED).delete(synchronize_session=False)
    if cost.filled_until is not None:
        cost.filled_until = min(cost.filled_until, day)
        db.session.flush()
    _fill(cost, day)


# ── Budgets ──

def _within(budget):
    return db.and_(Expense.spent_on.between(budget.first_on, budget.last_on),
                   Expense.category == budget.category if budget.category else Expense.project == budget.project)


def usage(budget):
    """What was approved and what still waits for a decision."""
    sums = dict(db.session.query(Expense.status, db.func.sum(Expense.total_cents)).filter(
        _within(budget), Expense.status.in_((Expense.APPROVED, Expense.PENDING))).group_by(Expense.status).all())
    spent, waiting = int(sums.get(Expense.APPROVED) or 0), int(sums.get(Expense.PENDING) or 0)
    percent = 100 * spent // budget.amount_cents
    return SimpleNamespace(budget=budget, spent=spent, waiting=waiting, left=budget.amount_cents - spent, percent=percent,
                           level="over" if spent > budget.amount_cents else "near" if percent >= NEAR else "")


def budgets_of(expense):
    """Budgets that this expense counts towards."""
    return [usage(budget) for budget in Budget.query.filter(
        Budget.first_on <= expense.spent_on, Budget.last_on >= expense.spent_on,
        db.or_(Budget.category == expense.category, Budget.project == expense.project) if expense.project else Budget.category == expense.category)]


def tight_budgets(day):
    """Current budgets close to their limit or past it."""
    return [item for item in map(usage, Budget.query.filter(Budget.first_on <= day, Budget.last_on >= day).order_by(Budget.id)) if item.level]
