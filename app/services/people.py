"""Who works here, who answers to whom, what each person has to read and what People has to deal with."""
from datetime import date, timedelta
from types import SimpleNamespace

from flask import abort

from .. import db
from ..attendance_time import utc_now
from ..i18n import gettext as _
from ..models import (Announcement, ChecklistTemplate, Document, DocumentReading, Equipment, EquipmentLoan, StaffChecklist, StaffRecord, StaffStep, Training, User)
from ..models.customers import search_key
from .attendance import lock_users

# How long before the date something is shown to People.
CONTRACT_DAYS, PROBATION_DAYS, TRAINING_DAYS = 60, 30, 60
CELEBRATION_DAYS = 14
# What every record should say.
EXPECTED = {"starts_on": "Início", "contract": "Contrato", "manager_id": "Responde a", "emergency_phone": "Contacto de emergência"}
STEPS = {
    StaffChecklist.JOINING: ("Assinar o contrato", "Enviar os dados à contabilidade", "Criar a conta de email", "Criar a conta nesta aplicação", "Entregar o equipamento",
                             "Dar a ler os documentos da empresa", "Apresentar a equipa e os projetos", "Marcar uma conversa ao fim do primeiro mês"),
    StaffChecklist.LEAVING: ("Confirmar o último dia e as férias por gozar", "Passar os projetos e as tarefas a outra pessoa", "Fechar as contas de email e das outras ferramentas",
                             "Enviar a informação final à contabilidade", "Desativar a conta nesta aplicação"),
}


# ── Access ──

def sees_private(user, person):
    """The record itself: contract, emergency contact, equipment, training and personal documents."""
    return user.id == person.id or user.can("pessoas")


def team(user):
    """Active people who answer directly to this one."""
    return User.query.join(StaffRecord, StaffRecord.user_id == User.id).filter(User.active, StaffRecord.manager_id == user.id).order_by(User.name).all()


def reviewable(user):
    """Whose leave and attendance this person may choose to open. Empty for someone without a team."""
    if user.is_admin:
        return User.query.order_by(User.name).all()
    members = team(user)
    return [user, *members] if members else []


def viewed(user, user_id):
    """The person whose leave or attendance is shown. Whoever may not see them gets their own."""
    if not user_id or user_id == user.id:
        return user
    person = db.session.get(User, user_id)
    if user.is_admin:
        return person or abort(404)
    return person if person and user.leads(person) else user


# ── Records ──

def lock_team():
    """Changes to who leads whom wait for one another, so two people never end up answering to each other."""
    db.session.execute(db.select(User.id).order_by(User.id).with_for_update(key_share=True)).all()


def answers_to(manager, person_id):
    """Whether this manager answers, directly or not, to that person."""
    seen = set()
    while manager is not None and manager.id not in seen:
        if manager.id == person_id:
            return True
        seen.add(manager.id)
        manager = manager.record.manager if manager.record else None
    return False


def directory(text="", department=""):
    """Active people whose name, role, department or email has every word written."""
    people = User.query.filter(User.active).options(db.joinedload(User.record).joinedload(StaffRecord.manager)).order_by(User.name).all()
    words = search_key(text).split()

    def matches(person):
        record = person.record
        if department and (record is None or record.department != department):
            return False
        key = search_key(" ".join((person.name, person.email, *((record.job_title, record.department) if record else ()))))
        return all(word in key for word in words)

    return [person for person in people if matches(person)]


def departments():
    found = db.session.query(StaffRecord.department).join(User, User.id == StaffRecord.user_id).filter(StaffRecord.department != "", User.active).distinct()
    return sorted((name for name, in found), key=search_key)


def missing(person):
    """What People still has to write in a record."""
    return [label for name, label in EXPECTED.items() if person.record is None or not getattr(person.record, name)]


# ── What needs attention ──

def current_training(user=None):
    """The latest of each course per person, so a renewed certificate no longer asks for attention."""
    found = Training.query.join(Training.user).filter(User.active).options(db.contains_eager(Training.user)).order_by(Training.done_on, Training.id)
    latest = {}
    for item in found.filter(Training.user_id == user.id) if user else found:
        latest[item.user_id, search_key(item.title)] = item
    return list(latest.values())


def expiring_training(day, user=None):
    return [item for item in current_training(user) if item.expires_on and item.expires_on <= day + timedelta(TRAINING_DAYS)]


def alerts(day):
    """Dates and loose ends for People, the most urgent first."""
    found = []

    def add(text, key, person, on, equipment=None, **values):
        endpoint, place = ("equipment.show", {"equipment_id": equipment.id}) if equipment else ("people.show", {"user_id": person.id})
        found.append(SimpleNamespace(text=_(text, **values), template=text, values=values, key=f"{key}:{on}", person=person, on=on, late=on is None or on < day,
                                     endpoint=endpoint, place=place))

    for record in StaffRecord.query.join(User, User.id == StaffRecord.user_id).filter(User.active).options(db.contains_eager(StaffRecord.user), db.joinedload(StaffRecord.manager)):
        if record.contract_ends_on and record.contract_ends_on <= day + timedelta(CONTRACT_DAYS):
            add("Fim do contrato", f"contract:{record.user_id}", record.user, record.contract_ends_on)
        if record.probation_ends_on and day <= record.probation_ends_on <= day + timedelta(PROBATION_DAYS):
            add("Fim do período experimental", f"probation:{record.user_id}", record.user, record.probation_ends_on)
        if record.manager and not record.manager.active:
            add("Responde a {manager}, que já não tem conta ativa", f"lead:{record.user_id}", record.user, None, manager=record.manager.name)
    for item in expiring_training(day):
        add("Certificado: {title}", f"certificate:{item.id}", item.user, item.expires_on, title=item.title)
    for item in StaffChecklist.query.join(StaffChecklist.user).filter(StaffChecklist.due_on < day, StaffChecklist.steps.any(StaffStep.done_at.is_(None))).options(db.contains_eager(StaffChecklist.user)):
        add("Lista de entrada com passos por fazer" if item.kind == StaffChecklist.JOINING else "Lista de saída com passos por fazer", f"checklist:{item.id}", item.user, item.due_on)
    for loan in EquipmentLoan.query.join(EquipmentLoan.user).filter(EquipmentLoan.until_on.is_(None), ~User.active).options(db.contains_eager(EquipmentLoan.user), db.joinedload(EquipmentLoan.equipment)):
        add("Por devolver: {name}", f"loan:{loan.id}", loan.user, None, loan.equipment, name=loan.equipment.name)
    return sorted(found, key=lambda item: (item.on is not None, item.on or day, item.person.name))


def anniversary(original, year):
    """The same day in another year. 29 February becomes the 28th when there is none."""
    try:
        return original.replace(year=year)
    except ValueError:
        return date(year, 2, 28)


def celebrations(first, last):
    """Birthdays and years in the team, only of people who chose to share them, from one day to another."""
    found = []
    records = StaffRecord.query.join(User, User.id == StaffRecord.user_id).filter(User.active, db.or_(StaffRecord.birthday.is_not(None), StaffRecord.shares_anniversary)) \
        .options(db.contains_eager(StaffRecord.user))
    for record in records:
        for year in range(first.year, last.year + 1):
            if record.birthday and first <= (on := anniversary(record.birthday, year)) <= last:
                found.append(SimpleNamespace(person=record.user, on=on, years=None))
            if record.shares_anniversary and record.starts_on and year > record.starts_on.year and first <= (on := anniversary(record.starts_on, year)) <= last:
                found.append(SimpleNamespace(person=record.user, on=on, years=year - record.starts_on.year))
    return sorted(found, key=lambda item: (item.on, item.person.name))


# ── Documents ──

def documents_for(user):
    """Documents this person may read: those for everyone and their own."""
    return Document.query.filter(Document.archived_at.is_(None), db.or_(Document.user_id.is_(None), Document.user_id == user.id))


def unread(user):
    """Documents this person still has to confirm."""
    confirmed = Document.readings.any(db.and_(DocumentReading.user_id == user.id, DocumentReading.edition >= Document.read_from))
    return documents_for(user).filter(Document.needs_reading, ~confirmed).order_by(Document.title, Document.id).all()


def readers(document, active_people=None):
    """(person, their latest confirmation that still counts) for everyone the document is for."""
    people = [document.user] if document.user else (active_people if active_people is not None else User.query.filter(User.active).order_by(User.name).all())
    confirmed = {}
    for item in sorted(document.readings, key=lambda reading: reading.edition):
        if item.edition >= document.read_from:
            confirmed[item.user_id] = item
    return [(person, confirmed.get(person.id)) for person in people]


def confirm(document, user):
    """Record that this person read the current edition. Doing it twice changes nothing."""
    lock_users(user.id)
    key = (document.id, user.id, document.current.number)
    if db.session.get(DocumentReading, key, populate_existing=True) is None:
        db.session.add(DocumentReading(document_id=key[0], user_id=key[1], edition=key[2]))


# ── Joining and leaving ──

def starting_steps(kind, person):
    """The steps a new checklist is offered with. Someone leaving also returns what they have."""
    template = db.session.get(ChecklistTemplate, kind)
    return returns(kind, person) + (template.steps.splitlines() if template else [_(step) for step in STEPS[kind]])


def returns(kind, person):
    """What someone leaving has to give back, one step each."""
    return [_("Receber: {name}", name=loan.equipment.name) for loan in holding(person)] if kind == StaffChecklist.LEAVING else []


def set_step(step, done, user):
    if done != (step.done_at is not None):
        step.done_at, step.done_by_id = (utc_now(), user.id) if done else (None, None)


def holding(person):
    """What this person has now."""
    return EquipmentLoan.query.filter_by(user_id=person.id, until_on=None).join(EquipmentLoan.equipment).options(db.contains_eager(EquipmentLoan.equipment)) \
        .order_by(Equipment.name, EquipmentLoan.id).all()


def announcements(day):
    return Announcement.query.filter(Announcement.starts_on <= day, Announcement.ends_on >= day).options(db.joinedload(Announcement.created_by)) \
        .order_by(Announcement.starts_on.desc(), Announcement.id.desc()).all()
