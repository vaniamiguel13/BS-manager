"""Projects and the work planned in them. The hours already worked stay in the work log."""
from datetime import timedelta

from sqlalchemy.orm import validates

from .. import db
from ..attendance_time import utc_now
from ..db_types import UTCDateTime
from .customers import search_key
from .shared import one_of


class ProjectMember(db.Model):
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True, index=True)


class Project(db.Model):
    """Work with a beginning and an end. Only its members and administrators open it."""
    ACTIVE, CLOSED, TEMPLATE = "ativo", "concluido", "modelo"
    OPEN_STATES = {"planeado": "Planeado", ACTIVE: "Ativo", "pausado": "Em pausa"}
    # A template is never worked on: new projects copy its tasks and milestones.
    STATES = {**OPEN_STATES, CLOSED: "Concluído", TEMPLATE: "Modelo"}

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    name_key = db.Column(db.String(240), nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default=ACTIVE, index=True)
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), index=True)
    lead_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    starts_on = db.Column(db.Date)
    ends_on = db.Column(db.Date)
    budget_hours = db.Column(db.Integer)
    value_cents = db.Column(db.BigInteger)
    description = db.Column(db.String(4000), nullable=False, default="")
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        one_of("status", STATES, "ck_project_status"),
        db.CheckConstraint("ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on", name="ck_project_dates"),
        db.CheckConstraint("budget_hours > 0 AND value_cents >= 0", name="ck_project_amounts"),
    )

    organisation = db.relationship("Organisation")
    lead = db.relationship("User", foreign_keys=[lead_id])
    members = db.relationship("User", secondary="project_member", order_by="User.name")
    milestones = db.relationship("Milestone", back_populates="project", order_by="Milestone.due_on, Milestone.id")

    @validates("name")
    def _index_name(self, _key, value):
        self.name_key = search_key(value)
        return value

    @property
    def is_open(self):
        return self.status in self.OPEN_STATES

    @property
    def is_template(self):
        return self.status == self.TEMPLATE


class Milestone(db.Model):
    """A date the project works towards."""
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    due_on = db.Column(db.Date, nullable=False, index=True)
    done_on = db.Column(db.Date)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    project = db.relationship("Project", back_populates="milestones")


class Task(db.Model):
    """Something to do, by someone, until a date. A task may live outside any project."""
    TODO, DOING, DONE = "porfazer", "emcurso", "feito"
    OPEN_STATES = {TODO: "Por fazer", DOING: "Em curso", "espera": "À espera"}
    STATES = {**OPEN_STATES, DONE: "Feito"}
    # From the most to the least urgent.
    PRIORITIES = {"urgente": "Urgente", "alta": "Alta", "normal": "Normal", "baixa": "Baixa"}
    REPEATS = {"diaria": "Todos os dias de trabalho", "semanal": "Todas as semanas", "quinzenal": "De duas em duas semanas", "mensal": "Todos os meses",
               "trimestral": "De três em três meses", "anual": "Todos os anos"}

    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), index=True)
    milestone_id = db.Column(db.Integer, db.ForeignKey("milestone.id"), index=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.String(4000), nullable=False, default="")
    status = db.Column(db.String(20), nullable=False, default=TODO, index=True)
    priority = db.Column(db.String(20), nullable=False, default="normal")
    assignee_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    due_on = db.Column(db.Date, index=True)
    estimate_hours = db.Column(db.Float)
    repeats = db.Column(db.String(20))
    repeat_day = db.Column(db.Integer)  # Day of the month, so the 31st does not become the 28th after February.
    done_at = db.Column(UTCDateTime())
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        one_of("status", STATES, "ck_task_status"),
        one_of("priority", PRIORITIES, "ck_task_priority"),
        one_of("repeats", REPEATS, "ck_task_repeats"),
        db.CheckConstraint("(done_at IS NOT NULL) = (status = 'feito')", name="ck_task_done"),
        db.CheckConstraint("repeats IS NULL OR due_on IS NOT NULL", name="ck_task_repeat_date"),
        db.CheckConstraint("estimate_hours > 0", name="ck_task_estimate"),
    )

    project = db.relationship("Project")
    milestone = db.relationship("Milestone")
    assignee = db.relationship("User", foreign_keys=[assignee_id])
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    checklist = db.relationship("ChecklistItem", order_by="ChecklistItem.id", cascade="all, delete-orphan")
    comments = db.relationship("TaskComment", back_populates="task", order_by="TaskComment.id", cascade="all, delete-orphan")

    @property
    def is_open(self):
        return self.status != self.DONE


class ChecklistItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    done = db.Column(db.Boolean, nullable=False, default=False)


class TaskComment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), nullable=False, index=True)
    author_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    body = db.Column(db.String(4000), nullable=False)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    task = db.relationship("Task", back_populates="comments")
    author = db.relationship("User")
    mentions = db.relationship("TaskMention", back_populates="comment", cascade="all, delete-orphan")


class TaskMention(db.Model):
    """Someone called into a comment, until they open the task."""
    comment_id = db.Column(db.Integer, db.ForeignKey("task_comment.id"), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True, index=True)
    seen_at = db.Column(UTCDateTime())
    comment = db.relationship("TaskComment", back_populates="mentions")
    user = db.relationship("User")


class Timer(db.Model):
    """The task a person is working on right now. Stopping it adds the time to the work log."""
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True)
    task_id = db.Column(db.Integer, db.ForeignKey("task.id"), nullable=False, index=True)
    started_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    task = db.relationship("Task")

    @property
    def elapsed(self):
        return max(utc_now() - self.started_at, timedelta())
