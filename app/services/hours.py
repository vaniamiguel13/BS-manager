"""Expected and worked hours by day, week, month and year, and the closing of each month."""
from datetime import timedelta
from types import SimpleNamespace

from .. import db, history
from ..attendance_time import period_bounds, to_local, utc_now
from ..holidays import holidays
from ..i18n import gettext as _
from ..models import AttendanceRequest, LeaveRequest, MonthClosure, Notification, WorkSession
from ..utils import today
from . import attendance, notices
from .attendance import AttendanceError, lock_users, slices_between

NONE = timedelta()


# ── Days ──

def counting_from(user):
    """The first day whose hours count: the first record in the app, but never before the person joined."""
    first = db.session.query(db.func.min(WorkSession.start)).filter(WorkSession.user_id == user.id, WorkSession.voided_at.is_(None)).scalar()
    if first is None:
        return None
    joined = user.record.starts_on if user.record else None
    return max(to_local(first).date(), joined) if joined else to_local(first).date()


def between(user, first, following):
    """Every day from first up to following, with what was expected and worked. Closed months show what was closed."""
    begins, now = counting_from(user), today()
    weekdays = {int(day) for day in user.working_weekdays.split(",")}
    leaves = LeaveRequest.query.filter(LeaveRequest.user_id == user.id, LeaveRequest.status == LeaveRequest.APPROVED, LeaveRequest.kind != LeaveRequest.REMOTE,
                                       LeaveRequest.start_date < following, LeaveRequest.end_date >= first).order_by(LeaveRequest.start_date, LeaveRequest.half).all()
    closed = {item.month: item.days for item in MonthClosure.query.filter(MonthClosure.user_id == user.id, MonthClosure.status == MonthClosure.CLOSED,
                                                                             MonthClosure.month >= first.replace(day=1), MonthClosure.month < following)}
    intervals = {}
    for item in slices_between(user.id, first, following):
        intervals.setdefault(item.day, []).append(item)
    found, day = [], first
    while day < following:
        away = [item for item in leaves if item.overlaps(day, day)]
        holiday = holidays(day.year).get(day)
        expected = timedelta(minutes=user.daily_minutes) if day.weekday() in weekdays and not holiday else NONE
        if any(not item.half for item in away) or len(away) > 1:
            expected = NONE
        elif away:
            expected /= 2
        worked = sum((item.duration for item in intervals.get(day, [])), NONE)
        if stored := closed.get(day.replace(day=1), {}).get(day.isoformat()):
            expected, worked = (timedelta(seconds=value) for value in stored)
        # Today is still going on, and hours from before the first record are not missing hours.
        counts = begins is not None and begins <= day < now
        found.append(SimpleNamespace(day=day, expected=expected if begins and day >= begins else NONE, worked=worked, intervals=intervals.get(day, []), leaves=away, holiday=holiday, counts=counts))
        day += timedelta(days=1)
    return found


def break_time(intervals):
    """How long the breaks between the intervals of one day lasted."""
    return sum((after.start - before.end for before, after in zip(intervals, intervals[1:]) if before.session.break_after), NONE)


def total(days):
    """What a group of days adds up to. The balance and extra hours only look at days already over."""
    over = [item for item in days if item.counts]
    extra = sum((max(item.worked - item.expected, NONE) for item in over if item.expected), NONE)
    rest = sum((item.worked for item in over if not item.expected), NONE)
    return SimpleNamespace(worked=sum((item.worked for item in days), NONE), expected=sum((item.expected for item in days), NONE), due=sum((item.expected for item in over), NONE),
                           balance=sum((item.worked - item.expected for item in over), NONE), extra=extra, rest=rest, days=sum(bool(item.worked) for item in days))


def weeks(days):
    """[(the total of a week, its days)]"""
    found = {}
    for item in days:
        found.setdefault(item.day - timedelta(days=item.day.weekday()), []).append(item)
    return [(total(items), items) for items in found.values()]


def next_month(first):
    return (first + timedelta(days=32)).replace(day=1)


def year(user, number):
    """Each month of a year up to the current one, and the balance accumulated since January."""
    begins, first = counting_from(user), today().replace(year=number, month=1, day=1)
    last = min(first.replace(year=number + 1), next_month(today().replace(day=1)))
    if begins is None or first >= last:
        return []
    days, closures, rows, balance = between(user, first, last), of_user(user, first, last), [], NONE
    while first < last:
        following = next_month(first)
        if begins < following:
            values = total([item for item in days if first <= item.day < following])
            balance += values.balance
            rows.append(SimpleNamespace(first=first, closure=closures.get(first), accumulated=balance, **vars(values)))
        first = following
    return rows


# ── Closing a month ──

def of_user(user, first, following):
    return {item.month: item for item in MonthClosure.query.filter(MonthClosure.user_id == user.id, MonthClosure.month >= first, MonthClosure.month < following)}


def closure(user, first):
    return of_user(user, first, next_month(first)).get(first)


def open_points(user, first):
    """What still has to be settled before this month can be confirmed or closed."""
    following = next_month(first)
    start, end = period_bounds(first, following)
    found = []
    if following > today():
        found.append(_("O mês ainda não terminou."))
    if WorkSession.query.filter(WorkSession.user_id == user.id, WorkSession.end.is_(None), WorkSession.voided_at.is_(None), WorkSession.start < end).first():
        found.append(_("Há uma picagem sem saída."))
    if AttendanceRequest.query.filter(AttendanceRequest.user_id == user.id, AttendanceRequest.status == AttendanceRequest.PENDING, AttendanceRequest.start < end, AttendanceRequest.end > start).first():
        found.append(_("Há uma correção de picagem por aprovar."))
    if LeaveRequest.query.filter(LeaveRequest.user_id == user.id, LeaveRequest.status == LeaveRequest.PENDING, LeaveRequest.kind != LeaveRequest.REMOTE,
                                 LeaveRequest.start_date < following, LeaveRequest.end_date >= first).first():
        found.append(_("Há uma ausência por aprovar."))
    return found


def _current(user, first, version):
    """Lock the person and return what is known about this month, unless it changed since it was shown."""
    lock_users(user.id)
    item = MonthClosure.query.filter_by(user_id=user.id, month=first).populate_existing().first()
    if version != (item.version if item else None):
        raise AttendanceError("Este mês foi alterado entretanto. Veja de novo as horas antes de continuar.")
    return item or MonthClosure(user_id=user.id, month=first, status=MonthClosure.OPEN)


def _settled(user, first, item):
    """Refuse a month that is already closed or still has something open."""
    if item.is_closed:
        raise AttendanceError("Este mês já está fechado.")
    if points := open_points(user, first):
        raise AttendanceError(" ".join(points))


def _days(user, first):
    return {item.day.isoformat(): [round(value.total_seconds()) for value in (item.expected, item.worked)] for item in between(user, first, next_month(first))}


def _store(action, item, **values):
    for name, value in values.items():
        setattr(item, name, value)
    db.session.add(item)
    db.session.flush()
    history.record(action, item)


def confirm(user, first, version):
    """The person agrees with the hours of a month that is over."""
    item = _current(user, first, version)
    _settled(user, first, item)
    if item.is_open:
        _store("confirmou", item, status=MonthClosure.CONFIRMED, days=_days(user, first), confirmed_at=utc_now())
        month = f"{first:%Y-%m}"
        notices.tell(notices.administrators(user), Notification.DECIDE, f"confirmed:{user.id}:{month}", "{name} confirmou as horas de {month}", "attendance.sheet", {"user": user.id, "mes": month},
                     name=user.name, month=f"{first:%m/%Y}")


def close(user, first, actor, version):
    """Freeze the hours of a month. Without a confirmation it stays visible that there was none."""
    item = _current(user, first, version)
    _settled(user, first, item)
    _store("fechou", item, status=MonthClosure.CLOSED, days=_days(user, first), closed_at=utc_now(), closed_by_id=actor.id)
    notices.settle(f"confirmed:{user.id}:{first:%Y-%m}")


def reopen(user, first, version):
    """Let a month change again."""
    attendance.reopen(_current(user, first, version))


def team(people, first):
    """One line per person for a month: totals, state and what is missing to close it."""
    rows = []
    for person in people:
        values = total(between(person, first, next_month(first)))
        item = closure(person, first)
        if person.active or values.worked or item:
            rows.append(SimpleNamespace(person=person, closure=item, points=[] if item and item.is_closed else open_points(person, first), **vars(values)))
    return rows


def to_confirm(user):
    """Last month, when this person worked in it and did not confirm it yet."""
    first = (today().replace(day=1) - timedelta(days=1)).replace(day=1)
    start, end = period_bounds(first, next_month(first))
    worked = WorkSession.query.filter(WorkSession.user_id == user.id, WorkSession.voided_at.is_(None), WorkSession.start >= start, WorkSession.start < end).first()
    item = closure(user, first)
    return first if worked and (item is None or item.is_open) else None
