"""Projects: people, dates, milestones, results and workload."""
from datetime import timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db, history
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import Milestone, Organisation, Project, RecordChange, Task, User
from ..money import edit_money
from ..services import expenses, notices, projects, todo
from ..utils import admin_required, area_required, today
from .customers import submitted
from .subscriptions import same_version

bp = Blueprint("projects", __name__, url_prefix="/projetos")

STATES = {"": "Em aberto", Project.CLOSED: "Concluídos", Project.TEMPLATE: "Modelos"}
# Finished tasks stay on the board this long. The others are in the list.
RECENT = 14


def project_or_404(project_id, manage=False):
    """A project this person may open, or change, locked while the request changes it."""
    project = db.session.get(Project, project_id, with_for_update={"key_share": True} if request.method == "POST" else None, populate_existing=True) or abort(404)
    if not (projects.may_manage if manage else projects.sees)(current_user, project):
        abort(403)
    return project


def form_page(form, part, heading, back, **values):
    return render_template("form.html", form=form, part=f"projects/{part}.html", heading=heading, back=local_target(request.values.get("next"), back), **values), form.status


def done(message, project, anchor=None):
    db.session.commit()
    flash(message, "success")
    return redirect(local_target(request.form.get("next"), url_for("projects.show", project_id=project.id, _anchor=anchor)))


@bp.route("/")
@login_required
def index():
    state = request.args.get("estado", "")
    state = state if state in STATES else ""
    chosen = projects.visible(current_user).options(db.selectinload(Project.milestones), db.joinedload(Project.lead), db.joinedload(Project.organisation)) \
        .filter(Project.status.in_([state] if state else Project.OPEN_STATES)).order_by(Project.name_key, Project.id).all()
    as_timeline = request.args.get("vista") == "cronograma" and not state
    day = today()
    return render_template("projects/index.html", projects=chosen, state=state, states=STATES, all_states=Project.STATES, day=day, as_timeline=as_timeline,
                           timeline=projects.timeline(chosen, day) if as_timeline else None, progress=projects.progress(), hours=projects.hours(),
                           sees_customers=current_user.can("comercial"), any_items=bool(chosen) or projects.visible(current_user).first() is not None)


def _source():
    """The project or template a new project is copied from."""
    source_id = request.values.get("de", type=int)
    source = db.session.get(Project, source_id) if source_id else None
    if source and not projects.sees(current_user, source):
        abort(403)
    return source


@bp.route("/novo", methods=["GET", "POST"])
@bp.route("/<int:project_id>/editar", methods=["GET", "POST"])
@login_required
def edit(project_id=None):
    project, source = (project_or_404(project_id, manage=True), None) if project_id else (None, _source())
    shown = project or source
    people = User.query.filter(db.or_(User.active, User.id.in_([person.id for person in project.members] if project else []))).order_by(User.name).all()
    sells, sees_value = current_user.can("comercial"), projects.sees_value(current_user)
    organisations = Organisation.query.filter(db.or_(Organisation.archived_at.is_(None), Organisation.id == (project.organisation_id if project else 0))) \
        .order_by(Organisation.name_key).with_entities(Organisation.id, Organisation.name).all() if sells else []
    names = ("name", "status", "organisation_id", "lead_id", "starts_on", "ends_on", "budget_hours", "description")
    if project:
        initial = {name: getattr(project, name) for name in names} | {"value": edit_money(project.value_cents)}
    else:
        initial = {"status": Project.ACTIVE, "lead_id": current_user.id, "starts_on": today(), "organisation_id": request.args.get("organizacao", type=int)}
        if source:
            initial |= {"budget_hours": source.budget_hours, "description": source.description, "name": "" if source.is_template else source.name}
            if request.args.get("estado") == Project.TEMPLATE:
                initial |= {"status": Project.TEMPLATE, "starts_on": source.starts_on or today()}
    initial["members"] = [person.id for person in project.members] if project else ([person.id for person in source.members if person.active] or [current_user.id]) if source else [current_user.id]
    form = Form(initial, submitted(), project and project.version)
    if form.submitted is not None:
        members, lead = form.many("members", people), form.record("lead_id", people)
        values = {"name": form.text("name", 120, required=True), "status": form.choice("status", Project.STATES), "lead": lead, "starts_on": form.date("starts_on"),
                  "ends_on": form.date("ends_on"), "description": form.text("description", 4000),
                  "budget_hours": form.integer("budget_hours", 1, 100000) if form.raw("budget_hours") else None}
        if sells:
            chosen = form.record("organisation_id", organisations)
            values["organisation"] = db.session.get(Organisation, chosen.id) if chosen else None
        if sees_value:
            values["value_cents"] = form.money("value")
        if values["starts_on"] and values["ends_on"] and values["ends_on"] < values["starts_on"]:
            form.fail("ends_on", "O fim não pode ser anterior ao início.")
        same_name = projects.visible(current_user).filter(Project.name_key == Project(name=values["name"]).name_key, Project.id != (project_id or 0))
        with db.session.no_autoflush:
            if values["name"] and same_name.first():
                form.fail("name", "Já existe um projeto com este nome.")
        if form.accepted(project and project.version):
            if lead and lead not in members:
                members.append(lead)
            if values["status"] == Project.TEMPLATE:
                # Dates of a template only matter as distances from its start.
                values["starts_on"] = values["starts_on"] or today()
            created, project = project is None, project or Project()
            previous_lead = None if created else project.lead_id
            previous_status = None if created else project.status
            changes, freed = projects.set_members(project, members)
            history.save(project, None if created else changes, **values)
            if not created and values["status"] == Project.TEMPLATE and previous_status != Project.TEMPLATE:
                projects.forget_notices(project)
            elif not created:
                milestone_ids = None
                if previous_lead and previous_lead != (lead.id if lead else None):
                    milestone_ids = [mid for mid, in db.session.query(Milestone.id).filter_by(project_id=project.id)]
                    notices.forget(*(f"milestone:{mid}" for mid in milestone_ids), user_ids=[previous_lead])
                if values["status"] == Project.CLOSED and previous_status != Project.CLOSED:
                    if milestone_ids is None:
                        milestone_ids = [mid for mid, in db.session.query(Milestone.id).filter_by(project_id=project.id)]
                    notices.settle(*(f"milestone:{mid}" for mid in milestone_ids))
            if created and source:
                projects.copy_plan(source, project, current_user)
            message = _("Projeto guardado.") + (" " + _("{n} tarefas ficaram sem pessoa.", n=freed) if freed else "")
            return done(message, project)
    heading = _("Editar projeto") if project else _("Novo projeto a partir de {name}", name=source.name) if source else _("Novo projeto")
    templates = [] if project or source else projects.visible(current_user).filter(Project.status == Project.TEMPLATE).order_by(Project.name_key).all()
    return form_page(form, "_project", heading, url_for("projects.show", project_id=shown.id) if shown else url_for("projects.index"), project=project, source=source,
                     templates=templates, people=people, organisations=organisations, states=Project.STATES, sells=sells, sees_value=sees_value)


@bp.route("/<int:project_id>")
@login_required
def show(project_id):
    project, day = project_or_404(project_id), today()
    manages, sees_value = projects.may_manage(current_user, project), projects.sees_value(current_user)
    person_id = request.args.get("pessoa", type=int)
    changes = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter_by(kind="project", record_id=project.id).order_by(RecordChange.id.desc())
    hidden = [name for name, seen in (("value_cents", sees_value), ("organisation", current_user.can("comercial"))) if not seen]
    by_person = projects.hours_by_person(project)
    done_tasks, total = projects.progress().get(project.id, (0, 0))
    return render_template(
        "projects/show.html", project=project, states=Project.STATES, day=day, manages=manages, columns=todo.columns(current_user, project, person_id, day, RECENT), person_id=person_id,
        done_tasks=done_tasks, total_tasks=total, by_person=by_person if manages else [item for item in by_person if item[0].id == current_user.id],
        result=projects.results([project])[0], budgets=expenses.budgets_for(project) if current_user.can("financas") else [],
        sees_money=current_user.can("financas"), sees_value=sees_value, sees_customers=current_user.can("comercial"), task_states=Task.STATES, priorities=Task.PRIORITIES,
        history=[history.describe(item, hidden) for item in changes], can_delete=manages and not projects.in_use(project))


@bp.route("/<int:project_id>/apagar", methods=["POST"])
@login_required
def delete(project_id):
    """Only a project that nothing belongs to can go. The others are closed or joined."""
    project = project_or_404(project_id, manage=True)
    same_version(project)
    if projects.in_use(project):
        abort(409)
    history.record("apagou", project)
    db.session.delete(project)
    db.session.commit()
    flash("Projeto apagado.", "success")
    return redirect(url_for("projects.index"))


@bp.route("/<int:project_id>/juntar", methods=["GET", "POST"])
@login_required
@admin_required
def merge(project_id):
    """Join a duplicate, such as the same project typed with two names in the work log."""
    rows = {}
    if request.method == "POST":
        # Lock both projects in ascending id order so opposite-direction merges cannot deadlock.
        other_id = request.form.get("other_id", type=int)
        ids = sorted({project_id, *([other_id] if other_id else [])})
        rows = {item.id: item for item in Project.query.filter(Project.id.in_(ids)).order_by(Project.id).with_for_update(key_share=True).populate_existing()}
        project = rows.get(project_id) or abort(404)
    else:
        project = project_or_404(project_id)
    others = Project.query.filter(Project.id != project.id).order_by(Project.name_key, Project.id).all()
    form = Form({"other_id": None}, submitted(), project.version)
    if form.submitted is not None:
        chosen = form.record("other_id", others, required=True)
        if not form.checked("confirmed"):
            form.fail("confirmed", "Confirme que quer juntar os dois projetos.")
        if form.accepted(project.version):
            other = rows.get(chosen.id) or abort(409)
            projects.merge(project, other)
            return done("Projetos juntos.", project)
    return form_page(form, "_merge", _("Juntar um projeto a {name}", name=project.name), url_for("projects.show", project_id=project.id), others=others, button=_("Juntar"))


# ── Milestones ──

def _milestone(milestone_id):
    project = project_or_404(db.get_or_404(Milestone, milestone_id).project_id, manage=True)
    return db.session.get(Milestone, milestone_id, populate_existing=True) or abort(404), project


@bp.route("/<int:project_id>/marcos/novo", methods=["GET", "POST"])
@bp.route("/marcos/<int:milestone_id>/editar", methods=["GET", "POST"])
@login_required
def edit_milestone(project_id=None, milestone_id=None):
    item, project = _milestone(milestone_id) if milestone_id else (None, project_or_404(project_id, manage=True))
    form = Form({"title": item.title, "due_on": item.due_on} if item else {}, submitted(), item and item.version)
    if form.submitted is not None:
        values = {"title": form.text("title", 200, required=True), "due_on": form.date("due_on", required=True)}
        if form.accepted(item and item.version):
            previous_due = item.due_on if item else None
            saved = item or Milestone(project_id=project.id)
            history.save(saved, **values)
            if item and saved.due_on > today() + timedelta(days=7):
                notices.settle(f"milestone:{saved.id}")
            elif previous_due and previous_due != saved.due_on:
                notices.settle(f"milestone:{saved.id}:{previous_due}")
            return done("Marco guardado.", project, "marcos")
    return form_page(form, "_milestone", _("Editar marco") if item else _("Novo marco"), url_for("projects.show", project_id=project.id, _anchor="marcos"), subtitle=project.name)


@bp.route("/marcos/<int:milestone_id>/concluir", methods=["POST"])
@login_required
def finish_milestone(milestone_id):
    item, project = _milestone(milestone_id)
    same_version(item)
    history.save(item, done_on=None if item.done_on else today())
    if item.done_on:
        notices.settle(f"milestone:{item.id}")
    return done("Marco concluído." if item.done_on else "Marco reaberto.", project, "marcos")


@bp.route("/marcos/<int:milestone_id>/apagar", methods=["POST"])
@login_required
def delete_milestone(milestone_id):
    item, project = _milestone(milestone_id)
    same_version(item)
    for task in Task.query.filter_by(milestone_id=item.id).order_by(Task.id):
        task.milestone_id = None
    history.record("apagou", item)
    notices.forget(f"milestone:{item.id}")
    db.session.flush()
    db.session.delete(item)
    return done("Marco apagado.", project, "marcos")


# ── All projects together ──

@bp.route("/carga")
@login_required
def workload():
    weeks, rows = projects.workload(projects.planned_for(current_user), today())
    return render_template("projects/workload.html", weeks=weeks, rows=rows)


@bp.route("/resultados")
@login_required
@area_required("financas")
def results():
    state = request.args.get("estado", "")
    state = state if state in ("", Project.CLOSED) else ""
    chosen = Project.query.options(db.joinedload(Project.organisation)).filter(Project.status.in_([state] if state else Project.OPEN_STATES)).order_by(Project.name_key, Project.id).all()
    return render_template("projects/results.html", rows=projects.results(chosen), state=state, states={"": "Em aberto", Project.CLOSED: "Concluídos"},
                           opens={project.id for project in projects.visible(current_user)}, sees_customers=current_user.can("comercial"))
