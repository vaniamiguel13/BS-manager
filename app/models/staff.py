from datetime import date, timedelta
import secrets

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from .. import db
from ..utils import now, today
from ..db_types import UTCDateTime
from ..attendance_time import utc_now
from .shared import one_of, typed_project
from .time import LeaveCarryover


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    active = db.Column(db.Boolean, default=True, nullable=False)
    vacation_days = db.Column(db.Integer, default=22, nullable=False)
    color = db.Column(db.String(7), default="#3b82f6", nullable=False)
    created_at = db.Column(db.DateTime, default=now, nullable=False)

    session_token = db.Column(db.String(64), nullable=False, default=lambda: secrets.token_hex(32), server_default="", index=True, unique=True)
    working_weekdays = db.Column(db.String(13), nullable=False, default="0,1,2,3,4", server_default="0,1,2,3,4")
    daily_minutes = db.Column(db.Integer, nullable=False, default=480, server_default="480")
    # Remote is the usual place of work; these are the weekdays this person normally goes to the office.
    office_weekdays = db.Column(db.String(13), nullable=False, default="", server_default="")
    # The history says that these changed, never what they were.
    PRIVATE = ("name", "email")
    # The last day on which the app looked for dates to tell this person about.
    notified_on = db.Column(db.Date)
    # The secret of the second step is made from this and the server's key, so neither is enough alone. Without since, it is not confirmed yet.
    two_step_salt = db.Column(db.String(64))
    two_step_since = db.Column(UTCDateTime())
    # The last code used, by its number of half minutes. The same code never works twice.
    two_step_last = db.Column(db.Integer)
    # Last day in the company. Personal data is kept for some years after it.
    left_on = db.Column(db.Date)
    anonymised_at = db.Column(UTCDateTime())

    def entitlement(self, year):
        override = db.session.get(LeaveAllowance, (self.id, year))
        return override.days if override else self.vacation_days

    sessions = db.relationship(
        "WorkSession", back_populates="user", cascade="all, delete-orphan", foreign_keys="WorkSession.user_id"
    )
    tasks = db.relationship("TaskEntry", back_populates="user", cascade="all, delete-orphan")
    leaves = db.relationship(
        "LeaveRequest",
        back_populates="user",
        cascade="all, delete-orphan",
        foreign_keys="LeaveRequest.user_id",
    )

    areas = db.relationship("AreaAccess", cascade="all, delete-orphan")
    record = db.relationship("StaffRecord", uselist=False, back_populates="user", foreign_keys="StaffRecord.user_id")

    def can(self, area, edit=False):
        """Whether this person may open a business area, or change it when edit is set."""
        if area not in AreaAccess.AREAS:
            raise ValueError(f"Unknown area: {area}")
        level = AreaAccess.EDIT if self.is_admin else next((a.level for a in self.areas if a.area == area), None)
        return level == AreaAccess.EDIT or (level == AreaAccess.VIEW and not edit)

    @classmethod
    def with_area(cls, area):
        """Active people who may open a business area, by name."""
        return cls.query.filter(cls.active, db.or_(cls.is_admin, cls.areas.any(AreaAccess.area == area))).order_by(cls.name).all()

    def leads(self, person):
        """Whether that person answers directly to this one, who then reviews their leave and corrections."""
        return person.active and person.record is not None and person.record.manager_id == self.id

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
        self.end_sessions()

    def end_sessions(self):
        """Every device has to sign in again, and links to choose a password stop working."""
        self.session_token = secrets.token_hex(32)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def has_password(self):
        """New accounts have none until the person opens the link an administrator gave them."""
        return bool(self.password_hash)

    @property
    def is_active(self):
        return self.active

    def open_session(self):
        return WorkSession.query.filter_by(user_id=self.id, end=None, voided_at=None).first()

    def vacation_used(self, year, include_pending=True, until=None):
        statuses = [LeaveRequest.APPROVED] + ([LeaveRequest.PENDING] if include_pending else [])
        requests = LeaveRequest.query.filter(
            LeaveRequest.user_id == self.id,
            LeaveRequest.kind == "ferias",
            LeaveRequest.status.in_(statuses),
            LeaveRequest.start_date <= date(year, 12, 31),
            LeaveRequest.end_date >= date(year, 1, 1),
        ).all()
        return sum(r.working_days(year, until) for r in requests)

    def carryover(self, year):
        """Days left from the year before, if an administrator carried any over."""
        return db.session.get(LeaveCarryover, (self.id, year))

    def vacation_balance(self, year):
        return self.vacation_estimate(year)[0]

    def vacation_estimate(self, year, proposal=None):
        """Available days now and after a proposal. A backdated request can still use days carried over."""
        used = self.vacation_used(year)
        requested = proposal.working_days(year) if proposal and proposal.kind == "ferias" else 0
        available = self.entitlement(year) - used
        carried = self.carryover(year)
        if carried is None:
            return available, available - requested
        if today() <= carried.until:
            available += carried.days
            return available, available - requested
        taken = self.vacation_used(year, until=carried.until)
        eligible = proposal.working_days(year, carried.until) if requested else 0
        return available + min(carried.days, taken), available - requested + min(carried.days, taken + eligible)

    def vacation_needed(self, year):
        """Days that have to come from this year's own entitlement."""
        carried = self.carryover(year)
        return self.vacation_used(year) - (min(carried.days, self.vacation_used(year, until=carried.until)) if carried else 0)


class AreaAccess(db.Model):
    """What someone who is not an administrator may open in a business area. No row means no access."""
    AREAS = {"comercial": "Comercial", "financas": "Finanças", "pessoas": "Pessoas"}
    VIEW = "ver"
    EDIT = "editar"

    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True)
    area = db.Column(db.String(20), primary_key=True)
    level = db.Column(db.String(10), nullable=False)
    __table_args__ = (
        db.CheckConstraint("area IN ('comercial','financas','pessoas')", name="ck_area_access_area"),
        db.CheckConstraint("level IN ('ver','editar')", name="ck_area_access_level"),
    )


class WorkSession(db.Model):
    """UTC attendance interval. Voided rows remain available to administrators."""
    __table_args__ = (
        db.CheckConstraint('"end" IS NULL OR "end" > start', name="ck_work_session_positive"),
        db.Index("uq_work_session_open", "user_id", unique=True,
                 postgresql_where=db.text('"end" IS NULL AND voided_at IS NULL'),
                 sqlite_where=db.text('"end" IS NULL AND voided_at IS NULL')),
    )
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    start = db.Column(UTCDateTime(), nullable=False, index=True)
    end = db.Column(UTCDateTime())
    note = db.Column(db.String(255), default="")
    edited_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    voided_at = db.Column(UTCDateTime())
    # This interval ended for a break, not for the day.
    break_after = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    user = db.relationship("User", back_populates="sessions", foreign_keys=[user_id])
    edited_by = db.relationship("User", foreign_keys=[edited_by_id])

    @property
    def duration(self):
        return max((self.end or utc_now()) - self.start, timedelta())

    @property
    def hours(self):
        return self.duration.total_seconds() / 3600

    @property
    def looks_forgotten(self):
        """So long that the clock-out was probably missed."""
        return self.duration >= timedelta(hours=12)


class AttendanceAudit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("work_session.id"), nullable=False, index=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    action = db.Column(db.String(20), nullable=False)
    recorded_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    reason = db.Column(db.String(500), nullable=False)
    before = db.Column(db.JSON)
    after = db.Column(db.JSON, nullable=False)
    actor = db.relationship("User")


class AttendanceRequest(db.Model):
    """An employee's proposed attendance record; only an administrator's approval applies it."""
    __table_args__ = (
        db.CheckConstraint('"end" > start', name="ck_attendance_request_positive"),
        db.CheckConstraint("status IN ('pendente','aprovado','rejeitado','cancelado')", name="ck_attendance_request_status"),
        db.Index("uq_attendance_request_pending", "session_id", unique=True,
                 postgresql_where=db.text("status = 'pendente'"), sqlite_where=db.text("status = 'pendente'")),
    )
    PENDING = "pendente"
    APPROVED = "aprovado"
    REJECTED = "rejeitado"
    CANCELLED = "cancelado"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    # Without a session version the employee reported a missing record; approval fills in session_id.
    session_id = db.Column(db.Integer, db.ForeignKey("work_session.id"))
    session_version = db.Column(db.Integer)
    start = db.Column(UTCDateTime(), nullable=False)
    end = db.Column(UTCDateTime(), nullable=False)
    note = db.Column(db.String(255), nullable=False, default="")
    reason = db.Column(db.String(400), nullable=False)
    status = db.Column(db.String(20), nullable=False, default=PENDING, index=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    reviewer_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    reviewed_at = db.Column(UTCDateTime())
    review_note = db.Column(db.String(500), nullable=False, default="")
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}

    user = db.relationship("User", foreign_keys=[user_id])
    session = db.relationship("WorkSession")
    reviewer = db.relationship("User", foreign_keys=[reviewer_id])

    @property
    def is_missing_record(self):
        return self.session_version is None

    @property
    def is_stale(self):
        """The record changed after this request was written, so approving it would undo that change."""
        return not self.is_missing_record and (
            self.session.voided_at is not None or self.session.version != self.session_version)

    @property
    def duration(self):
        return self.end - self.start


class TaskEntry(db.Model):
    """Registo de uma tarefa realizada (descrição do trabalho feito num dia)."""

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False, index=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id", name="fk_task_entry_project"), index=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id", name="fk_task_entry_task"), index=True)
    typed_project = typed_project()
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, default="")
    hours = db.Column(db.Float, default=0.0, nullable=False)
    created_at = db.Column(db.DateTime, default=now, nullable=False)

    user = db.relationship("User", back_populates="tasks")
    project = db.relationship("Project")
    task = db.relationship("Task")


class LeaveRequest(db.Model):
    __table_args__ = (
        db.CheckConstraint('end_date >= start_date', name='ck_leave_dates'),
        db.CheckConstraint("status IN ('pendente','aprovado','rejeitado','cancelado')", name='ck_leave_status'),
        db.CheckConstraint("kind IN ('ferias','falta','baixa','formacao','teletrabalho','outro')", name='ck_leave_kind'),
        db.CheckConstraint("half IS NULL OR (half IN ('manha','tarde') AND start_date = end_date)", name='ck_leave_half'),
    )
    PENDING = "pendente"
    APPROVED = "aprovado"
    REJECTED = "rejeitado"
    CANCELLED = "cancelado"

    KINDS = {
        "ferias": "Férias",
        "falta": "Falta",
        "baixa": "Baixa médica",
        "formacao": "Formação",
        "teletrabalho": "Teletrabalho",
        "outro": "Outro",
    }
    REMOTE = "teletrabalho"
    # Health data: a team lead only learns the dates, and never decides.
    MEDICAL = "baixa"
    HALVES = {"manha": "Só de manhã", "tarde": "Só de tarde"}

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    kind = db.Column(db.String(20), default="ferias", nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    # Part of a single day, or None for whole days.
    half = db.Column(db.String(10))
    reason = db.Column(db.String(500), default="")
    status = db.Column(db.String(20), default=PENDING, nullable=False, index=True)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    working_weekdays = db.Column(db.String(13), nullable=False, default="0,1,2,3,4", server_default="0,1,2,3,4")
    __mapper_args__ = {"version_id_col": version}
    reviewer_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    reviewed_at = db.Column(db.DateTime)
    review_note = db.Column(db.String(500), default="")
    created_at = db.Column(db.DateTime, default=now, nullable=False)

    user = db.relationship("User", back_populates="leaves", foreign_keys=[user_id])
    reviewer = db.relationship("User", foreign_keys=[reviewer_id])

    @property
    def kind_label(self):
        return self.KINDS.get(self.kind, self.kind)

    @property
    def is_remote(self):
        """Remote work is a place of work, not an absence."""
        return self.kind == self.REMOTE

    def label_for(self, viewer):
        """Colleagues learn who works remotely, but only that someone else is unavailable. A team lead also
        learns the type, except for medical leave."""
        if self.is_remote or viewer.is_admin or viewer.id == self.user_id or (self.kind != self.MEDICAL and viewer.leads(self.user)):
            return self.kind_label
        return "Indisponível"

    def dates(self):
        d = self.start_date
        while d <= self.end_date:
            yield d
            d += timedelta(days=1)

    def working_days(self, year=None, until=None):
        weekdays = {int(day) for day in (self.working_weekdays or "0,1,2,3,4").split(',')}
        from ..holidays import holidays
        days = sum(1 for d in self.dates() if d.weekday() in weekdays and d not in holidays(d.year)
                   and (year is None or d.year == year) and (until is None or d <= until))
        return days / 2 if self.half and days else days

    def overlaps(self, start: date, end: date, half=None):
        """A morning and an afternoon of the same day do not overlap."""
        return self.start_date <= end and start <= self.end_date and (not self.half or not half or self.half == half)


class Event(db.Model):
    """Evento partilhado no calendário da equipa (reuniões, prazos, etc.)."""

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, default="")
    start = db.Column(db.DateTime, nullable=False, index=True)
    end = db.Column(db.DateTime)
    all_day = db.Column(db.Boolean, default=False, nullable=False)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(db.DateTime, default=now, nullable=False)
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id", name="fk_event_organisation"), index=True)
    REPEATS = {"": "Não se repete", "diaria": "Todos os dias úteis", "semanal": "Todas as semanas", "quinzenal": "De duas em duas semanas", "mensal": "Todos os meses"}
    repeats = db.Column(db.String(10), nullable=False, default="", server_default="")
    repeats_until = db.Column(db.Date)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (one_of("repeats", REPEATS, "ck_event_repeats"),)

    created_by = db.relationship("User")
    organisation = db.relationship("Organisation")
    guests = db.relationship("EventGuest", back_populates="event", cascade="all, delete-orphan")
    skips = db.relationship("EventSkip", back_populates="event", cascade="all, delete-orphan", order_by="EventSkip.day")


class LeaveAudit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    leave_id = db.Column(db.Integer, db.ForeignKey('leave_request.id'), nullable=False, index=True)
    actor_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    action = db.Column(db.String(20), nullable=False)
    recorded_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    before = db.Column(db.JSON)
    after = db.Column(db.JSON, nullable=False)
    actor = db.relationship('User')


class LeaveAllowance(db.Model):
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), primary_key=True)
    year = db.Column(db.Integer, primary_key=True)
    days = db.Column(db.Integer, nullable=False)
    __table_args__ = (db.CheckConstraint('days >= 0 AND days <= 366', name='ck_allowance_days'),)


class LoginThrottle(db.Model):
    key = db.Column(db.String(64), primary_key=True)
    failures = db.Column(db.Integer, nullable=False, default=0)
    window_start = db.Column(UTCDateTime(), nullable=False)
    blocked_until = db.Column(UTCDateTime())


class Feedback(db.Model):
    """A problem or idea about the app, sent from the page it concerns."""
    KINDS = {"problema": "Problema", "ideia": "Ideia"}
    NEW = "novo"
    PLANNED = "planeado"
    STATUSES = {NEW: "Novo", PLANNED: "Planeado", "feito": "Feito", "recusado": "Não avançamos"}
    OPEN = (NEW, PLANNED)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    kind = db.Column(db.String(10), nullable=False)
    body = db.Column(db.String(2000), nullable=False)
    page = db.Column(db.String(500), nullable=False)
    browser = db.Column(db.String(255), nullable=False, default="")
    status = db.Column(db.String(10), nullable=False, default=NEW, index=True)
    reply = db.Column(db.String(1000), nullable=False, default="")
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    reviewer_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    reviewed_at = db.Column(UTCDateTime())
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        db.CheckConstraint("kind IN ('problema','ideia')", name="ck_feedback_kind"),
        db.CheckConstraint("status IN ('novo','planeado','feito','recusado')", name="ck_feedback_status"),
    )

    user = db.relationship("User", foreign_keys=[user_id])
    reviewer = db.relationship("User", foreign_keys=[reviewer_id])
