"""Who goes to the office on each day. Working remotely is the default, so people only mark the days they go."""
from datetime import timedelta

from .. import db
from ..holidays import holidays
from ..models import LeaveRequest, OfficeDay, User
from .attendance import lock_users


def days(first, count):
    return [first + timedelta(days=index) for index in range(count)]


def present(first, last):
    """{day: people at the office}, by name. An exception for a day wins over the usual weekdays."""
    people = User.query.filter(User.active).order_by(User.name).all()
    exceptions = {(item.user_id, item.day): item.present for item in OfficeDay.query.filter(OfficeDay.day >= first, OfficeDay.day <= last)}
    away = LeaveRequest.query.filter(LeaveRequest.status == LeaveRequest.APPROVED, LeaveRequest.kind != LeaveRequest.REMOTE, LeaveRequest.start_date <= last,
                                     LeaveRequest.end_date >= first).all()
    found = {}
    for day in days(first, (last - first).days + 1):
        halves = {}
        for item in away:
            if item.overlaps(day, day):
                halves[item.user_id] = 2 if item.half is None else halves.get(item.user_id, 0) + 1
        absent = {user_id for user_id, count in halves.items() if count >= 2}
        found[day] = [person for person in people if person.id not in absent and exceptions.get((person.id, day), usual(person, day))]
    return found


def usual(person, day):
    return str(day.weekday()) in person.office_weekdays.split(",") and day not in holidays(day.year)


def mark(person, day, going):
    """Go, or do not go, on one day. Back to the usual, the exception disappears."""
    lock_users(person.id)
    found = db.session.get(OfficeDay, (person.id, day), populate_existing=True)
    if going == usual(person, day):
        if found:
            db.session.delete(found)
    elif found:
        found.present = going
    else:
        db.session.add(OfficeDay(user_id=person.id, day=day, present=going))


def set_usual(person, weekdays):
    """Change the usual weekdays. Exceptions already made for coming days stay."""
    lock_users(person.id)
    person.office_weekdays = ",".join(sorted(set(weekdays)))
