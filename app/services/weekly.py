"""One week in numbers, for whoever runs the company: people, work, sales and money."""
from datetime import timedelta
from types import SimpleNamespace

from .. import db
from ..attendance_time import period_bounds
from ..models import Activity, AttendanceRequest, Expense, Invoice, LeaveRequest, Milestone, Opportunity, Organisation, Payment, Project, Task, TaskEntry, User, WorkSession
from . import customers, finance, hours, people, subscriptions

WEEK = timedelta(days=7)
# How far ahead the end of the report looks.
AHEAD = timedelta(days=14)


def report(monday, reader, day):
    """The week that starts on this Monday beside the one before. What waits today only belongs to a recent week."""
    team = _team(monday, monday + WEEK)
    before = _team(monday - WEEK, monday)
    return SimpleNamespace(
        team=team, worked=(_worked(team), _worked(before)), work=_beside(_work, monday), projects=_projects(monday), sales=_beside(_sales, monday), money=_beside(_money, monday),
        away=[(first, _away(first)) for first in (monday, monday + WEEK)], now=_now(reader, day) if day - 2 * WEEK < monday else None)


def _beside(numbers, monday):
    """[(name, how to write it, this week, the week before)]"""
    return [(name, unit, now, before) for (name, unit, now), (_name, _unit, before) in zip(numbers(monday, monday + WEEK), numbers(monday - WEEK, monday))]


# ── People ──

def _team(first, following):
    """Hours of everyone with an account then or hours in these days."""
    rows = []
    for person in User.query.options(db.joinedload(User.record)).order_by(User.name):
        values = hours.total(hours.between(person, first, following))
        if person.active or values.worked:
            rows.append(SimpleNamespace(person=person, **vars(values)))
    return rows


def _worked(rows):
    return sum((row.worked for row in rows), timedelta())


def _away(first):
    return LeaveRequest.query.join(LeaveRequest.user).filter(User.active, LeaveRequest.status == LeaveRequest.APPROVED, LeaveRequest.kind != LeaveRequest.REMOTE,
                                                             LeaveRequest.start_date < first + WEEK, LeaveRequest.end_date >= first) \
        .options(db.contains_eager(LeaveRequest.user)).order_by(LeaveRequest.start_date, User.name).all()


# ── Numbers of one week ──

def _count(column, *conditions):
    return db.session.query(db.func.count(column)).filter(*conditions).scalar()


def _within(column, first, following):
    start, end = period_bounds(first, following)
    return db.and_(column >= start, column < end)


def _work(first, following):
    logged = db.session.query(db.func.sum(TaskEntry.hours)).filter(TaskEntry.date >= first, TaskEntry.date < following).scalar()
    yield "Horas no registo de trabalho", "hours", logged or 0
    yield "Tarefas criadas", "", _count(Task.id, _within(Task.created_at, first, following))
    yield "Tarefas concluídas", "", _count(Task.id, _within(Task.done_at, first, following))
    yield "Marcos cumpridos", "", _count(Milestone.id, Milestone.done_on >= first, Milestone.done_on < following)


def _projects(monday):
    """The projects that took the most time in the week."""
    total = db.func.sum(TaskEntry.hours)
    return db.session.query(Project, total).join(TaskEntry, TaskEntry.project_id == Project.id).filter(TaskEntry.date >= monday, TaskEntry.date < monday + WEEK) \
        .group_by(Project.id).order_by(total.desc(), Project.name_key).limit(8).all()


def _sales(first, following):
    yield "Novas organizações", "", _count(Organisation.id, _within(Organisation.created_at, first, following))
    yield "Contactos com clientes", "", _count(Activity.id, _within(Activity.happened_at, first, following), Activity.kind != Activity.NOTE)
    yield "Novas oportunidades", "", _count(Opportunity.id, _within(Opportunity.created_at, first, following))
    closed = {stage: (count, int(cents or 0)) for stage, count, cents in db.session.query(Opportunity.stage, db.func.count(Opportunity.id), db.func.sum(Opportunity.value_cents))
              .filter(Opportunity.closed_on >= first, Opportunity.closed_on < following).group_by(Opportunity.stage)}
    for stage, one, value in ((Opportunity.WON, "Oportunidades ganhas", "Valor ganho"), (Opportunity.LOST, "Oportunidades perdidas", "Valor perdido")):
        count, cents = closed.get(stage, (0, 0))
        yield one, "", count
        yield value, "money", cents


def _money(first, following):
    last = following - timedelta(days=1)
    issued = db.session.query(db.func.sum(Invoice.total_cents)).filter(Invoice.issued_on.between(first, last), Invoice.voided_on.is_(None)).scalar()
    spent = db.session.query(db.func.sum(Expense.total_cents)).filter(Expense.paid_on.between(first, last)).scalar()
    received = sum(cents for _day, cents in finance.received(first, last))
    yield "Faturado", "money", int(issued or 0)
    yield "Recebido", "money", received
    yield "Pago", "money", int(spent or 0)
    yield "Diferença", "money", received - int(spent or 0)


# ── What waits now ──

def _now(reader, day):
    sales = customers.report(day, day)
    return SimpleNamespace(
        leave=LeaveRequest.query.filter_by(status=LeaveRequest.PENDING).count(), corrections=AttendanceRequest.query.filter_by(status=AttendanceRequest.PENDING).count(),
        late_tasks=_count(Task.id, Task.status != Task.DONE, Task.due_on < day), open=sales["open"], late_sales=sales["late"],
        yearly=sum(subscriptions.yearly_on(item, day) for item in subscriptions.all_subscriptions()),
        money=finance.attention(reader, day), deadlines=finance.next_deadlines(day, AHEAD.days), alerts=people.alerts(day),
        renewals=[item for item in subscriptions.renewals(subscriptions.all_subscriptions(), day) if item.days <= 30],
        milestones=Milestone.query.join(Milestone.project).filter(Project.status.in_(Project.OPEN_STATES), Milestone.done_on.is_(None), Milestone.due_on <= day + AHEAD)
        .options(db.contains_eager(Milestone.project)).order_by(Milestone.due_on, Milestone.id).all())
