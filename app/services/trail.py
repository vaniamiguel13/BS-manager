"""Every change kept by the app in one list, newest first: records, hours, leave and accounts."""
from datetime import timedelta
from types import SimpleNamespace

from .. import db, history
from ..attendance_time import period_bounds
from ..i18n import gettext as _
from ..models import (AttendanceAudit, Contact, Document, Equipment, Expense, Grant, Invoice, LeaveAudit, LeaveRequest, Organisation, Project, RecordChange, StaffRecord, Subscription, Task, User,
                      WorkSession)
from ..utils import format_recorded

ATTENDANCE, LEAVE = "picagens", "ausencias"
# What can be chosen: the name and the kinds of record it covers. Hours and leave also have their own audit.
GROUPS = {
    "contas": ("Utilizadores e definições", ("user", "setting")),
    ATTENDANCE: ("Picagens", ("month_closure",)),
    LEAVE: ("Férias e ausências", ("leave_carryover", "company_holiday")),
    "comercial": ("Comercial", ("organisation", "contact", "opportunity", "pilot", "follow_up", "organisation_file", "activity", "plan", "subscription", "charge")),
    "financas": ("Finanças", ("expense", "invoice", "budget", "recurring_cost", "travel_rate", "expense_category", "funding_grant", "grant_line", "grant_deadline")),
    "projetos": ("Projetos e tarefas", ("project", "milestone", "task")),
    "pessoas": ("Pessoas", ("staff_record", "equipment", "document", "training", "announcement")),
}
# Clocking in and out every day is not a change.
ATTENDANCE_ACTIONS = {"manual": "{person} acrescentou", "correct": "{person} corrigiu", "void": "{person} anulou"}
LEAVE_ACTIONS = {"request": "{person} pediu", "aprovar": "{person} aprovou", "rejeitar": "{person} rejeitou", "cancelar": "{person} cancelou"}
ATTENDANCE_FIELDS = {"start": "Entrada", "end": "Saída", "note": "Nota"}
LEAVE_FIELDS = {"status": "Estado", "kind": "Tipo", "start_date": "De", "end_date": "Até", "half": "Duração", "review_note": "Nota da decisão"}
LEAVE_CHOICES = {"status": {"pendente": "Pendente", "aprovado": "Aprovado", "rejeitado": "Rejeitado", "cancelado": "Cancelado"}, "kind": LeaveRequest.KINDS, "half": LeaveRequest.HALVES}
# Which page shows a kind of record.
PAGES = {
    "organisation": (Organisation, "customers.show", "organisation_id"), "subscription": (Subscription, "subscriptions.show", "subscription_id"),
    "expense": (Expense, "expenses.show", "expense_id"), "invoice": (Invoice, "invoices.show", "invoice_id"), "funding_grant": (Grant, "finance.grant", "grant_id"),
    "project": (Project, "projects.show", "project_id"), "task": (Task, "todo.show", "task_id"), "equipment": (Equipment, "equipment.show", "equipment_id"),
    "document": (Document, "documents.show", "document_id"), "user": (User, "admin.edit_user", "user_id"),
}


def find(group="", actor_id=None, first=None, last=None):
    """A query of "source:id", newest first, for the changes that match every filter given."""
    def narrow(model, source, *conditions):
        found = db.select(db.literal(source).label("source"), model.id.label("id"), model.recorded_at.label("at")).where(*conditions)
        if actor_id:
            found = found.where(model.actor_id == actor_id)
        if first:
            found = found.where(model.recorded_at >= period_bounds(first, first + timedelta(days=1))[0])
        if last:
            found = found.where(model.recorded_at < period_bounds(last, last + timedelta(days=1))[1])
        return found

    parts = [narrow(RecordChange, "record", *([RecordChange.kind.in_(GROUPS[group][1])] if group else []))]
    if group in ("", ATTENDANCE):
        parts.append(narrow(AttendanceAudit, ATTENDANCE, AttendanceAudit.action.in_(ATTENDANCE_ACTIONS)))
    if group in ("", LEAVE):
        parts.append(narrow(LeaveAudit, LEAVE))
    merged = db.union_all(*parts).subquery()
    return db.select(merged.c.source + ":" + db.cast(merged.c.id, db.String)).order_by(merged.c.at.desc(), merged.c.source, merged.c.id.desc())


def describe(marks):
    """What the page shows for these "source:id", in the same order."""
    found = [(source, int(key)) for source, key in (mark.split(":") for mark in marks)]
    ids = {source: [key for name, key in found if name == source] for source in ("record", ATTENDANCE, LEAVE)}
    shown = {}
    for source, describe_all in (("record", _records), (ATTENDANCE, _attendance), (LEAVE, _leave)):
        if ids[source]:
            shown |= {(source, key): entry for key, entry in describe_all(ids[source])}
    return [shown[mark] for mark in found]


def _records(ids):
    rows = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter(RecordChange.id.in_(ids)).all()
    wanted = {}
    for row in rows:
        wanted.setdefault(row.kind, set()).add(row.record_id)
    # Only link to what still exists. An account, a staff record and a contact are named here, because their history never holds a name.
    kept = {kind: {key for key, in db.session.query(model.id).filter(model.id.in_(wanted[kind]))} for kind, (model, _endpoint, _name) in PAGES.items() if kind in wanted}
    if "user" in kept:  # Nothing is left to edit in an anonymised account.
        kept["user"] -= {key for key, in db.session.query(User.id).filter(User.anonymised_at.is_not(None))}
    names = {"user": dict(db.session.query(User.id, User.name).filter(User.id.in_(wanted.get("user", ())))),
             "contact": dict(db.session.query(Contact.id, Contact.name).filter(Contact.id.in_(wanted.get("contact", ()))))}
    records = {key: (user_id, name) for key, user_id, name in db.session.query(StaffRecord.id, User.id, User.name).join(User, StaffRecord.user_id == User.id).filter(StaffRecord.id.in_(wanted.get("staff_record", ())))}
    organisations = {key for key, in db.session.query(Organisation.id).filter(Organisation.id.in_({row.organisation_id for row in rows} - {None}))}
    for row in rows:
        entry, page = history.describe(row), None
        if row.kind == "staff_record" and row.record_id in records:
            user_id, entry["title"] = records[row.record_id]
            page = ("people.show", {"user_id": user_id})
        elif row.record_id in kept.get(row.kind, ()):
            page = (PAGES[row.kind][1], {PAGES[row.kind][2]: row.record_id})
        elif row.organisation_id in organisations:
            page = ("customers.show", {"organisation_id": row.organisation_id})
        entry["title"] = entry["title"] or names.get(row.kind, {}).get(row.record_id, "")
        yield row.id, SimpleNamespace(**entry, page=page, reason="")


def _entry(audit, actions, kind, person, fields, page, reason=""):
    actor = audit.actor.name if audit.actor else _("Sistema")
    return audit.id, SimpleNamespace(sentence=_(actions[audit.action], person=actor), kind=_(kind), title=person.name, at=audit.recorded_at, fields=fields, page=page, reason=reason)


def _changed(audit, labels, choices={}):
    """[(label, [before, after])] of the values that differ, or [(label, [value])] of a new record."""
    before, after = audit.before or {}, audit.after or {}

    def written(name, value):
        return _(choices[name].get(value, value)) if name in choices and value else format_recorded(value) if value else "—"
    return [(_(label), ([written(name, before.get(name))] if before else []) + [written(name, after.get(name))]) for name, label in labels.items() if (before.get(name) or "") != (after.get(name) or "")]


def _attendance(ids):
    for audit, record, person in db.session.query(AttendanceAudit, WorkSession, User).join(WorkSession, WorkSession.id == AttendanceAudit.session_id).join(User, User.id == WorkSession.user_id) \
            .options(db.joinedload(AttendanceAudit.actor)).filter(AttendanceAudit.id.in_(ids)):
        yield _entry(audit, ATTENDANCE_ACTIONS, "Picagem", person, _changed(audit, ATTENDANCE_FIELDS), ("attendance.history", {"session_id": record.id}), audit.reason)


def _leave(ids):
    for audit, record, person in db.session.query(LeaveAudit, LeaveRequest, User).join(LeaveRequest, LeaveRequest.id == LeaveAudit.leave_id).join(User, User.id == LeaveRequest.user_id) \
            .options(db.joinedload(LeaveAudit.actor)).filter(LeaveAudit.id.in_(ids)):
        yield _entry(audit, LEAVE_ACTIONS, "Ausência", person, _changed(audit, LEAVE_FIELDS, LEAVE_CHOICES), ("leave.history", {"leave_id": record.id}))
