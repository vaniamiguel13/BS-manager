"""Everything the app keeps about one person: a copy for them, and what is erased some years after they leave."""
from datetime import date, datetime
import csv
import io
import json
import re
import tempfile
import unicodedata
import zipfile

from sqlalchemy import Text, cast, inspect

from .. import db, history
from ..attendance_time import utc_now
from ..csv_files import csv_text
from ..i18n import gettext as _
from ..models import (AreaAccess, AttendanceAudit, AttendanceRequest, CalendarFeed, Document, DocumentEdition, DocumentReading, EquipmentLoan, Event, EventGuest, Expense, Feedback, LeaveAllowance,
                      LeaveAudit, LeaveCarryover, LeaveDocument, LeaveRequest, MonthClosure, Notification, OfficeDay, Preference, ProjectMember, RecordChange, RecoveryCode, SavedFilter, SignIn,
                      StaffChecklist, StaffRecord, StaffStep, StoredFile, Task, TaskComment, TaskEntry, TaskMention, Timer, Training, User, WorkSession)
from ..money import edit_money
from . import authentication, notices, settings, todo
from .attendance import lock_users
from .subscriptions import add_months

# What the app keeps about a person: the name of the file, the table and the column that says whose it is.
OWN = (
    ("conta", User, "id"), ("acessos", AreaAccess, "user_id"), ("ficha", StaffRecord, "user_id"), ("formacao", Training, "user_id"), ("documentos", Document, "user_id"),
    ("leituras", DocumentReading, "user_id"), ("equipamento", EquipmentLoan, "user_id"), ("listas", StaffChecklist, "user_id"),
    ("picagens", WorkSession, "user_id"), ("correcoes-de-picagens", AttendanceRequest, "user_id"), ("meses", MonthClosure, "user_id"), ("dias-no-escritorio", OfficeDay, "user_id"),
    ("ausencias", LeaveRequest, "user_id"), ("direito-anual", LeaveAllowance, "user_id"), ("dias-transitados", LeaveCarryover, "user_id"),
    ("registo-de-trabalho", TaskEntry, "user_id"), ("projetos", ProjectMember, "user_id"), ("tarefas", Task, "assignee_id"), ("comentarios-em-tarefas", TaskComment, "author_id"),
    ("mencoes", TaskMention, "user_id"), ("cronometro", Timer, "user_id"), ("despesas", Expense, "person_id"), ("eventos-criados", Event, "created_by_id"), ("convites", EventGuest, "user_id"),
    ("comentarios-sobre-a-aplicacao", Feedback, "user_id"), ("notificacoes", Notification, "user_id"), ("escolhas", Preference, "user_id"), ("filtros", SavedFilter, "user_id"),
    ("sessoes", SignIn, "user_id"), ("endereco-do-calendario", CalendarFeed, "user_id"),
)
# Columns that only say which colleague took care of a record of the company, or that go with a secret.
# A test compares both lists with the database, so a new table cannot be forgotten.
OTHERS = {
    "organisation.owner_id", "opportunity.owner_id", "activity.author_id", "follow_up.assignee_id", "follow_up.done_by_id", "stored_file.uploaded_by_id", "recurring_cost.created_by_id",
    "expense.decided_by_id", "payment.created_by_id", "bank_line.imported_by_id", "staff_record.manager_id", "document_edition.published_by_id", "staff_checklist.created_by_id",
    "staff_step.done_by_id", "announcement.created_by_id", "project.lead_id", "task.created_by_id", "work_session.edited_by_id", "attendance_audit.actor_id", "attendance_request.reviewer_id",
    "leave_request.reviewer_id", "leave_audit.actor_id", "feedback.reviewer_id", "record_change.actor_id", "subscription_change.actor_id", "month_closure.closed_by_id", "recovery_code.user_id",
}
SECRET = {"password_hash", "session_token", "two_step_salt", "two_step_last", "token_hash", "stamp"}
# Kept only so that a database update can prove that nothing changed.
OLD = {"typed_project", "typed_category", "version", "notified_on"}


# ── A copy of someone's data ──

def _columns(model):
    return [column for column in inspect(model).column_attrs if column.key not in SECRET | OLD]


def _value(item, attribute, names, person=None, own=False):
    value, column = getattr(item, attribute.key), attribute.columns[0]
    if own and value is not None:
        if isinstance(item, Event) and attribute.key == "organisation_id" and not person.can("comercial"):
            return ""
        if isinstance(item, Expense) and attribute.key in ("grant_line_id", "recurring_id") and not person.can("financas"):
            return ""
    if value is not None and column.foreign_keys:
        table = next(iter(column.foreign_keys)).column.table
        # Histories link to the number already exported in the attendance and leave tables.
        if table.name in ("work_session", "leave_request"):
            return value
        cache_key = ("timer_task" if own and isinstance(item, Timer) and table.name == "task" else table.name, value)
        if cache_key not in names:
            related = db.session.get(next(mapper.class_ for mapper in db.Model.registry.mappers if mapper.local_table is table), value)
            if own and table.name == "task":
                allowed = todo.trackable(person, related) if isinstance(item, Timer) else bool(related and todo.sees(person, related))
                names[cache_key] = related.title if allowed else ""
            else:
                names[cache_key] = getattr(related, "name", None) or getattr(related, "title", None) or value
        value = names[cache_key]
    if value is not None and attribute.key.endswith(("_cents", "_units")):  # Kept as whole hundredths.
        return edit_money(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return csv_text(value) if isinstance(value, str) else value


def label(model, name):
    """The heading of a column: the one the history uses, or one written here."""
    short = name.removesuffix("_id")
    return history.FIELDS.get((model.__tablename__, name)) or NAMES.get(short) or history.FIELDS.get(short)


# Columns that the history of changes never shows.
NAMES = {
    "id": "Número", "user": "Pessoa", "person": "Pessoa", "actor": "Pessoa", "author": "Autor", "created_by": "Criado por", "edited_by": "Editado por", "reviewer": "Decidido por", "decided_by": "Decidido por",
    "closed_by": "Fechado por", "done_by": "Concluído por", "created_at": "Criado em", "reviewed_at": "Decidido em", "decided_at": "Decidido em", "voided_at": "Anulado em", "confirmed_at": "Confirmado em",
    "closed_at": "Fechado em", "archived_at": "Arquivado em", "anonymised_at": "Anonimizado em", "recorded_at": "Registado em", "started_at": "Começou em", "seen_at": "Visto em", "read_at": "Lido em",
    "replied_at": "Respondido em", "last_seen_at": "Última utilização", "last_used_at": "Última leitura", "two_step_since": "Entrada em dois passos desde", "left_on": "Último dia na empresa",
    "date": "Data", "start": "Início", "end": "Fim", "start_date": "De", "end_date": "Até", "from_on": "De", "until_on": "Até", "repeats_until": "Repete-se até", "year": "Ano", "month": "Mês", "days": "Dias",
    "half_days": "Meios dias", "half": "Parte do dia", "hours": "Horas", "daily_minutes": "Minutos por dia", "office_weekdays": "Dias habituais no escritório", "present": "Vai ao escritório",
    "break_after": "Pausa a seguir", "all_day": "Dia inteiro", "repeat_day": "Dia da repetição", "area": "Área", "level": "Acesso", "review_note": "Nota da decisão", "file": "Ficheiro",
    "task": "Tarefa", "comment": "Comentário", "event": "Evento", "document": "Documento", "equipment": "Equipamento", "checklist": "Lista", "session": "Picagem", "session_version": "Versão da picagem",
    "leave": "Ausência", "recurring": "Despesa recorrente", "organisation": "Organização", "record": "Registo", "read_from": "Ler desde a edição", "reply": "Resposta", "page": "Página", "endpoint": "Página",
    "place": "Local", "key": "Assunto", "browser": "Navegador", "device": "Dispositivo", "text": "Texto", "value": "Valor", "values": "Valores", "filters": "Filtros", "action": "Ação", "changes": "Alterações",
    "before": "Antes", "after": "Depois",
}


def _table(model, items, names, person=None, own=False):
    """A header and one line for each record. Names of related records are looked up once and kept in names."""
    columns, out = _columns(model), io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow([_(label(model, column.key)) for column in columns])
    writer.writerows([_value(item, column, names, person=person, own=own) for column in columns] for item in items)
    return "\N{ZERO WIDTH NO-BREAK SPACE}" + out.getvalue()


def _records(person, own):
    """Every table and its lines. In their own copy a person does not find a leaving checklist, which the app does not
    show them either."""
    shown = (StaffChecklist.kind == StaffChecklist.JOINING,) if own else ()
    for name, model, column in OWN:
        found = model.query.filter(getattr(model, column) == person.id).order_by(*inspect(model).primary_key)
        if model is StaffChecklist:
            found = found.filter(*shown)
        elif model is Expense:
            found = found.filter(Expense.kind != Expense.COMPANY)
        items = found.all()
        if own and model is Task:
            items = [item for item in items if todo.sees(person, item)]
        yield name, model, items
    yield "passos-das-listas", StaffStep, StaffStep.query.join(StaffStep.checklist).filter(StaffChecklist.user_id == person.id, *shown).order_by(StaffStep.id).all()
    yield "historico-das-picagens", AttendanceAudit, AttendanceAudit.query.join(WorkSession, WorkSession.id == AttendanceAudit.session_id).filter(WorkSession.user_id == person.id) \
        .order_by(AttendanceAudit.id).all()
    yield "historico-das-ausencias", LeaveAudit, LeaveAudit.query.join(LeaveRequest, LeaveRequest.id == LeaveAudit.leave_id).filter(LeaveRequest.user_id == person.id).order_by(LeaveAudit.id).all()
    about = [("user", person.id)] + ([("staff_record", person.record.id)] if person.record else [])
    yield "historico-da-conta-e-da-ficha", RecordChange, RecordChange.query.filter(db.or_(*(db.and_(RecordChange.kind == kind, RecordChange.record_id == number) for kind, number in about))) \
        .order_by(RecordChange.id).all()


def _files(person):
    """Documents about this person or that they sent, by folder."""
    yield from (("documentos", edition.file_id) for edition in DocumentEdition.query.join(DocumentEdition.document).filter(Document.user_id == person.id, DocumentEdition.file_id.is_not(None)))
    yield from (("formacao", item.file_id) for item in Training.query.filter(Training.user_id == person.id, Training.file_id.is_not(None)))
    yield from (("ausencias", item.file_id) for item in LeaveDocument.query.join(LeaveDocument.leave).filter(LeaveRequest.user_id == person.id))
    yield from (("despesas", item.file_id) for item in Expense.query.filter(Expense.person_id == person.id, Expense.kind != Expense.COMPANY, Expense.file_id.is_not(None)))


def copy_for(person, own):
    """A ZIP with one table for each kind of record and every file."""
    out, names = tempfile.TemporaryFile(), {}
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as pack:
        for name, model, items in _records(person, own):
            if items:
                pack.writestr(f"{_(name)}.csv", _table(model, items, names, person=person, own=own))
        for folder, file_id in dict.fromkeys(_files(person)):
            stored = db.session.get(StoredFile, file_id)
            if stored is None:
                continue
            name = re.sub(r"[^\w. ()-]+", "-", stored.name)
            pack.writestr(f"{_('ficheiros')}/{_(folder)}/{stored.id}-{name}", stored.data)
            db.session.expunge(stored)  # One file in memory at a time.
    out.seek(0)
    return out


# ── After someone leaves ──

def kept_until(person):
    """The last day on which this person's data is still kept, or None while they work here or nobody wrote when they left."""
    if person.active or person.left_on is None:
        return None
    years = settings.get(settings.RETENTION_YEARS)
    if person.left_on.year + years > date.max.year:
        return date.max
    return add_months(person.left_on, 12 * years, person.left_on.day)


def due(day):
    """People whose data no longer has to be kept."""
    return [person for person in User.query.filter(User.active.is_(False), User.left_on.is_not(None), User.anonymised_at.is_(None)).order_by(User.left_on, User.id) if kept_until(person) < day]


def _remove_files(ids):
    ids = [file_id for file_id in ids if file_id]
    if ids:
        db.session.flush()
        StoredFile.query.filter(StoredFile.id.in_(ids)).delete(synchronize_session=False)


def _rename_in_history(before, after):
    """The history copies the names of people into its values, and old notifications into theirs. Only whole names are
    replaced, never part of another text."""
    # Match the entire name between list separators. The name itself can include a comma.
    member = re.compile(r"(?:^|(?<=, ))" + re.escape(before) + r"(?=, |$)")
    title = re.compile(r"(?:^|(?<= · ))" + re.escape(before) + r"(?= · |$)")
    word = re.compile(r"(?<!\w)" + re.escape(before) + r"(?!\w)")

    def renamed(value):
        return member.sub(after, value) if isinstance(value, str) else value

    def mentions(column):  # The database may keep accents as they are or as codes.
        return [cast(column, Text).contains(name, autoescape=True) for name in {before, json.dumps(before)[1:-1]}]

    def identifies(key, value):
        # Names are complete fields. Other text, such as a task title, can contain a name.
        if key in ("name", "_about"):
            return value == before
        return isinstance(value, str) and word.search(value)

    for item in Notification.query.filter(db.or_(*mentions(Notification.values))):
        if any(identifies(key, value) for key, value in item.values.items()):
            db.session.delete(item)
    for entry in RecordChange.query.filter(db.or_(RecordChange.title.contains(before, autoescape=True), *mentions(RecordChange.changes))):
        entry.title = title.sub(after, entry.title)
        entry.changes = {name: [renamed(value) for value in values] if isinstance(values, list) else values for name, values in entry.changes.items()}


def _erase_record_history(record_id, document_ids, training_ids):
    """Scrub identifying values from the history of records that belonged only to an anonymised person."""
    if record_id is not None:
        for entry in RecordChange.query.filter_by(kind="staff_record", record_id=record_id):
            if "phone" in entry.changes and entry.changes["phone"] is not None:
                entry.changes = {**entry.changes, "phone": None}
    for kind, ids in (("document", document_ids), ("training", training_ids)):
        if ids:
            for entry in RecordChange.query.filter(RecordChange.kind == kind, RecordChange.record_id.in_(ids)):
                entry.title = ""
                entry.changes = dict.fromkeys(entry.changes)


def _erase_audits(person):
    """The two histories that never change let only their texts go, and only for someone anonymised."""
    def without(snapshot, *texts):
        return {**snapshot, **{name: "" for name in texts if snapshot.get(name)}} if isinstance(snapshot, dict) else snapshot

    for item in AttendanceAudit.query.join(WorkSession, WorkSession.id == AttendanceAudit.session_id).filter(WorkSession.user_id == person.id):
        item.reason, item.before, item.after = "", without(item.before, "note"), without(item.after, "note")
    for item in LeaveAudit.query.join(LeaveRequest, LeaveRequest.id == LeaveAudit.leave_id).filter(LeaveRequest.user_id == person.id):
        item.before, item.after = without(item.before, "reason", "review_note"), without(item.after, "reason", "review_note")


def _mention_pattern(phrase):
    base = "".join(c for c in unicodedata.normalize("NFD", phrase or "") if not unicodedata.combining(c))
    words = base.split()
    if not words:
        return None
    parts = ["".join(re.escape(ch) + r"[\u0300-\u036f]*" for ch in word) for word in words]
    return re.compile(r"(?<!\w)@" + r"\s+".join(parts) + r"(?![\w\u0300-\u036f])", re.IGNORECASE)


def anonymise(person):
    """Erase who this was. Hours, absences and expenses stay under a number, because totals and accounts depend on them."""
    lock_users(person.id)
    name = person.name
    authentication.allow_again(person)
    editions = DocumentEdition.query.join(DocumentEdition.document).filter(Document.user_id == person.id).all()
    trainings, papers = Training.query.filter_by(user_id=person.id).all(), LeaveDocument.query.join(LeaveDocument.leave).filter(LeaveRequest.user_id == person.id).all()
    files = [item.file_id for item in (*editions, *trainings, *papers)]
    documents = Document.query.filter_by(user_id=person.id).all()
    record_id = person.record.id if person.record else None
    doc_ids = [item.id for item in documents]
    training_ids = [item.id for item in trainings]
    DocumentReading.query.filter(db.or_(DocumentReading.user_id == person.id, DocumentReading.document_id.in_(doc_ids))).delete(synchronize_session=False)
    for items in ((*editions, *trainings, *papers), documents, StaffChecklist.query.filter_by(user_id=person.id).all(), [person.record] if person.record else []):
        for item in items:
            db.session.delete(item)
        db.session.flush()
    _remove_files(files)
    _erase_record_history(record_id, doc_ids, training_ids)
    for model in (AreaAccess, CalendarFeed, Notification, OfficeDay, Preference, RecoveryCode, SavedFilter, SignIn, Timer):
        model.query.filter_by(user_id=person.id).delete(synchronize_session=False)
    db.session.expire(person, ["areas", "record"])
    LeaveRequest.query.filter_by(user_id=person.id).update({"reason": "", "review_note": ""}, synchronize_session=False)
    WorkSession.query.filter_by(user_id=person.id).update({"note": ""}, synchronize_session=False)
    AttendanceRequest.query.filter_by(user_id=person.id).update({"note": "", "reason": "", "review_note": ""}, synchronize_session=False)
    EquipmentLoan.query.filter_by(user_id=person.id).update({"note": ""}, synchronize_session=False)
    Feedback.query.filter_by(user_id=person.id).update({"browser": ""}, synchronize_session=False)

    after = f"Pessoa {person.id}"
    person.name, person.email, person.color, person.password_hash = after, f"pessoa-{person.id}@anonimo.invalid", "#64748b", ""
    person.is_admin, person.office_weekdays = False, ""
    person.end_sessions()
    person.two_step_salt = person.two_step_since = person.two_step_last = None
    person.anonymised_at = utc_now()
    db.session.flush()
    _erase_audits(person)
    _rename_in_history(name, after)
    full_pattern = _mention_pattern(name)
    first_word = name.split()[0] if name.split() else ""
    first_pattern = _mention_pattern(first_word) if first_word and first_word != name else None
    mentioned_ids = set(db.session.scalars(db.select(TaskMention.comment_id).where(TaskMention.user_id == person.id)))
    for item in TaskComment.query.filter(TaskComment.body.contains("@", autoescape=True)):
        patterns = [pattern for pattern in (full_pattern, first_pattern if item.id in mentioned_ids else None) if pattern is not None]
        if not patterns:
            continue
        nfd = unicodedata.normalize("NFD", item.body)
        scrubbed = nfd
        for pattern in patterns:
            scrubbed = pattern.sub(f"@{after}", scrubbed)
        if scrubbed != nfd:
            item.body = unicodedata.normalize("NFC", scrubbed)
    notices.forget(f"retention:{person.id}")
    history.record("anonimizou", person)
