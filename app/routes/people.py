"""The team: directory, staff records, training, joining and leaving, and announcements."""
from datetime import date, timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db, files, history
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import (Announcement, ChecklistTemplate, Document, LeaveDocument, LeaveRequest, RecordChange, StaffChecklist, StaffRecord, StaffStep, Training, User)
from ..services import hours, notices, people
from ..services.attendance import lock_users
from ..utils import MONTHS, area_required, today
from .customers import submitted
from .subscriptions import same_version

bp = Blueprint("people", __name__, url_prefix="/equipa")

OWN = ("phone", "emergency_name", "emergency_relation", "emergency_phone", "shares_anniversary")
WORK = ("job_title", "department", "phone", "manager_id", "starts_on", "contract", "contract_ends_on", "probation_ends_on", "emergency_name", "emergency_relation", "emergency_phone")
STEPS = 100


def can_edit():
    return current_user.can("pessoas", edit=True)


def person_or_404(user_id):
    """Someone in the team. People also open the records of those who left."""
    person = db.get_or_404(User, user_id)
    if not person.active and not current_user.can("pessoas") and person.id != current_user.id:
        abort(404)
    return person


def record_of(person):
    """The record as it is now. While a request changes it, nobody else can."""
    if request.method == "POST":
        lock_users(person.id)
    return StaffRecord.query.filter_by(user_id=person.id).populate_existing().first()


def form_page(form, part, heading, back, **values):
    return render_template("form.html", form=form, part=f"people/{part}.html", heading=heading, back=local_target(request.values.get("next"), back), **values), form.status


def done(message, person, anchor=None):
    db.session.commit()
    flash(message, "success")
    return redirect(local_target(request.form.get("next"), url_for("people.show", user_id=person.id, _anchor=anchor)))


# ── Directory and records ──

@bp.route("/")
@login_required
def index():
    text, department = request.args.get("q", "").strip()[:200], request.args.get("departamento", "")
    return render_template("people/index.html", people=people.directory(text, department), text=text, department=department, departments=people.departments(), sees_records=current_user.can("pessoas"))


@bp.route("/<int:user_id>")
@login_required
def show(user_id):
    person = person_or_404(user_id)
    private = people.sees_private(current_user, person)
    values = {}
    if private:
        changes = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter_by(kind="staff_record", record_id=person.record.id).order_by(RecordChange.id.desc()) if person.record else []
        # Someone sees their own list for joining, but not that a list for leaving was started.
        lists = StaffChecklist.query.filter_by(user_id=person.id).order_by(StaffChecklist.id.desc())
        lists = lists if current_user.can("pessoas") else lists.filter_by(kind=StaffChecklist.JOINING)
        values = {"loans": people.holding(person), "training": Training.query.options(db.joinedload(Training.file)).filter_by(user_id=person.id).order_by(Training.done_on.desc(), Training.id.desc()).all(),
                  "documents": Document.query.filter(Document.user_id == person.id, Document.archived_at.is_(None)).order_by(Document.title).all(),
                  "lists": lists.options(db.selectinload(StaffChecklist.steps).joinedload(StaffStep.done_by)).all(), "history": [history.describe(item) for item in changes],
                  "medical": LeaveRequest.query.options(db.selectinload(LeaveRequest.documents).joinedload(LeaveDocument.file)).filter(LeaveRequest.user_id == person.id, LeaveRequest.kind == LeaveRequest.MEDICAL, LeaveRequest.documents.any()).order_by(LeaveRequest.start_date.desc()).all()}
    return render_template("people/show.html", person=person, record=person.record, private=private, own=person.id == current_user.id, can_edit=can_edit() and not person.anonymised_at, team=people.team(person),
                           leads=current_user.leads(person), day=today(), soon=today() + timedelta(people.TRAINING_DAYS), contracts=StaffRecord.CONTRACTS, list_kinds=StaffChecklist.KINDS, **values)


def _emergency(form):
    values = {"emergency_name": form.text("emergency_name", 120), "emergency_relation": form.text("emergency_relation", 60), "emergency_phone": form.text("emergency_phone", 40)}
    if (values["emergency_name"] or values["emergency_relation"]) and not values["emergency_phone"]:
        form.fail("emergency_phone", "Indique o telefone deste contacto.")
    return values


@bp.route("/<int:user_id>/ficha", methods=["GET", "POST"])
@login_required
@area_required("pessoas", edit=True)
def edit(user_id):
    person = db.get_or_404(User, user_id)
    if person.anonymised_at:
        abort(404)
    if request.method == "POST":
        people.lock_team()
    record = record_of(person)
    managers = User.query.filter(db.or_(User.active, User.id == (record.manager_id if record else None)), User.id != person.id).order_by(User.name).all()
    form = Form({name: getattr(record, name) for name in WORK} if record else {}, submitted(), record and record.version)
    if form.submitted is not None:
        manager = form.record("manager_id", managers)
        values = {"job_title": form.text("job_title", 120), "department": form.text("department", 120), "phone": form.text("phone", 40), "manager": manager,
                  "starts_on": form.date("starts_on"), "contract": form.choice("contract", StaffRecord.CONTRACTS, required=False),
                  "contract_ends_on": form.date("contract_ends_on"), "probation_ends_on": form.date("probation_ends_on"), **_emergency(form)}
        if people.answers_to(manager, person.id):
            form.fail("manager_id", "{manager} já responde a {name}, diretamente ou não.", manager=manager.name, name=person.name)
        for name in ("contract_ends_on", "probation_ends_on"):
            if values[name] and values["starts_on"] and values[name] < values["starts_on"]:
                form.fail(name, "O fim não pode ser anterior ao início.")
        if values["contract"] == "semtermo" and values["contract_ends_on"]:
            form.fail("contract_ends_on", "Um contrato sem termo não tem data de fim.")
        if form.accepted(record and record.version):
            previous = record.manager_id if record else None
            previous_start = record.starts_on if record else None
            previous_contract = record.contract_ends_on if record else None
            previous_probation = record.probation_ends_on if record else None
            history.save(record or StaffRecord(user_id=person.id), **values)
            if person.active and previous != (manager.id if manager else None):
                db.session.flush()
                db.session.expire(person, ["record"])
                notices.reassign_reviews(person)
            day = today()
            settled = []
            if manager is None or manager.active:
                settled.append(f"lead:{person.id}")
            if values["contract_ends_on"] is None or values["contract_ends_on"] > day + timedelta(people.CONTRACT_DAYS):
                settled.append(f"contract:{person.id}")
            elif previous_contract and previous_contract != values["contract_ends_on"]:
                settled.append(f"contract:{person.id}:{previous_contract}")
            if values["probation_ends_on"] is None or not day <= values["probation_ends_on"] <= day + timedelta(people.PROBATION_DAYS):
                settled.append(f"probation:{person.id}")
            elif previous_probation and previous_probation != values["probation_ends_on"]:
                settled.append(f"probation:{person.id}:{previous_probation}")
            notices.settle(*settled)
            if previous_start != values["starts_on"]:
                db.session.flush()
                hours.recheck_confirmed(person)
            return done("Ficha guardada.", person)
    return form_page(form, "_record", _("Ficha de {name}", name=person.name), url_for("people.show", user_id=person.id), managers=managers, contracts=StaffRecord.CONTRACTS,
                     departments=people.departments())


@bp.route("/os-meus-dados", methods=["GET", "POST"])
@login_required
def edit_own():
    """What each person writes about themselves. The rest of the record belongs to People."""
    person = current_user._get_current_object()
    record = record_of(person)
    birthday = record.birthday if record else None
    months = {str(number): name for number, name in enumerate(MONTHS, 1)}
    initial = {name: getattr(record, name) for name in OWN} if record else {}
    form = Form(initial | ({"birth_day": birthday.day, "birth_month": birthday.month} if birthday else {}), submitted(), record and record.version)
    if form.submitted is not None:
        values = {"phone": form.text("phone", 40), **_emergency(form), "shares_anniversary": form.checked("shares_anniversary"), "birthday": None}
        month = form.choice("birth_month", months, required=False)
        if form.raw("birth_day") or month:
            day_text = form.raw("birth_day")
            try:
                if not (day_text.isascii() and day_text.isdigit() and len(day_text) <= 2):
                    raise ValueError
                values["birthday"] = date(2000, int(month or 0), int(day_text))
            except ValueError:
                form.fail("birth_day", "Indique o dia e o mês, ou deixe os dois vazios.")
        if form.accepted(record and record.version):
            history.save(record or StaffRecord(user_id=person.id), **values)
            return done("Os seus dados foram guardados.", person)
    return form_page(form, "_own", _("Os meus dados"), url_for("people.show", user_id=person.id), months=months)


@bp.route("/prazos")
@login_required
@area_required("pessoas")
def overview():
    """What People has to deal with, and what is still missing in each record."""
    lists = StaffChecklist.query.filter(StaffChecklist.steps.any(StaffStep.done_at.is_(None))).options(db.joinedload(StaffChecklist.user), db.selectinload(StaffChecklist.steps)) \
        .order_by(StaffChecklist.due_on, StaffChecklist.id).all()
    active = User.query.filter(User.active).options(db.joinedload(User.record)).order_by(User.name).all()
    return render_template("people/overview.html", alerts=people.alerts(today()), lists=lists, list_kinds=StaffChecklist.KINDS, day=today(), contracts=StaffRecord.CONTRACTS,
                           rows=[(person, person.record, people.missing(person)) for person in active], left=User.query.filter(~User.active).order_by(User.name).all(), can_edit=can_edit())


# ── Training ──

def _may_write(person):
    """Each person keeps their own certificates, and People can do it for them."""
    if person.id != current_user.id and not can_edit():
        abort(403)
    return person


def _training(training_id):
    item = db.session.get(Training, training_id, with_for_update=True if request.method == "POST" else None, populate_existing=True) or abort(404)
    _may_write(item.user)
    return item


@bp.route("/<int:user_id>/formacao/nova", methods=["GET", "POST"])
@bp.route("/formacao/<int:training_id>/editar", methods=["GET", "POST"])
@login_required
@files.accepts_upload()
def edit_training(user_id=None, training_id=None):
    item = _training(training_id) if training_id else None
    person = item.user if item else _may_write(db.get_or_404(User, user_id))
    if person.anonymised_at:
        abort(404)
    form = Form({name: getattr(item, name) for name in ("title", "provider", "done_on", "expires_on")} if item else {"done_on": today()}, submitted(), item and item.version)
    if form.submitted is not None:
        values = {"title": form.text("title", 200, required=True), "provider": form.text("provider", 120), "done_on": form.day("done_on", date(1950, 1, 1), today()), "expires_on": form.date("expires_on")}
        if values["expires_on"] and values["done_on"] and values["expires_on"] < values["done_on"]:
            form.fail("expires_on", "O fim não pode ser anterior ao início.")
        stored = files.read_upload(form, "file", required=False)
        if form.accepted(item and item.version):
            replaced = item.file if item and stored else None
            previous_expires = item.expires_on if item else None
            saved = item or Training(user_id=person.id)
            history.save(saved, **values, **({"file": stored} if stored else {}))
            db.session.flush()
            if replaced:
                db.session.delete(replaced)
            expiring = {row.id for row in people.expiring_training(today(), person)}
            settled = [key for row in Training.query.filter_by(user_id=person.id) if row.id not in expiring for key in (f"training:{row.id}", f"certificate:{row.id}")]
            if previous_expires and previous_expires != saved.expires_on:
                settled.extend((f"training:{saved.id}:{previous_expires}", f"certificate:{saved.id}:{previous_expires}"))
            notices.settle(*settled)
            return done("Formação guardada.", person, "formacao")
    return form_page(form, "_training", _("Editar formação") if item else _("Nova formação"), url_for("people.show", user_id=person.id, _anchor="formacao"), item=item, subtitle=person.name, upload=True)


@bp.route("/formacao/<int:training_id>/ficheiro")
@login_required
def training_file(training_id):
    item = db.get_or_404(Training, training_id)
    if not people.sees_private(current_user, item.user):
        abort(403)
    return files.send(item.file or abort(404))


@bp.route("/formacao/<int:training_id>/apagar", methods=["POST"])
@login_required
def delete_training(training_id):
    item = _training(training_id)
    same_version(item)
    person, stored = item.user, item.file
    history.record("apagou", item)
    notices.forget(f"training:{item.id}", f"certificate:{item.id}")
    db.session.delete(item)
    db.session.flush()
    if stored:
        db.session.delete(stored)
    return done("Formação apagada.", person, "formacao")


# ── Joining and leaving ──

def _steps(form):
    """The steps written one per line."""
    steps = [line.strip(" -*•\t") for line in form.raw("steps").splitlines()]
    steps = [step for step in steps if step]
    if not steps or len(steps) > STEPS or any(len(step) > 200 for step in steps):
        form.fail("steps", "Escreva um passo por linha, até 200 caracteres cada e 100 passos no total.")
    return steps


@bp.route("/<int:user_id>/listas/<any(entrada, saida):kind>", methods=["GET", "POST"])
@login_required
@area_required("pessoas", edit=True)
def new_checklist(user_id, kind):
    person = db.get_or_404(User, user_id)
    if person.anonymised_at:
        abort(404)
    if request.method == "POST":
        lock_users(person.id)
    unfinished = StaffChecklist.query.filter(StaffChecklist.user_id == person.id, StaffChecklist.kind == kind, StaffChecklist.steps.any(StaffStep.done_at.is_(None))).first()
    if unfinished:
        flash("Já existe uma lista destas por terminar.", "info")
        return redirect(url_for("people.show", user_id=person.id, _anchor="listas"))
    starts_on = person.record.starts_on if person.record and kind == StaffChecklist.JOINING else None
    form = Form({"due_on": starts_on or today(), "steps": "\n".join(people.starting_steps(kind, person))}, submitted())
    if form.submitted is not None:
        due_on, steps = form.date("due_on", required=True), _steps(form)
        if form.accepted():
            # What this person returns belongs to this list only.
            kept = [step for step in steps if step not in people.returns(kind, person)]
            if form.checked("keep") and kept:
                db.session.merge(ChecklistTemplate(kind=kind, steps="\n".join(kept)))
            db.session.add(StaffChecklist(user_id=person.id, kind=kind, due_on=due_on, created_by_id=current_user.id, steps=[StaffStep(title=step) for step in steps]))
            return done("Lista criada.", person, "listas")
    joining = kind == StaffChecklist.JOINING
    return form_page(form, "_checklist", _("Preparar a entrada de {name}", name=person.name) if joining else _("Preparar a saída de {name}", name=person.name),
                     url_for("people.show", user_id=person.id, _anchor="listas"), joining=joining, button=_("Criar lista"))


@bp.route("/passos/<int:step_id>", methods=["POST"])
@login_required
@area_required("pessoas", edit=True)
def tick(step_id):
    step = db.get_or_404(StaffStep, step_id)
    lock_users(step.checklist.user_id)
    step = db.session.get(StaffStep, step_id, populate_existing=True) or abort(404)
    # The page says which state it wants, so two people ticking the same step agree.
    people.set_step(step, request.form.get("done") == "1", current_user)
    if all(item.done_at is not None for item in step.checklist.steps):
        notices.settle(f"checklist:{step.checklist_id}")
    return done("Lista atualizada.", step.checklist.user, "listas")


@bp.route("/listas/<int:checklist_id>/apagar", methods=["POST"])
@login_required
@area_required("pessoas", edit=True)
def delete_checklist(checklist_id):
    item = db.get_or_404(StaffChecklist, checklist_id)
    lock_users(item.user_id)
    item = db.session.get(StaffChecklist, checklist_id, populate_existing=True) or abort(404)
    person = item.user
    notices.forget(f"checklist:{item.id}")
    db.session.delete(item)
    return done("Lista apagada.", person, "listas")


# ── Announcements ──

@bp.route("/avisos")
@login_required
def announcements():
    day = today()
    # Those that did not start yet are only for whoever writes them.
    shown = Announcement.query if current_user.can("pessoas") else Announcement.query.filter(Announcement.starts_on <= day)
    page = shown.options(db.joinedload(Announcement.created_by)).order_by(Announcement.starts_on.desc(), Announcement.id.desc()).paginate(per_page=20, error_out=False)
    return render_template("people/announcements.html", page=page, day=day, can_edit=can_edit())


def _announcement(item_id):
    return db.session.get(Announcement, item_id, with_for_update=True if request.method == "POST" else None, populate_existing=True) or abort(404)


@bp.route("/avisos/novo", methods=["GET", "POST"])
@bp.route("/avisos/<int:item_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("pessoas", edit=True)
def edit_announcement(item_id=None):
    item = _announcement(item_id) if item_id else None
    names = ("title", "body", "starts_on", "ends_on")
    form = Form({name: getattr(item, name) for name in names} if item else {"starts_on": today(), "ends_on": today() + timedelta(14)}, submitted(), item and item.version)
    if form.submitted is not None:
        values = {"title": form.text("title", 200, required=True), "body": form.text("body", 2000), "starts_on": form.date("starts_on", required=True), "ends_on": form.date("ends_on", required=True)}
        if values["starts_on"] and values["ends_on"] and values["ends_on"] < values["starts_on"]:
            form.fail("ends_on", "O fim não pode ser anterior ao início.")
        if form.accepted(item and item.version):
            history.save(item or Announcement(created_by_id=current_user.id), **values)
            db.session.commit()
            flash("Aviso guardado.", "success")
            return redirect(url_for("people.announcements"))
    return form_page(form, "_announcement", _("Editar aviso") if item else _("Novo aviso"), url_for("people.announcements"))


@bp.route("/avisos/<int:item_id>/apagar", methods=["POST"])
@login_required
@area_required("pessoas", edit=True)
def delete_announcement(item_id):
    item = _announcement(item_id)
    same_version(item)
    history.record("apagou", item)
    db.session.delete(item)
    db.session.commit()
    flash("Aviso apagado.", "success")
    return redirect(url_for("people.announcements"))
