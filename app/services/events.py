"""Shared events: when repeating ones take place, who was invited, and the private calendar link."""
import hashlib
import secrets
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from flask import current_app

from .. import db, history
from ..attendance_time import NonexistentLocalTime, local_to_utc, utc_now
from ..holidays import holidays, is_working_day
from ..i18n import gettext as _
from ..models import CalendarFeed, Event, EventGuest, LeaveRequest, Notification, User
from ..utils import full_url, today
from . import notices
from .attendance import lock_users
from .subscriptions import add_months

STEP = {"semanal": 7, "quinzenal": 14}
FEED_PAST, FEED_AHEAD = 60, 365


def occurrences(event, first, following, *, include_cancelled=False):
    """Each time the event takes place from first up to following, as items with its start and end."""
    length = (event.end or event.start) - event.start
    begins, at = event.start.date(), event.start.time()
    # An event that started before the period may still be going on.
    until = (event.repeats_until + timedelta(days=1) if event.repeats_until < date(9999, 1, 1) else date(9999, 1, 1)) if event.repeats_until and event.repeats else following
    earliest, last = first - timedelta(days=length.days + 1), min(following, until, date(9999, 1, 1))
    skipped = {item.day for item in event.skips} if event.repeats and not include_cancelled else ()
    if not event.repeats:
        days = [begins]
    elif event.repeats == "diaria":
        count = (last - max(begins, earliest)).days
        days = [day for day in (max(begins, earliest) + timedelta(days=index) for index in range(max(count, 0))) if day == begins or is_working_day(day)]
    elif event.repeats == "mensal":
        months = max(0, (earliest.year - begins.year) * 12 + earliest.month - begins.month)
        days = []
        while (day := add_months(begins, months, begins.day)) < last:
            days.append(day)
            months += 1
    else:
        step = STEP[event.repeats]
        day = begins + timedelta(days=max(0, -(-(earliest - begins).days // step)) * step)
        days = []
        while day < last:
            days.append(day)
            day += timedelta(days=step)
    opens, closes = datetime.combine(first, time.min), datetime.combine(following, time.min)
    found = []
    for day in days:
        start = datetime.combine(day, at)
        end = start + length
        # A whole-day event keeps its last day; a timed one that ends at midnight is over by then.
        reaches = end >= opens if event.all_day else end > opens or start >= opens
        if day not in skipped and start < closes and reaches:
            found.append(SimpleNamespace(event=event, day=day, start=start, end=end if event.end else None))
    return found


def scheduled_on(event, day):
    """Whether this series has a meeting starting that day, even if it was cancelled."""
    if not event.repeats or day is None or not 1900 <= day.year <= 9998:
        return False
    return any(item.day == day for item in occurrences(event, day, day + timedelta(days=1), include_cancelled=True))


def between(first, following, query=None):
    """Every event of these days, in order."""
    opens, closes = datetime.combine(first, time.min), datetime.combine(following, time.min)
    found = (Event.query if query is None else query).filter(Event.start < closes, db.or_(
        db.and_(Event.repeats == "", db.or_(Event.start >= opens, Event.end >= opens)),
        db.and_(Event.repeats != "", db.or_(Event.repeats_until.is_(None), Event.repeats_until >= first - timedelta(days=731)))))
    items = [item for event in found.options(db.selectinload(Event.skips)) for item in occurrences(event, first, following)]
    return sorted(items, key=lambda item: (item.start, item.event.id))


def since_the_start(query, day):
    """Everything that has taken place up to a day, in order."""
    first = query.with_entities(db.func.min(Event.start)).scalar()
    return between(first.date(), day + timedelta(days=1), query) if first and first.date() <= day else []


def upcoming(event, day):
    """Look ahead one year, starting no earlier than the first scheduled meeting."""
    first = max(day, event.start.date())
    following = date(9999, 1, 1) if first.year >= 9998 else first + timedelta(days=366)
    return occurrences(event, first, following)


def next_of_each(query, moment):
    """The next time of each event that starts after a moment, in order."""
    found = []
    for event in query.filter(db.or_(Event.start > moment, Event.repeats != "")).options(db.selectinload(Event.skips)):
        item = next((item for item in upcoming(event, moment.date()) if item.start > moment), None)
        found += [item] if item else []
    return sorted(found, key=lambda item: (item.start, item.event.id))


# ── Guests ──

def invite(event, people, changed):
    """Keep exactly these guests. When the time changed, everybody is asked again. Returns whoever has to answer."""
    kept = {guest.user_id: guest for guest in event.guests}
    chosen = {person.id for person in people}
    if chosen != set(kept):
        history.touch(event, "title")
    event.guests = [guest for guest in event.guests if guest.user_id in chosen] + [EventGuest(user_id=person.id) for person in people if person.id not in kept]
    if changed:
        for guest in event.guests:
            guest.reply = guest.replied_at = None
    if gone := set(kept) - chosen:
        notices.settle(f"event:{event.id}", user_ids=gone)
    return people if changed else [person for person in people if person.id not in kept]


def ask(event, people, author, changed):
    notices.tell(people, Notification.EVENT, f"event:{event.id}", "Mudou de data: {title}" if changed else "Convite de {name}: {title}", "calendar.show_event", {"event_id": event.id}, title=event.title, name=author.name)


def invitations(user, day):
    """Events still to come that this person has not answered: (event, its next time)."""
    waiting = Event.query.join(EventGuest).filter(EventGuest.user_id == user.id, EventGuest.reply.is_(None),
                                                  db.or_(Event.repeats != "", Event.start >= datetime.combine(day, time.min))).options(db.selectinload(Event.skips), db.joinedload(Event.created_by))
    found = [(event, next(iter(upcoming(event, day)), None)) for event in waiting]
    return sorted(((event, item) for event, item in found if item), key=lambda pair: pair[1].start)


# ── Private calendar link ──

def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def new_feed(user):
    """A new private address. The one before stops working. Returns the secret, which is not stored."""
    lock_users(user.id)
    token = secrets.token_urlsafe(32)
    db.session.merge(CalendarFeed(user_id=user.id, token_hash=_digest(token), created_at=utc_now(), last_used_at=None))
    return token


def feed_owner(token):
    """The active person this address belongs to, if any."""
    token_hash = _digest(token)
    feed = CalendarFeed.query.join(User, User.id == CalendarFeed.user_id).filter(CalendarFeed.token_hash == token_hash, User.active).first()
    if feed is None:
        return None
    if feed.last_used_at is None or utc_now() - feed.last_used_at > timedelta(hours=1):
        db.session.execute(db.update(CalendarFeed).where(CalendarFeed.user_id == feed.user_id, CalendarFeed.token_hash == token_hash)
                           .values(last_used_at=utc_now()).execution_options(synchronize_session=False))
        db.session.commit()
    return feed.user


def _text(value):
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")


def _feed_utc(value):
    """Convert a local wall time to UTC for iCalendar, shifting spring-forward gap times per RFC 5545."""
    try:
        return local_to_utc(value, fold=0)
    except NonexistentLocalTime:
        return value.replace(tzinfo=ZoneInfo(current_app.config["APP_TIMEZONE"]), fold=0).astimezone(timezone.utc)


def _fold(line):
    """No line of the file may have more than 75 bytes; the rest continues after a space."""
    parts, size = [""], 0
    for character in line:
        width = len(character.encode())
        if size + width > (75 if len(parts) == 1 else 74):
            parts.append("")
            size = 0
        parts[-1] += character
        size += width
    return "\r\n ".join(parts)


def calendar_file(user):
    """This person's calendar in the iCalendar format (RFC 5545): holidays, their own absences without the reason,
    events for everyone, and those they organise or were invited to. Descriptions stay in the app."""
    day = today()
    first, following = day - timedelta(days=FEED_PAST), day + timedelta(days=FEED_AHEAD)
    stamp = f"{utc_now().astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//BS-manager//PT", "CALSCALE:GREGORIAN", "METHOD:PUBLISH", "X-WR-CALNAME:Management", "REFRESH-INTERVAL;VALUE=DURATION:PT6H", "X-PUBLISHED-TTL:PT6H"]

    def add(uid, title, start, end, link=None):
        whole = not isinstance(start, datetime)
        lines.extend(["BEGIN:VEVENT", f"UID:{uid}@bs-manager", f"DTSTAMP:{stamp}", f"SUMMARY:{_text(title)}"])
        if whole:
            pairs = (("DTSTART", start), ("DTEND", end))
            for name, value in pairs:
                if value is not None:
                    lines.append(f"{name};VALUE=DATE:{value:%Y%m%d}")
        else:
            start_utc = _feed_utc(start)
            end_utc = _feed_utc(end) if end is not None else None
            if end_utc is not None and end_utc <= start_utc:
                end_utc = start_utc + (end - start)
            lines.append(f"DTSTART:{start_utc:%Y%m%dT%H%M%SZ}")
            if end_utc is not None:
                lines.append(f"DTEND:{end_utc:%Y%m%dT%H%M%SZ}")
        if link:
            lines.append(f"URL:{link}")
        lines.extend(["TRANSP:TRANSPARENT"] if whole else [])
        lines.append("END:VEVENT")

    for number in range(first.year, following.year + 1):
        for on, name in sorted(holidays(number).items()):
            if first <= on < following:
                add(f"feriado-{on:%Y%m%d}", _(name), on, on + timedelta(days=1))
    for item in LeaveRequest.query.filter(LeaveRequest.user_id == user.id, LeaveRequest.status == LeaveRequest.APPROVED, LeaveRequest.kind != LeaveRequest.REMOTE,
                                          LeaveRequest.end_date >= first, LeaveRequest.start_date < following).order_by(LeaveRequest.start_date):
        title = _("Ausência") + (f" · {_(LeaveRequest.HALVES[item.half])}" if item.half else "")
        add(f"ausencia-{item.id}", title, item.start_date, item.end_date + timedelta(days=1))
    mine = Event.query.filter(db.or_(~Event.guests.any(), Event.created_by_id == user.id, Event.guests.any(db.and_(EventGuest.user_id == user.id, db.or_(EventGuest.reply.is_(None), EventGuest.reply != "nao")))))
    for item in between(first, following, mine):
        event = item.event
        link = full_url("calendar.show_event", event_id=event.id, dia=item.day.isoformat() if event.repeats else None)
        if event.all_day:
            add(f"evento-{event.id}-{item.day:%Y%m%d}", event.title, item.start.date(), (item.end or item.start).date() + timedelta(days=1), link)
        else:
            add(f"evento-{event.id}-{item.day:%Y%m%d}", event.title, item.start, item.end, link)
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"
