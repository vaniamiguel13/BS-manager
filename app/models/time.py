"""Working time and the calendar: office days, closed months, leave carried over, holidays, guests and private links."""
from .. import db
from ..attendance_time import utc_now
from ..db_types import UTCDateTime
from .shared import one_of


class OfficeDay(db.Model):
    """An exception to someone's usual office days: they go on this day, or do not."""
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True)
    day = db.Column(db.Date, primary_key=True, index=True)
    present = db.Column(db.Boolean, nullable=False)


class MonthClosure(db.Model):
    """The hours of one person's month as they confirmed them. Once closed, nothing in that month changes."""
    OPEN, CONFIRMED, CLOSED = "aberto", "confirmado", "fechado"
    STATES = {OPEN: "Por confirmar", CONFIRMED: "Confirmado", CLOSED: "Fechado"}

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    month = db.Column(db.Date, nullable=False)  # Its first day.
    status = db.Column(db.String(20), nullable=False)
    # {day: [expected seconds, worked seconds]}. New snapshots also record "_since" (first counted day or null).
    days = db.Column(db.JSON, nullable=False)
    confirmed_at = db.Column(UTCDateTime())
    closed_at = db.Column(UTCDateTime())
    closed_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (one_of("status", STATES, "ck_month_closure_status"), db.UniqueConstraint("user_id", "month", name="uq_month_closure"))

    user = db.relationship("User", foreign_keys=[user_id])
    closed_by = db.relationship("User", foreign_keys=[closed_by_id])

    @property
    def is_closed(self):
        return self.status == self.CLOSED

    @property
    def is_open(self):
        return self.status == self.OPEN

    @property
    def title(self):
        return f"{self.month:%m/%Y} · {self.user.name}"


class LeaveCarryover(db.Model):
    """Leave left from the year before, to be taken until a date. Counted in half days."""
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True)
    year = db.Column(db.Integer, primary_key=True)
    half_days = db.Column(db.Integer, nullable=False)
    until = db.Column(db.Date, nullable=False)
    __table_args__ = (db.CheckConstraint("half_days BETWEEN 1 AND 732", name="ck_leave_carryover_days"),)

    user = db.relationship("User")

    @property
    def days(self):
        return self.half_days / 2

    @property
    def id(self):
        """The history keeps these changes by person."""
        return self.user_id

    @property
    def title(self):
        return f"{self.user.name} · {self.year}"


class LeaveDocument(db.Model):
    """Proof of a medical leave, for the person and People. A team lead never learns it exists."""
    id = db.Column(db.Integer, primary_key=True)
    leave_id = db.Column(db.Integer, db.ForeignKey("leave_request.id"), nullable=False, index=True)
    file_id = db.Column(db.Integer, db.ForeignKey("stored_file.id"), nullable=False, unique=True)

    leave = db.relationship("LeaveRequest", backref=db.backref("documents", order_by="LeaveDocument.id"))
    file = db.relationship("StoredFile")


class CompanyHoliday(db.Model):
    """A local holiday or a day the company is closed, besides the national holidays."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    day = db.Column(db.Date, nullable=False)
    yearly = db.Column(db.Boolean, nullable=False, default=False)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}


class Setting(db.Model):
    """A choice administrators make inside the app."""
    name = db.Column(db.String(40), primary_key=True)
    value = db.Column(db.String(200), nullable=False)


class EventGuest(db.Model):
    """Someone invited to an event and what they answered."""
    REPLIES = {"sim": "Vou", "talvez": "Talvez", "nao": "Não vou"}

    event_id = db.Column(db.Integer, db.ForeignKey("event.id"), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True, index=True)
    reply = db.Column(db.String(10))
    replied_at = db.Column(UTCDateTime())
    __table_args__ = (one_of("reply", REPLIES, "ck_event_guest_reply"),)

    event = db.relationship("Event", back_populates="guests")
    user = db.relationship("User")


class EventSkip(db.Model):
    """One day on which a repeating event does not take place."""
    event_id = db.Column(db.Integer, db.ForeignKey("event.id"), primary_key=True)
    day = db.Column(db.Date, primary_key=True)

    event = db.relationship("Event", back_populates="skips")


class CalendarFeed(db.Model):
    """A private address from which a calendar program reads this person's calendar. Only its hash is kept."""
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    last_used_at = db.Column(UTCDateTime())

    user = db.relationship("User")
