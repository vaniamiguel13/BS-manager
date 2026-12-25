"""Expected and worked hours by day, week, month and year, and the closing of each month."""
from datetime import timedelta
from types import SimpleNamespace

from .. import db, history
from ..attendance_time import period_bounds, split_sessions, to_local, utc_now
from ..holidays import holidays
from ..i18n import gettext as _
from ..models import AttendanceRequest, LeaveRequest, MonthClosure, Notification, StaffRecord, WorkSession
from ..utils import today
from . import attendance, notices
from .attendance import AttendanceError, lock_users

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
    return between_many([user], first, following)[user.id]


def between_many(people, first, following):
    """{user_id: days} for several people at once, using a fixed number of queries."""
    if not people:
        return {}
    ids, now = [person.id for person in people], today()
    first_records = dict(db.session.query(WorkSession.user_id, db.func.min(WorkSession.start)).filter(
        WorkSession.user_id.in_(ids), WorkSession.voided_at.is_(None)).group_by(WorkSession.user_id))
    joined_on = dict(db.session.query(StaffRecord.user_id, StaffRecord.starts_on).filter(
        StaffRecord.user_id.in_(ids), StaffRecord.starts_on.is_not(None)))
    leaves_by_user = {}
    for item in LeaveRequest.query.filter(LeaveRequest.user_id.in_(ids), LeaveRequest.status == LeaveRequest.APPROVED, LeaveRequest.kind != LeaveRequest.REMOTE,
                                          LeaveRequest.start_date < following, LeaveRequest.end_date >= first).order_by(LeaveRequest.start_date, LeaveRequest.half):
        leaves_by_user.setdefault(item.user_id, []).append(item)
    # An anonymised person cannot confirm a changed month again. Keep the hours they confirmed.
    frozen = MonthClosure.status == MonthClosure.CLOSED
    anonymised = [person.id for person in people if person.anonymised_at]
    if anonymised:
        frozen = db.or_(frozen, db.and_(MonthClosure.status == MonthClosure.CONFIRMED, MonthClosure.user_id.in_(anonymised)))
    snapshots = {}
    for item in MonthClosure.query.filter(MonthClosure.user_id.in_(ids), frozen,
                                          MonthClosure.month >= first.replace(day=1), MonthClosure.month < following):
        snapshots.setdefault(item.user_id, {})[item.month] = item.days
    start, end = period_bounds(first, following)
    sessions = WorkSession.query.filter(WorkSession.user_id.in_(ids), WorkSession.start < end,
                                        db.or_(WorkSession.end.is_(None), WorkSession.end > start),
                                        WorkSession.voided_at.is_(None)).order_by(WorkSession.start).all()
    intervals_by_user = {}
    for item in split_sessions(sessions, first, following):
        intervals_by_user.setdefault(item.session.user_id, {}).setdefault(item.day, []).append(item)
    result = {}
    for user in people:
        first_seen = first_records.get(user.id)
        begins = (max(to_local(first_seen).date(), joined_on[user.id]) if user.id in joined_on else to_local(first_seen).date()) if first_seen else None
        weekdays = {int(day) for day in user.working_weekdays.split(",")}
        leaves = leaves_by_user.get(user.id, ())
        stored_months = snapshots.get(user.id, {})
        intervals = intervals_by_user.get(user.id, {})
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
            # Today is still going on, and hours from before the first record are not missing hours.
            counts = begins is not None and begins <= day < now
            snapshot = stored_months.get(day.replace(day=1), {})
            if stored := snapshot.get(day.isoformat()):
                expected, worked = (timedelta(seconds=value) for value in stored)
                if "_since" in snapshot:
                    counts = snapshot["_since"] is not None and snapshot["_since"] <= day.isoformat()
                else:
                    # Older months only recorded durations. Expected hours always contributed to the balance.
                    counts = bool(expected) or counts
            elif begins is None or day < begins or (user.left_on and day > user.left_on):
                expected = NONE
            found.append(SimpleNamespace(day=day, expected=expected, worked=worked, intervals=intervals.get(day, []), leaves=away, holiday=holiday, counts=counts))
            day += timedelta(days=1)
        result[user.id] = found
    return result


def break_time(intervals):
    """How long the breaks between the intervals of one day lasted."""
    return sum((max(after.start - before.end, NONE) for before, after in zip(intervals, intervals[1:]) if before.session.break_after), NONE)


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
    if first >= last:
        return []
    days, closures, rows, balance = between(user, first, last), of_user(user, first, last), [], NONE
    while first < last:
        following = next_month(first)
        month = [item for item in days if first <= item.day < following]
        counted = next((item.day for item in month if item.counts), None)
        if counted or (begins and begins < following):
            values = total(month)
            balance += values.balance
            since = min(filter(None, (begins, counted)))
            rows.append(SimpleNamespace(first=first, since=since, closure=closures.get(first), accumulated=balance, **vars(values)))
        first = following
    return rows


# ── Closing a month ──

def of_user(user, first, following):
    return {item.month: item for item in MonthClosure.query.filter(MonthClosure.user_id == user.id, MonthClosure.month >= first, MonthClosure.month < following)}


def closure(user, first):
    return of_user(user, first, next_month(first)).get(first)


def _pending(start, end):
    """Moving an existing shift affects both its original and proposed dates."""
    original = AttendanceRequest.session.has(db.and_(WorkSession.user_id == AttendanceRequest.user_id,
                                                     WorkSession.start < end, WorkSession.end > start))
    return db.and_(AttendanceRequest.status == AttendanceRequest.PENDING,
                   db.or_(db.and_(AttendanceRequest.start < end, AttendanceRequest.end > start), original))


def open_points(user, first):
    """What still has to be settled before this month can be confirmed or closed."""
    following = next_month(first)
    start, end = period_bounds(first, following)
    found = []
    if following > today():
        found.append(_("O mês ainda não terminou."))
    if WorkSession.query.filter(WorkSession.user_id == user.id, WorkSession.end.is_(None), WorkSession.voided_at.is_(None), WorkSession.start < end).first():
        found.append(_("Há uma picagem sem saída."))
    if AttendanceRequest.query.filter(AttendanceRequest.user_id == user.id, _pending(start, end)).first():
        found.append(_("Há uma correção de picagem por aprovar."))
    if LeaveRequest.query.filter(LeaveRequest.user_id == user.id, LeaveRequest.status == LeaveRequest.PENDING, LeaveRequest.kind != LeaveRequest.REMOTE,
                                 LeaveRequest.start_date < following, LeaveRequest.end_date >= first).first():
        found.append(_("Há uma ausência por aprovar."))
    return found


def _current(user, first, version):
    """Lock the person and return what is known about this month, unless it changed since it was shown."""
    lock_users(user.id)
    if user.anonymised_at:
        raise AttendanceError("Colaborador inválido.", 404)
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
    return _snapshot(between(user, first, next_month(first)))


def _snapshot(days):
    snapshot = {item.day.isoformat(): [round(value.total_seconds()) for value in (item.expected, item.worked)] for item in days}
    snapshot["_since"] = next((item.day.isoformat() for item in days if item.counts), None)
    return snapshot


def _changed(item, snapshot):
    if "_since" not in item.days:
        return item.days != {key: value for key, value in snapshot.items() if key != "_since"}
    return item.days != snapshot


def recheck_confirmed(user):
    """The account or staff record changed under the person's lock."""
    for item in MonthClosure.query.filter_by(user_id=user.id, status=MonthClosure.CONFIRMED):
        if _changed(item, _days(user, item.month)):
            attendance.reopen(item)


def recheck_holidays(*changes):
    """Recalculate confirmed hours by month, after locking the team and refreshing the holiday calendar."""
    affected = {}
    for item in MonthClosure.query.filter_by(status=MonthClosure.CONFIRMED).options(db.joinedload(MonthClosure.user)).populate_existing():
        if item.user.anonymised_at:
            continue
        if any(day.month == item.month.month and (day.year == item.month.year or yearly and day.year < item.month.year)
               for day, yearly in changes):
            affected.setdefault(item.month, []).append(item)
    for first, items in affected.items():
        days = between_many([item.user for item in items], first, next_month(first))
        for item in items:
            if _changed(item, _snapshot(days[item.user_id])):
                attendance.reopen(item)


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
        notices.settle(f"month:{month}", f"reopened:{month}", user_ids=[user.id])
        notices.tell(notices.administrators(user), Notification.DECIDE, f"confirmed:{user.id}:{month}", "{name} confirmou as horas de {month}", "attendance.sheet", {"user": user.id, "mes": month},
                     name=user.name, month=f"{first:%m/%Y}")


def close(user, first, actor, version):
    """Freeze the hours of a month. Without a confirmation it stays visible that there was none."""
    item = _current(user, first, version)
    _settled(user, first, item)
    snapshot = _days(user, first)
    if not item.is_open and _changed(item, snapshot):
        attendance.reopen(item)
        return False
    _store("fechou", item, status=MonthClosure.CLOSED, days=snapshot, closed_at=utc_now(), closed_by_id=actor.id)
    month = f"{first:%Y-%m}"
    notices.settle(f"confirmed:{user.id}:{month}")
    notices.settle(f"month:{month}", f"reopened:{month}", user_ids=[user.id])
    return True


def reopen(user, first, version):
    """Let a month change again."""
    attendance.reopen(_current(user, first, version))


def team(people, first):
    """One line per person for a month: totals, state and what is missing to close it."""
    if not people:
        return []
    following = next_month(first)
    start, end = period_bounds(first, following)
    ids = [person.id for person in people]
    days_by_user = between_many(people, first, following)
    closures = {item.user_id: item for item in MonthClosure.query.filter(MonthClosure.user_id.in_(ids), MonthClosure.month == first)}
    open_ids = [person.id for person in people if not (closures.get(person.id) and closures[person.id].is_closed)]
    unclosed = set(db.session.scalars(db.select(WorkSession.user_id).where(
        WorkSession.user_id.in_(open_ids), WorkSession.end.is_(None), WorkSession.voided_at.is_(None), WorkSession.start < end).distinct())) if open_ids else set()
    pending_req = set(db.session.scalars(db.select(AttendanceRequest.user_id).where(
        AttendanceRequest.user_id.in_(open_ids), _pending(start, end)).distinct())) if open_ids else set()
    pending_leave = set(db.session.scalars(db.select(LeaveRequest.user_id).where(
        LeaveRequest.user_id.in_(open_ids), LeaveRequest.status == LeaveRequest.PENDING, LeaveRequest.kind != LeaveRequest.REMOTE,
        LeaveRequest.start_date < following, LeaveRequest.end_date >= first).distinct())) if open_ids else set()
    ongoing = following > today()
    rows = []
    for person in people:
        values = total(days_by_user[person.id])
        item = closures.get(person.id)
        if person.active or values.worked or item:
            if item and item.is_closed:
                points = []
            else:
                points = [*([] if not ongoing else [_("O mês ainda não terminou.")]),
                          *([] if person.id not in unclosed else [_("Há uma picagem sem saída.")]),
                          *([] if person.id not in pending_req else [_("Há uma correção de picagem por aprovar.")]),
                          *([] if person.id not in pending_leave else [_("Há uma ausência por aprovar.")])]
            rows.append(SimpleNamespace(person=person, closure=item, points=points, **vars(values)))
    return rows


def to_confirm(user):
    """Last month, when this person worked in it and did not confirm it yet."""
    first = (today().replace(day=1) - timedelta(days=1)).replace(day=1)
    start, end = period_bounds(first, next_month(first))
    worked = WorkSession.query.filter(WorkSession.user_id == user.id, WorkSession.voided_at.is_(None), WorkSession.start < end,
                                      db.or_(WorkSession.end.is_(None), WorkSession.end > start)).first()
    item = closure(user, first)
    return first if worked and (item is None or item.is_open) else None
