from datetime import timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db, files, history
from ..attendance_time import to_local, utc_now
from ..countries import COUNTRIES, clean_tax_number, valid_portuguese_tax_number
from ..csv_files import ImportFileError, csv, csv_response, decode, read_rows
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import (Activity, Contact, Event, FollowUp, Notification, Organisation, OrganisationFile, Pilot, Project, RecordChange, Subscription, SubscriptionChange, User)
from ..services import customers, events as team_events, notices, projects, subscriptions
from ..utils import area_required, now, today

bp = Blueprint("customers", __name__, url_prefix="/organizacoes")

PAGE = 50
IMPORT_BYTES = 1024 * 1024


def can_edit():
    return current_user.can("comercial", edit=True)


def people(*current):
    """Who can be responsible, keeping whoever already is."""
    offered = User.with_area("comercial")
    return offered + [user for user in current if user is not None and user not in offered]


def active(organisation_id):
    """An organisation that can still change, locked while this request changes it."""
    lock = {"key_share": True} if request.method == "POST" else None
    organisation = db.session.get(Organisation, organisation_id, with_for_update=lock, populate_existing=True)
    if organisation is None:
        abort(404)
    if organisation.archived_at:
        abort(409)
    return organisation


def child(model, item_id):
    """A record of an active organisation, read again after the organisation is locked."""
    active(db.get_or_404(model, item_id).organisation_id)
    item = db.session.get(model, item_id, populate_existing=True)
    return item or abort(404)


def submitted():
    return request.form if request.method == "POST" else None


def form_page(part, heading, form, organisation=None, **values):
    back = url_for("customers.show", organisation_id=organisation.id) if organisation else url_for("customers.index")
    return render_template("customers/form.html", part=part, heading=heading, form=form, organisation=organisation,
                           back=local_target(request.values.get("next"), back), **values), form.status


def done(message, organisation_id, anchor=None):
    db.session.commit()
    flash(message, "success")
    return redirect(local_target(request.form.get("next"),
                                 url_for("customers.show", organisation_id=organisation_id, _anchor=anchor)))


# ── Organisations ──

def _filters():
    return {"text": request.args.get("q", "").strip()[:200], "kind": request.args.get("tipo", ""),
            "tag": request.args.get("etiqueta", ""), "owner_id": request.args.get("responsavel", type=int),
            "state": request.args.get("estado", "")}


@bp.route("/")
@login_required
@area_required("comercial")
def index():
    filters = _filters()
    page = customers.search(**filters).options(db.selectinload(Organisation.tag_rows), db.joinedload(Organisation.owner)) \
        .paginate(per_page=PAGE, error_out=False)
    return render_template("customers/index.html", page=page, filters=filters, kinds=Organisation.KINDS,
                           tags=customers.all_tags(), owners=people(), quiet_days=customers.QUIET_DAYS,
                           last_contacts=customers.last_contacts([item.id for item in page.items]),
                           any_items=page.total or Organisation.query.first() is not None, can_edit=can_edit())


@bp.route("/exportar")
@login_required
@area_required("comercial")
def export():
    chosen = customers.search(**_filters()).options(db.selectinload(Organisation.tag_rows), db.selectinload(Organisation.contacts))
    return csv_response(f"organizacoes-{today()}", [_(name) for name in customers.COLUMNS], customers.export_rows(chosen))


@bp.route("/nova", methods=["GET", "POST"])
@bp.route("/<int:organisation_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def edit(organisation_id=None):
    organisation = active(organisation_id) if organisation_id else None
    initial = {"kind": Organisation.LEAD, "country": "PT", "owner_id": current_user.id}
    if organisation:
        initial = {name: getattr(organisation, name) for name in ("name", "kind", "tax_number", "country", "address", "owner_id")}
        initial["tags"] = ", ".join(organisation.tags)
    owners = people(organisation and organisation.owner)
    form = Form(initial, submitted(), organisation and organisation.version)
    found = []
    if form.submitted is not None:
        country = form.choice("country", COUNTRIES)
        values = {"name": form.text("name", 200, required=True), "kind": form.choice("kind", Organisation.KINDS),
                  "country": country, "address": form.text("address", 500), "owner": form.record("owner_id", owners),
                  "tax_number": clean_tax_number(form.text("tax_number", 20), country)}
        if country == "PT" and values["tax_number"] and not valid_portuguese_tax_number(values["tax_number"]):
            form.fail("tax_number", "Este NIF não é válido. Confirme os nove algarismos.")
        tags = customers.parse_tags(form.text("tags", 400))
        if any(len(tag) > 40 for tag in tags):
            form.fail("tags", "Cada etiqueta pode ter até 40 caracteres.")
        if form.accepted(organisation and organisation.version):
            unchanged = organisation and (organisation.name, organisation.tax_number) == (values["name"], values["tax_number"])
            if not unchanged and not form.checked("confirmed"):
                found = customers.duplicates(values["name"], values["tax_number"], ignore=organisation_id)
            if not found:
                previous_owner = organisation.owner_id if organisation else None
                organisation = organisation or Organisation()
                history.save(organisation, customers.set_tags(organisation, tags), **values)
                if organisation_id:
                    new_owner = organisation.owner.id if organisation.owner else organisation.owner_id
                    customers.settle_owner_notices(organisation.files, organisation.subscriptions, previous_owner, new_owner)
                return done("Organização guardada.", organisation.id)
    return form_page("organisation", _("Editar organização") if organisation else _("Nova organização"), form, organisation,
                     kinds=Organisation.KINDS, countries=COUNTRIES, owners=owners, duplicates=found, all_tags=customers.all_tags())


@bp.route("/<int:organisation_id>")
@login_required
@area_required("comercial")
def show(organisation_id):
    organisation = Organisation.query.options(
        db.joinedload(Organisation.owner),
        db.selectinload(Organisation.tag_rows),
        db.selectinload(Organisation.contacts),
        db.selectinload(Organisation.follow_ups).joinedload(FollowUp.assignee),
        db.selectinload(Organisation.files).joinedload(OrganisationFile.file),
        db.selectinload(Organisation.opportunities),
        db.selectinload(Organisation.pilots),
        db.selectinload(Organisation.subscriptions).selectinload(Subscription.changes).joinedload(SubscriptionChange.plan),
    ).filter_by(id=organisation_id).first() or abort(404)
    if organisation.merged_into_id:
        return redirect(url_for("customers.show", organisation_id=organisation.merged_into_id))
    everything = "tudo" in request.args
    limit = None if everything else 20
    activities = Activity.query.options(db.joinedload(Activity.author)).filter_by(organisation_id=organisation.id).order_by(Activity.happened_at.desc(), Activity.id.desc()).limit(limit).all()
    events = Event.query.options(db.joinedload(Event.created_by)).filter_by(organisation_id=organisation.id)
    met = [item for item in reversed(team_events.since_the_start(events, today())) if item.start <= now()][:limit]
    timeline = [{"at": to_local(item.happened_at), "kind": Activity.KINDS[item.kind], "body": item.body, "person": item.author, "activity": item}
                for item in activities]
    timeline += [{"at": item.start, "kind": "Evento no calendário", "body": item.event.title, "person": item.event.created_by, "activity": None} for item in met]
    timeline.sort(key=lambda item: item["at"], reverse=True)
    related = [organisation.id, *db.session.scalars(db.select(Organisation.id).filter_by(merged_into_id=organisation.id))]
    # A project is described on its own page, for the people who work on it.
    changes = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter(RecordChange.organisation_id.in_(related), RecordChange.kind != "project").order_by(RecordChange.id.desc())
    sees_invoices = current_user.can("financas")
    if not sees_invoices:
        changes = changes.filter(RecordChange.kind != "invoice")
    return render_template(
        "customers/show.html", organisation=organisation, can_edit=can_edit() and not organisation.archived_at,
        may_restore=can_edit(), timeline=timeline[:limit], more=not everything and (len(timeline) > 20 or len(activities) == 20 or len(met) == 20),
        upcoming=team_events.next_of_each(events, now()),
        history=[history.describe(item) for item in changes.limit(limit)],
        last_contact=customers.last_contacts([organisation.id]).get(organisation.id),
        subscriptions=[(item, subscriptions.state_on(item, today()), subscriptions.terms_on(item, today()) or item.changes[0]) for item in organisation.subscriptions],
        invoices=organisation.invoices if sees_invoices else [], can_invoice=current_user.can("financas", edit=True) and not organisation.archived_at,
        projects=projects.visible(current_user).options(db.joinedload(Project.lead)).filter(Project.organisation_id == organisation.id, Project.status != Project.TEMPLATE).order_by(Project.id.desc()).all(),
        kinds=Organisation.KINDS, countries=COUNTRIES, activity_kinds=Activity.KINDS, activity_form=Form(_activity_defaults()))


@bp.route("/<int:organisation_id>/arquivar", methods=["POST"])
@login_required
@area_required("comercial", edit=True)
def archive(organisation_id):
    organisation = db.session.get(Organisation, organisation_id, with_for_update={"key_share": True}, populate_existing=True) or abort(404)
    if request.form.get("version", type=int) != organisation.version or organisation.merged_into_id:
        abort(409)
    restore = organisation.archived_at is not None
    if not restore and any(subscriptions.state_on(item, today()) != "cancelada" for item in organisation.subscriptions):
        flash("Esta organização tem subscrições em vigor. Cancele-as antes de a arquivar.", "error")
        return redirect(url_for("customers.show", organisation_id=organisation.id, _anchor="subscricoes"))
    organisation.archived_at = None if restore else utc_now()
    history.record("reativou" if restore else "arquivou", organisation)
    if not restore:
        notices.settle(*(key for step in organisation.follow_ups for key in (f"step:{step.id}", f"step-given:{step.id}")),
                       *(f"file:{item.id}" for item in organisation.files))
    return done("Organização reativada." if restore else "Organização arquivada. Continua disponível no filtro Arquivadas.", organisation.id)


@bp.route("/<int:organisation_id>/juntar", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def merge(organisation_id):
    if request.method == "POST":
        # Both rows are locked in the same order without blocking foreign-key checks from child edits.
        ids = [organisation_id, request.form.get("other_id", type=int)]
        rows = {item.id: item for item in Organisation.query.filter(Organisation.id.in_(ids)).order_by(Organisation.id).with_for_update(key_share=True).populate_existing()}
        if len(rows) != 2 or any(rows[key].archived_at for key in ids) or \
                [request.form.get("version", type=int), request.form.get("other_version", type=int)] != [rows[key].version for key in ids]:
            abort(409)
        customers.merge(*(rows[key] for key in ids))
        return done("Organizações juntas. Os contactos, oportunidades, ficheiros e registos estão aqui.", organisation_id)
    organisation = active(organisation_id)
    other = db.session.get(Organisation, request.args.get("outra", 0, type=int))
    if other is not None and (other.archived_at or other.id == organisation.id):
        other = None
    choices = customers.search().with_entities(Organisation.id, Organisation.name).filter(Organisation.id != organisation.id).all()
    return render_template("customers/merge.html", organisation=organisation, other=other, choices=choices,
                           kinds=Organisation.KINDS, countries=COUNTRIES)


# ── People at the organisation ──

@bp.route("/<int:organisation_id>/contactos/novo", methods=["GET", "POST"])
@bp.route("/contactos/<int:contact_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def edit_contact(organisation_id=None, contact_id=None):
    contact = child(Contact, contact_id) if contact_id else None
    organisation = contact.organisation if contact else active(organisation_id)
    fields = ("name", "role", "email", "phone", "do_not_contact")
    form = Form({name: getattr(contact, name) for name in fields} if contact else {}, submitted(), contact and contact.version)
    found = []
    if form.submitted is not None:
        values = {"name": form.text("name", 120, required=True), "role": form.text("role", 120), "email": form.email("email"),
                  "phone": form.text("phone", 40), "do_not_contact": form.checked("do_not_contact")}
        if form.accepted(contact and contact.version):
            if values["email"] and not form.checked("confirmed") and values["email"] != getattr(contact, "email", ""):
                found = Contact.query.join(Organisation).filter(
                    Contact.email == values["email"], Contact.id != (contact_id or 0), Organisation.archived_at.is_(None)).limit(5).all()
            if not found:
                history.save(contact or Contact(organisation_id=organisation.id), **values)
                return done("Contacto guardado.", organisation.id, "contactos")
    return form_page("contact", _("Editar contacto") if contact else _("Novo contacto"), form, organisation,
                     duplicates=list({item.organisation for item in found}))


@bp.route("/contactos/<int:contact_id>/apagar", methods=["POST"])
@login_required
@area_required("comercial", edit=True)
def delete_contact(contact_id):
    contact = child(Contact, contact_id)
    history.record("apagou", contact)
    db.session.delete(contact)
    return done("Contacto apagado.", contact.organisation_id, "contactos")


# ── What was said, and what comes next ──

def _activity_defaults():
    return {"kind": "chamada", "happened_at": now().strftime("%Y-%m-%dT%H:%M")}


@bp.route("/<int:organisation_id>/registos", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def add_activity(organisation_id):
    organisation = active(organisation_id)
    form = Form(_activity_defaults(), submitted())
    if form.submitted is not None:
        kind, moment = form.choice("kind", Activity.KINDS), form.moment("happened_at")
        body = form.text("body", 4000, required=True)
        step, due = form.text("next_title", 200), form.date("next_due")
        if step and not due:
            form.fail("next_due", "Indique a data do próximo passo.")
        if due and not step:
            form.fail("next_title", "Indique o próximo passo.")
        if form.accepted():
            db.session.add(Activity(organisation_id=organisation.id, kind=kind, happened_at=moment, body=body, author_id=current_user.id))
            if step:
                history.save(FollowUp(organisation_id=organisation.id, assignee_id=current_user.id), title=step, due_on=due)
            return done("Contacto registado e próximo passo marcado." if step else "Contacto registado.", organisation.id, "registos")
    return form_page("activity", _("Registar contacto"), form, organisation, kinds=Activity.KINDS)


@bp.route("/registos/<int:activity_id>/apagar", methods=["POST"])
@login_required
@area_required("comercial", edit=True)
def delete_activity(activity_id):
    activity = child(Activity, activity_id)
    if activity.author_id != current_user.id and not current_user.is_admin:
        abort(403)
    history.record("apagou", activity)
    db.session.delete(activity)
    return done("Registo apagado.", activity.organisation_id, "registos")


@bp.route("/<int:organisation_id>/passos/novo", methods=["GET", "POST"])
@bp.route("/passos/<int:step_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def edit_step(organisation_id=None, step_id=None):
    step = child(FollowUp, step_id) if step_id else None
    organisation = step.organisation if step else active(organisation_id)
    initial = {"title": step.title, "due_on": step.due_on, "assignee_id": step.assignee_id} if step else \
        {"assignee_id": current_user.id, "due_on": today() + timedelta(days=7)}
    assignees = people(step and step.assignee)
    form = Form(initial, submitted(), step and step.version)
    if form.submitted is not None:
        values = {"title": form.text("title", 200, required=True), "due_on": form.date("due_on", required=True),
                  "assignee": form.record("assignee_id", assignees, required=True)}
        if form.accepted(step and step.version):
            before = step and step.assignee_id
            previous_due = step.due_on if step else None
            step = step or FollowUp(organisation_id=organisation.id)
            history.save(step, **values)
            db.session.flush()
            if step.assignee_id != before:
                notices.settle(f"step-given:{step.id}", f"step:{step.id}")
            elif step.due_on > today():
                notices.settle(f"step:{step.id}")
            elif previous_due and previous_due != step.due_on:
                notices.settle(f"step:{step.id}:{previous_due}")
            if step.done_at is None and step.assignee_id not in (before, current_user.id):
                notices.tell([step.assignee], Notification.TASK, f"step-given:{step.id}", "{name} deu-lhe um próximo passo com {organisation}: {title}", "customers.show",
                             {"organisation_id": organisation.id, "_anchor": "passos"}, name=current_user.name, organisation=organisation.name, title=step.title)
            return done("Próximo passo guardado.", organisation.id, "passos")
    return form_page("step", _("Editar próximo passo") if step else _("Novo próximo passo"), form, organisation, assignees=assignees)


@bp.route("/passos/<int:step_id>/concluir", methods=["POST"])
@login_required
@area_required("comercial")
def finish_step(step_id):
    """Complete or reopen a step. Whoever it was given to may do so without edit access."""
    step = db.get_or_404(FollowUp, step_id)
    if step.assignee_id != current_user.id and not can_edit():
        abort(403)
    step = child(FollowUp, step_id)
    if request.form.get("version", type=int) != step.version:
        abort(409)
    reopening = step.done_at is not None
    changes = history.change(step, done_at=None if reopening else utc_now())
    step.done_by = None if reopening else current_user._get_current_object()
    if not reopening:
        notices.settle(f"step-given:{step.id}", f"step:{step.id}")
    history.record("alterou", step, changes)
    return done("Próximo passo reaberto." if reopening else "Próximo passo concluído.", step.organisation_id, "passos")


# ── Pilots ──

@bp.route("/<int:organisation_id>/pilotos/novo", methods=["GET", "POST"])
@bp.route("/pilotos/<int:pilot_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def edit_pilot(organisation_id=None, pilot_id=None):
    pilot = child(Pilot, pilot_id) if pilot_id else None
    organisation = pilot.organisation if pilot else active(organisation_id)
    fields = ("title", "sites", "starts_on", "ends_on", "criteria", "status", "outcome")
    form = Form({name: getattr(pilot, name) for name in fields} if pilot else {"status": Pilot.PLANNED}, submitted(), pilot and pilot.version)
    if form.submitted is not None:
        values = {"title": form.text("title", 200, required=True), "sites": form.text("sites", 1000),
                  "starts_on": form.date("starts_on", required=True), "ends_on": form.date("ends_on"),
                  "criteria": form.text("criteria", 2000), "status": form.choice("status", Pilot.STATUSES), "outcome": form.text("outcome", 2000)}
        if values["starts_on"] and values["ends_on"] and values["ends_on"] < values["starts_on"]:
            form.fail("ends_on", "O fim não pode ser anterior ao início.")
        if values["status"] in Pilot.FINISHED and not values["outcome"]:
            form.fail("outcome", "Resuma o resultado para concluir o piloto.")
        if form.accepted(pilot and pilot.version):
            history.save(pilot or Pilot(organisation_id=organisation.id), **values)
            return done("Piloto guardado.", organisation.id, "pilotos")
    return form_page("pilot", _("Editar piloto") if pilot else _("Novo piloto"), form, organisation, statuses=Pilot.STATUSES)


# ── Files ──

@bp.route("/<int:organisation_id>/ficheiros/novo", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
@files.accepts_upload()
def add_file(organisation_id):
    organisation = active(organisation_id)
    form = Form({"kind": "contrato"}, submitted())
    if form.submitted is not None:
        kind, expires_on = form.choice("kind", OrganisationFile.KINDS), form.date("expires_on")
        stored = files.read_upload(form, "file")
        if form.accepted():
            item = OrganisationFile(organisation_id=organisation.id, file=stored, kind=kind, expires_on=expires_on)
            db.session.add(item)
            db.session.flush()
            history.record("criou", item, {"kind": [None, kind]})
            return done("Ficheiro guardado.", organisation.id, "ficheiros")
    return form_page("file", _("Novo ficheiro"), form, organisation, kinds=OrganisationFile.KINDS)


@bp.route("/ficheiros/<int:item_id>")
@login_required
@area_required("comercial")
def download(item_id):
    return files.send(db.get_or_404(OrganisationFile, item_id).file)


@bp.route("/ficheiros/<int:item_id>/apagar", methods=["POST"])
@login_required
@area_required("comercial", edit=True)
def delete_file(item_id):
    item = child(OrganisationFile, item_id)
    stored = item.file
    history.record("apagou", item, {"kind": [item.kind, None]})
    notices.forget(f"file:{item.id}")
    db.session.delete(item)
    db.session.flush()
    db.session.delete(stored)
    return done("Ficheiro apagado.", item.organisation_id, "ficheiros")


# ── Import ──

def read_import(read, lock):
    """The form, what read found in the file, its text, and whether the person confirmed after seeing the preview."""
    form, items, text = Form({}, submitted()), None, ""
    if form.submitted is None:
        return form, items, text, False
    upload, confirmed = request.files.get("file"), form.checked("confirmed")
    data = b"" if confirmed or upload is None else upload.stream.read(IMPORT_BYTES + 1)
    text = request.form.get("text", "") if confirmed else decode(data)
    if not text.strip():
        form.fail("file", "Escolha um ficheiro CSV com dados.")
    elif len(data) > IMPORT_BYTES or len(text) > IMPORT_BYTES:
        form.fail("file", "O ficheiro tem mais de 1 MB. Divida-o em partes.")
    else:
        try:
            if confirmed:
                lock()
            items = read(read_rows(text))
        except ImportFileError as error:
            form.fail("file", str(error))
        except csv.Error:
            form.fail("file", "Não foi possível ler o ficheiro. Guarde-o como CSV e tente de novo.")
    return form, items, text, form.accepted() and confirmed


@bp.route("/importar", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
@files.accepts_upload(2 * IMPORT_BYTES)
def import_file():
    """First show what would happen, then do it with the same text, which the preview sends back."""
    form, items, text, confirmed = read_import(customers.read_import, customers.lock_import)
    if confirmed:
        created, contacts = customers.save_import(items, current_user._get_current_object())
        db.session.commit()
        flash(_("Importação concluída: {organisations} organizações e {contacts} contactos novos.", organisations=created, contacts=contacts), "success")
        return redirect(url_for("customers.index"))
    status = 200 if items is not None else form.status
    return render_template("customers/import.html", form=form, items=items, text=text, kinds=Organisation.KINDS), status


@bp.route("/importar/modelo")
@login_required
@area_required("comercial", edit=True)
def import_template():
    example = ["Hospital Exemplo", _("Potencial cliente"), "", "PT", "Rua Exemplo, 1, Coimbra", _("exemplo"), "Ana Exemplo",
               _("Direção clínica"), "ana@example.com", "", ""]
    return csv_response("modelo-organizacoes", [_(name) for name in customers.COLUMNS], [example])
