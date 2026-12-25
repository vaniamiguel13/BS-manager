"""What a subscription charges and when. Every total comes from the dated changes."""
from calendar import monthrange
from datetime import date, timedelta
from types import SimpleNamespace

from flask_login import current_user
from sqlalchemy.orm.attributes import flag_modified

from .. import db, history
from ..models import Charge, Organisation, Subscription, SubscriptionChange
from ..models.subscriptions import MONTHS
from ..utils import today
from . import notices

# Expected payments appear this many days before their period starts.
AHEAD = timedelta(days=31)
RENEWAL_ALERTS = (60, 30, 7)
LAST_DAY = date(2200, 12, 31)


class SubscriptionError(ValueError):
    """A change that would contradict what is already agreed or paid."""


def period_amount(quantity, unit_cents, discount_points):
    """The price of one period, rounded to the cent with halves up."""
    return (quantity * unit_cents * (10000 - discount_points) * 2 + 10000) // 20000


def add_months(day, months, anchor):
    """The same day some months later. Day 31 becomes the last day of shorter months, and then 31 again."""
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, min(anchor, monthrange(year, month + 1)[1]))


def periods(changes, until):
    """(first day, last day, change) of every period charged that starts up to a day."""
    anchor = None
    for index, change in enumerate(changes):
        limit = changes[index + 1].effective_on if index + 1 < len(changes) else LAST_DAY
        if change.action in change.RESTARTS or not changes[index - 1].amount_cents:
            anchor = change.effective_on.day
        start = change.effective_on
        while change.amount_cents and start <= until and start < limit:
            following = add_months(start, MONTHS[change.interval], anchor)
            yield start, following - timedelta(days=1), change
            start = following


def terms_on(subscription, day):
    """The change that applies on a day, or None before the subscription starts."""
    return next((change for change in reversed(subscription.changes) if change.effective_on <= day), None)


def state_on(subscription, day):
    terms = terms_on(subscription, day)
    return terms.state if terms else "marcada"


def yearly_on(subscription, day):
    terms = terms_on(subscription, day)
    return terms.yearly_cents if terms else 0


def scheduled(subscription, day):
    return [change for change in subscription.changes if change.effective_on > day]


def next_renewal(subscription, day):
    """The next day the agreement renews, or None when it ends before that."""
    first = next((change.effective_on for change in subscription.changes if change.action in (change.START, change.CONVERT)), None)
    if first is None:
        return None
    count = 1
    while (renewal := add_months(first, count * subscription.term_months, first.day)) < day:
        count += 1
    last = subscription.changes[-1]
    return None if last.action == last.CANCEL and last.effective_on <= renewal else renewal


def renewals(subscriptions, day, within=RENEWAL_ALERTS[0]):
    """Renewals and trials that need a decision soon, first the closest."""
    found = []
    for item in subscriptions:
        state = state_on(item, day)
        if state == "teste" and not scheduled(item, day) and item.trial_ends_on:
            found.append(SimpleNamespace(subscription=item, trial=True, on=item.trial_ends_on, notice=None))
        elif state in ("ativa", "pausada"):
            renewal = next_renewal(item, day)
            if renewal and renewal != item.renewal_confirmed_on:
                found.append(SimpleNamespace(subscription=item, trial=False, on=renewal, notice=renewal - timedelta(days=item.notice_days)))
    for item in found:
        item.days = (item.on - day).days
    return sorted((item for item in found if item.days <= within), key=lambda item: item.on)


def renewals_of(user, day):
    """The decisions of this person: their organisations, or those without an owner."""
    return [item for item in renewals(all_subscriptions(), day) if item.subscription.organisation.owner_id in (user.id, None)]


# ── Expected payments ──

def sync_charges(subscription, day):
    """Make the unpaid payments match the agreement. Those received, invoiced or cancelled never change."""
    _match_charges(subscription, day)
    _mark_current([subscription], day)


def _match_charges(subscription, day):
    until = day + AHEAD
    expected = {start: (end, change) for start, end, change in periods(subscription.changes, until)
                if subscription.charges_from is None or start >= subscription.charges_from}
    existing = {charge.period_start: charge for charge in subscription.charges}
    for start, charge in existing.items():
        if charge.settled:
            continue
        if start not in expected:
            notices.forget(f"charge-late:{charge.id}")
            subscription.charges.remove(charge)
            continue
        end, change = expected[start]
        previous_due = charge.due_on
        charge.period_end, charge.amount_cents = end, change.amount_cents
        charge.due_on = start + timedelta(days=subscription.payment_days)
        if previous_due == charge.due_on:
            continue
        if charge.due_on >= day:
            notices.settle(f"charge-late:{charge.id}")
        elif previous_due:
            notices.settle(f"charge-late:{charge.id}:{previous_due}")
    for start, (end, change) in expected.items():
        if start not in existing:
            subscription.charges.append(Charge(period_start=start, period_end=end, amount_cents=change.amount_cents,
                                               due_on=start + timedelta(days=subscription.payment_days)))


def _mark_current(items, day):
    db.session.flush()
    # Not a change anybody made, so it must not invalidate a form that is open.
    ids = [item.id for item in items]
    db.session.execute(db.update(Subscription).where(Subscription.id.in_(ids)).values(charged_until=day + AHEAD, version=Subscription.version)
                       .execution_options(synchronize_session=False))


def bring_up_to_date(day, *, wait=False):
    """Add the payments of periods that came near since the last visit. Safe to run at the same time twice."""
    behind = Subscription.query.filter(db.or_(Subscription.charged_until.is_(None), Subscription.charged_until < day + AHEAD)).options(
        db.selectinload(Subscription.changes), db.selectinload(Subscription.charges)
    ).order_by(Subscription.id).with_for_update(skip_locked=not wait).populate_existing().all()
    for subscription in behind:
        _match_charges(subscription, day)
    if behind:
        _mark_current(behind, day)
        db.session.commit()


def expected_payments(day, state=""):
    """Payments of every customer. Those still to receive come first by date, the others newest first."""
    query = Charge.query.join(Subscription).join(Organisation).options(
        db.joinedload(Charge.invoice),
        db.contains_eager(Charge.subscription).contains_eager(Subscription.organisation),
        db.contains_eager(Charge.subscription).selectinload(Subscription.changes).joinedload(SubscriptionChange.plan))
    waiting = db.and_(Charge.paid_on.is_(None), Charge.voided_on.is_(None))
    conditions = {"atraso": db.and_(waiting, Charge.due_on < day), "paga": Charge.paid_on.is_not(None), "anulada": Charge.voided_on.is_not(None)}
    query = query.filter(conditions.get(state, waiting))
    if state in ("paga", "anulada"):
        return query.order_by(db.func.coalesce(Charge.paid_on, Charge.voided_on).desc(), Charge.id.desc())
    return query.order_by(Charge.due_on, Charge.id)


def total(query):
    """How many payments and their sum in cents."""
    count, cents = query.order_by(None).with_entities(db.func.count(Charge.id), db.func.sum(Charge.amount_cents)).one()
    return count, int(cents or 0)  # PostgreSQL adds whole numbers up as a decimal.


def last_paid_period(subscription):
    """The start of the last period that was received or invoiced, which can no longer change."""
    return max((charge.period_start for charge in subscription.charges if charge.paid_on or charge.invoice_id), default=None)


# ── Changes to the agreement ──

def change_days(subscription, day, include_last=False):
    """First days of periods from which the agreement can still change, or [] when nothing is being charged.

    Nothing already paid can be changed, and a change always comes after the previous one. The day of
    the last change is offered only for correcting it.
    """
    last = subscription.changes[-1]
    if not last.amount_cents:
        return []
    paid = last_paid_period(subscription)
    horizon = max(day, last.effective_on) + timedelta(days=31 * 6 * MONTHS[last.interval])
    starts = [start for start, _end, change in periods(subscription.changes, horizon) if change is last]
    starts = [start for start in starts if (paid is None or start > paid) and (include_last or start > last.effective_on)]
    future = [start for start in starts if start > day][:6]
    return [start for start in starts if start <= day] + future


def usual_day(days, day):
    """The end of the current period, which is the default for any change."""
    return next((start for start in days if start > day), days[-1] if days else None)


def _touch(subscription):
    """Count a new version, so a form opened before this change is refused."""
    flag_modified(subscription, "note")
    db.session.flush()


def add_change(subscription, action, effective_on, terms, reason=""):
    """Record what applies from a day on. The same day as the last change corrects that change."""
    last = subscription.changes[-1] if subscription.changes else None
    correcting = action == SubscriptionChange.CHANGE
    if last and (effective_on < last.effective_on or (effective_on == last.effective_on and not correcting)):
        raise SubscriptionError("A data tem de ser posterior à última alteração.")
    if last and last.amount_cents and effective_on not in change_days(subscription, today(), include_last=correcting):
        raise SubscriptionError("Escolha o início de um período que ainda não esteja pago.")
    charging = action not in (SubscriptionChange.TRIAL, SubscriptionChange.PAUSE, SubscriptionChange.CANCEL)
    values = {name: getattr(terms, name) for name in ("plan", "interval", "quantity", "unit_cents", "discount_points")}
    values["amount_cents"] = period_amount(terms.quantity, terms.unit_cents, terms.discount_points) if charging else 0
    if last and effective_on == last.effective_on:
        changes = history.change(last, **values, reason=reason or last.reason)
        if changes:
            history.record("corrigiu", subscription, changes)
    else:
        subscription.changes.append(SubscriptionChange(action=action, effective_on=effective_on, reason=reason,
                                                       actor_id=getattr(current_user, "id", None), **values))
    _touch(subscription)
    sync_charges(subscription, today())


def undo_last(subscription):
    last = subscription.changes[-1]
    paid = last_paid_period(subscription)
    if len(subscription.changes) == 1:
        raise SubscriptionError("O início não pode ser desfeito. Apague a subscrição, se foi criada por engano.")
    if paid and paid >= last.effective_on:
        raise SubscriptionError("Já há pagamentos registados depois dessa alteração.")
    history.record("desfez", subscription, {"effective_on": [last.effective_on.isoformat(), None]})
    subscription.changes.remove(last)
    _touch(subscription)
    sync_charges(subscription, today())


# ── Lists and reports ──

def all_subscriptions(with_charges=False):
    query = Subscription.query.join(Organisation).options(
        db.contains_eager(Subscription.organisation), db.selectinload(Subscription.changes).joinedload(SubscriptionChange.plan),
    )
    if with_charges:
        query = query.options(db.selectinload(Subscription.charges))
    return query.order_by(Organisation.name_key, Subscription.id).all()


def month_ends(first, count):
    """The last day of consecutive months."""
    for index in range(count):
        month = add_months(first.replace(day=1), index, 1)
        yield add_months(month, 1, 1) - timedelta(days=1)


def revenue(subscriptions, day, months=12):
    """Yearly revenue at the end of each month and why it moved. The current month is counted up to today."""
    rows, first = [], add_months(day.replace(day=1), 1 - months, 1)
    before = {item.id: yearly_on(item, first - timedelta(days=1)) for item in subscriptions}
    for end in month_ends(first, months):
        after = {item.id: yearly_on(item, min(end, day)) for item in subscriptions}
        moves = [(before[key], after[key]) for key in after if before[key] != after[key]]
        rows.append(SimpleNamespace(
            month=end.replace(day=1), yearly=sum(after.values()), new=sum(new for old, new in moves if not old),
            lost=sum(old for old, new in moves if not new), changed=sum(new - old for old, new in moves if old and new)))
        before = after
    return rows


def forecast(subscriptions, day, months=12):
    """What the current agreements will charge in the coming months, with every scheduled change."""
    first = add_months(day.replace(day=1), 1, 1)
    ends = list(month_ends(first, months))
    totals = {end.replace(day=1): 0 for end in ends}
    for item in subscriptions:
        for start, _end, change in periods(item.changes, ends[-1]):
            if start >= first and (item.charges_from is None or start >= item.charges_from):
                totals[start.replace(day=1)] += change.amount_cents
    return [SimpleNamespace(month=end.replace(day=1), charged=totals[end.replace(day=1)], yearly=sum(yearly_on(item, end) for item in subscriptions))
            for end in ends]
