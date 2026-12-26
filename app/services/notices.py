"""Telling people what concerns them. Nothing here knows the other services, so all of them can use it."""
from datetime import timedelta

from flask import current_app
from sqlalchemy.dialects import postgresql, sqlite

from .. import db
from ..attendance_time import to_local, utc_now
from ..i18n import gettext as _
from ..models import AttendanceRequest, LeaveRequest, Notification, Preference, ProjectMember, Task, User

# Notifications already read are removed after some days, and any other after more.
READ_DAYS, ALL_DAYS = 60, 180


def on_day(day):
    """Dates travel inside the text, and are written the same way in both languages."""
    return f"{day:%d/%m/%Y}"


def period(first, last):
    return on_day(first) if first == last else f"{on_day(first)} – {on_day(last)}"


def address(item):
    """The page a notification is about."""
    return current_app.url_map.bind("localhost").build(item.endpoint, {name: value for name, value in item.place.items() if name != "_anchor"}) \
        + (f"#{item.place['_anchor']}" if "_anchor" in item.place else "")


def sentence(item):
    """The text in the reader's language, with who it is about and the date when these are kept apart."""
    text = _(item.text, **{name: value for name, value in item.values.items() if not name.startswith("_")})
    return (f"{item.values['_about']}: " if "_about" in item.values else "") + text + (f" ({item.values['_on']})" if "_on" in item.values else "")


def chosen(user_id, name):
    """What this person chose under this name, or nothing."""
    found = db.session.get(Preference, (user_id, name), populate_existing=True)
    return found.value if found else []


def administrators(*but):
    return User.query.filter(User.active, User.is_admin, User.id.not_in([person.id for person in but])).all()


def deciders(person, medical=False):
    """Who decides about this person's leave and hours: the person they answer to or, without one, the administrators.
    Medical leave always goes to the administrators."""
    lead = None if medical or not person.active or person.record is None else person.record.manager
    return [lead] if lead and lead.active else administrators(person)


def leave_requested(person, record):
    # The kind is left out: whoever may know it reads it on the page.
    tell(deciders(person, medical=record.kind == LeaveRequest.MEDICAL), Notification.DECIDE, f'leave:{record.id}',
         '{name} pediu uma ausência: {period}', 'leave.index', name=person.name, period=period(record.start_date, record.end_date))


def correction_requested(person, proposal):
    tell(deciders(person), Notification.DECIDE, f'correction:{proposal.id}', '{name} pediu a correção de uma picagem: {date}', 'attendance.index',
         name=person.name, date=on_day(to_local(proposal.start)))


def reassign_reviews(person):
    """Move outstanding requests to the new reviewer, including ones the previous reviewer had already read."""
    leaves = LeaveRequest.query.filter_by(user_id=person.id, status=LeaveRequest.PENDING).filter(LeaveRequest.kind != LeaveRequest.MEDICAL).all()
    corrections = AttendanceRequest.query.filter_by(user_id=person.id, status=AttendanceRequest.PENDING).all()
    keys = [f"leave:{item.id}" for item in leaves] + [f"correction:{item.id}" for item in corrections]
    if keys:
        Notification.query.filter(Notification.kind == Notification.DECIDE, Notification.key.in_(keys)).delete(synchronize_session=False)
        for item in leaves:
            leave_requested(person, item)
        for item in corrections:
            correction_requested(person, item)


def tell(people, kind, key, text, endpoint, place=None, again=True, **values):
    """Tell each of these people. With the same key it replaces what was said before and counts as new, or is left
    alone when again is off. Whoever turned this kind off is not told."""
    recipients = sorted({person.id for person in people if person and person.active})
    _tell(recipients, kind, [(key, text, endpoint, place, values)], again)


def tell_dates(user, found):
    """Send today's reminders together, keeping earlier reminders and their read status."""
    if user.active:
        _tell([user.id], Notification.DATE, found, again=False)


def _tell(recipients, kind, messages, again):
    if not recipients or not messages:
        return
    preferences = db.select(Preference.user_id, Preference.value).where(Preference.name == Preference.QUIET, Preference.user_id.in_(recipients))
    quiet = {user_id for user_id, kinds in db.session.execute(preferences) if kind in kinds}
    rows = [{"user_id": user_id, "kind": kind, "key": key, "text": text, "values": values, "endpoint": endpoint, "place": place or {}, "created_at": utc_now(), "read_at": None}
            for user_id in recipients if user_id not in quiet for key, text, endpoint, place, values in messages]
    if not rows:
        return
    db.session.flush()
    insert = (postgresql if db.engine.dialect.name == "postgresql" else sqlite).insert(Notification)
    same = {"index_elements": ["user_id", "key"]}
    db.session.execute(insert.on_conflict_do_update(**same, set_={name: insert.excluded[name] for name in rows[0] if name not in ("user_id", "key")}) if again
                       else insert.on_conflict_do_nothing(**same), rows)


def _read(*conditions):
    db.session.execute(db.update(Notification).where(Notification.read_at.is_(None), *conditions).values(read_at=utc_now()).execution_options(synchronize_session=False))


def _about(keys):
    """A key also covers those that continue it, such as the same task on another date."""
    return db.or_(*(db.or_(Notification.key == key, Notification.key.startswith(key + ":", autoescape=True)) for key in keys))


def settle(*keys, user_ids=None):
    """These were dealt with, for everyone or for some people, so they no longer wait to be read."""
    if not keys:
        return
    _read(_about(keys), *([] if user_ids is None else [Notification.user_id.in_(user_ids)]))


def settle_dates(user, found):
    """Dates that no longer have to be watched stop waiting to be read."""
    _read(Notification.user_id == user.id, Notification.kind == Notification.DATE, Notification.key.not_in(found))


def forget(*keys, user_ids=None):
    """Remove everything said about records that no longer exist or are no longer accessible."""
    if not keys:
        return
    query = Notification.query.filter(_about(keys))
    if user_ids is not None:
        if not user_ids:
            return
        query = query.filter(Notification.user_id.in_(user_ids))
    query.delete(synchronize_session=False)


def read_all(user):
    _read(Notification.user_id == user.id)


def waiting(user):
    return Notification.query.filter_by(user_id=user.id, read_at=None)


def visit(user, endpoint, path):
    """Opening a page reads the notifications about it. Returns how many are left."""
    unread = waiting(user)
    counts = dict(unread.with_entities(Notification.endpoint, db.func.count(Notification.id)).group_by(Notification.endpoint).all())
    if endpoint not in counts:
        return sum(counts.values())
    # Only the current endpoint needs a comparison of the full path and query string.
    found = unread.filter(Notification.endpoint == endpoint).with_entities(Notification.id, Notification.endpoint, Notification.place).all()
    opened = [item.id for item in found if address(item).split("#")[0] == path]
    if opened:
        _read(Notification.id.in_(opened))
        db.session.commit()
    counts[endpoint] = len(found) - len(opened)
    return sum(counts.values())


def recent(user):
    return Notification.query.filter_by(user_id=user.id).order_by(Notification.created_at.desc(), Notification.id.desc())


def start_over(user, *, reset_reviews=True):
    """Clear notices that no longer apply and check dates again after an access change."""
    gone = [Notification.kind == Notification.DATE]
    if reset_reviews:
        gone.append(Notification.kind == Notification.DECIDE)
    elif not user.can("financas", edit=True):
        # Only expense approvals depend on access to a business area.
        gone.append(db.and_(Notification.kind == Notification.DECIDE, Notification.key.startswith("expense:", autoescape=True)))
    if not user.can("comercial"):
        gone.append(Notification.key.startswith("step-given:", autoescape=True))
    Notification.query.filter(Notification.user_id == user.id, db.or_(*gone)).delete(synchronize_session=False)
    if not user.is_admin:
        held = Notification.query.filter(Notification.user_id == user.id, Notification.kind.in_((Notification.TASK, Notification.MENTION))).all()
        by_task = {}
        for item in held:
            parts = item.key.split(":")
            if parts[0] in ("task", "mention") and len(parts) >= 2 and parts[1].isdigit():
                by_task.setdefault(int(parts[1]), []).append(item.id)
        if by_task:
            member_of = db.select(ProjectMember.project_id).where(ProjectMember.user_id == user.id)
            allowed = set(db.session.scalars(db.select(Task.id).where(
                Task.id.in_(by_task),
                db.or_(db.and_(Task.project_id.is_(None), db.or_(Task.created_by_id == user.id, Task.assignee_id == user.id)),
                       Task.project_id.in_(member_of)),
            )))
            drop = [nid for task_id, nids in by_task.items() if task_id not in allowed for nid in nids]
            if drop:
                Notification.query.filter(Notification.id.in_(drop)).delete(synchronize_session=False)
    user.notified_on = None


def forget_old(user):
    now = utc_now()
    Notification.query.filter(Notification.user_id == user.id, db.or_(Notification.read_at < now - timedelta(days=READ_DAYS), Notification.created_at < now - timedelta(days=ALL_DAYS))) \
        .delete(synchronize_session=False)


def choose(user, name, value):
    """Store a choice about how the app looks to this person, or go back to the default with nothing chosen."""
    found = db.session.get(Preference, (user.id, name), populate_existing=True)
    if not value:
        if found:
            db.session.delete(found)
    elif found:
        found.value = value
    else:
        db.session.add(Preference(user_id=user.id, name=name, value=value))
