"""Assigned tasks: my list, the task page, its comments, checklist and timer."""
from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db, history
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import ChecklistItem, Milestone, Project, RecordChange, Task, TaskComment, TaskEntry, TaskMention, Timer, User
from ..services import notices, projects, todo
from ..utils import edit_hours, format_hours, today
from .customers import submitted
from .subscriptions import same_version

bp = Blueprint("todo", __name__, url_prefix="/a-fazer")


def _lock_projects(*project_ids):
    """Lock projects in ascending id order before locking any of their tasks, matching projects.* routes."""
    ids = sorted({pid for pid in project_ids if pid})
    if ids:
        Project.query.filter(Project.id.in_(ids)).order_by(Project.id).with_for_update(key_share=True).populate_existing().all()
    return set(ids)


def task_or_404(task_id, extra_project_id=None, options=()):
    """A task this person may open, locked after its project while the request changes it."""
    if request.method == "POST":
        seen = db.session.scalar(db.select(Task.project_id).where(Task.id == task_id))
        for _attempt in range(2):
            locked_projects = _lock_projects(seen, extra_project_id)
            task = db.session.get(Task, task_id, with_for_update={"key_share": True}, populate_existing=True) or abort(404)
            if not task.project_id or task.project_id in locked_projects:
                break
            seen = task.project_id
            db.session.rollback()
    else:
        task = db.session.get(Task, task_id, options=options, populate_existing=True) or abort(404)
    if not todo.sees(current_user, task):
        abort(403)
    return task


def done(message, task, anchor=None):
    db.session.commit()
    flash(message, "success")
    return redirect(local_target(request.form.get("next"), url_for("todo.show", task_id=task.id, _anchor=anchor)))


def colleagues(user):
    """People whose tasks this person may look at: everyone for administrators, otherwise those of their projects."""
    found = User.query.filter(User.active)
    if not user.is_admin:
        shared = projects.visible(user).with_entities(Project.id)
        found = found.filter(db.or_(User.id == user.id, User.id.in_(db.session.query(projects.ProjectMember.user_id).filter(projects.ProjectMember.project_id.in_(shared)))))
    return found.order_by(User.name).all()


@bp.route("/")
@login_required
def index():
    day, people = today(), colleagues(current_user)
    person = request.args.get("pessoa", "")
    # Without a choice it is the person's own list; "todas" shows everyone's.
    person_id = None if person == "todas" else int(person) if person.isascii() and person.isdigit() and len(person) < 10 and int(person) in [item.id for item in people] else current_user.id
    project_id, priority = request.args.get("projeto", type=int), request.args.get("prioridade", "")
    finished = request.args.get("estado") == Task.DONE
    found = todo.query(current_user, person_id, project_id, priority if priority in Task.PRIORITIES else "", states=(Task.DONE,) if finished else None)
    if finished:
        found = found.order_by(None).order_by(Task.done_at.desc(), Task.id.desc()).limit(100)
    tasks = todo.with_counts(found.all())
    sections = [("Feitas", tasks)] if finished and tasks else todo.groups(tasks, day)
    return render_template("todo/index.html", sections=sections, day=day, people=people, person_id=person_id, everyone=person == "todas", project_id=project_id, priority=priority,
                           finished=finished, projects=projects.choices(), priorities=Task.PRIORITIES, states=Task.STATES, unseen=todo.unseen(current_user))


@bp.route("/nova", methods=["GET", "POST"])
@bp.route("/<int:task_id>/editar", methods=["GET", "POST"])
@login_required
def edit(task_id=None):
    target_project = request.form.get("project_id", type=int) if request.method == "POST" else None
    if task_id:
        task = task_or_404(task_id, extra_project_id=target_project)
    else:
        if request.method == "POST":
            _lock_projects(target_project)
        task = None
    offered = projects.choices(task and task.project)
    if not task and (template := db.session.get(Project, request.values.get("projeto", 0, type=int))) and template.is_template and projects.sees(current_user, template):
        offered.append(template)  # Tasks are added to a template from its own page.
    people = User.query.filter(db.or_(User.active, User.id == (task.assignee_id if task else None))).order_by(User.name).all()
    if task:
        initial = {name: getattr(task, name) for name in ("title", "project_id", "assignee_id", "due_on", "status", "priority", "repeats", "milestone_id", "description")}
        initial["estimate"] = edit_hours(task.estimate_hours) if task.estimate_hours else ""
    else:
        initial = {"project_id": request.args.get("projeto", type=int), "assignee_id": current_user.id, "status": Task.TODO, "priority": "normal"}
        if request.args.get("estado") in Task.OPEN_STATES:
            initial["status"] = request.args["estado"]
    # Milestones belong to the project the page was opened with.
    shown = next((item for item in offered if str(item.id) == str(initial["project_id"])), None)
    milestones = {str(item.id): f"{item.title} · {item.due_on:%d/%m/%Y}" for item in shown.milestones if not item.done_on or task and item.id == task.milestone_id} if shown else {}
    form = Form(initial, submitted(), task and task.version)
    if form.submitted is not None:
        project, assignee = form.record("project_id", offered), form.record("assignee_id", people)
        status, repeats, due_on = form.choice("status", Task.STATES), form.choice("repeats", Task.REPEATS, required=False), form.date("due_on")
        values = {"title": form.text("title", 200, required=True), "project": project, "assignee": assignee, "due_on": due_on, "priority": form.choice("priority", Task.PRIORITIES),
                  "estimate_hours": form.hours("estimate", 1000), "repeats": repeats, "description": form.text("description", 4000)}
        milestone = form.choice("milestone_id", milestones, required=False) if milestones else None
        values["milestone"] = db.session.get(Milestone, int(milestone)) if milestone and project is shown else None
        if repeats and not due_on:
            form.fail("due_on", "Indique a data da primeira vez.")
        joins = project and assignee and assignee not in project.members
        if joins and not assignee.active:
            form.fail("assignee_id", "{name} já não tem conta ativa e não pode entrar neste projeto.", name=assignee.name)
        elif joins and not projects.may_manage(current_user, project):
            form.fail("assignee_id", "{name} não faz parte deste projeto. Peça a quem é responsável para juntar.", name=assignee.name)
        if form.accepted(task and task.version):
            message = _("Tarefa guardada.")
            if joins:
                changes, _freed = projects.set_members(project, [*project.members, assignee])
                history.record("alterou", project, changes)
                message += " " + _("{name} passou a fazer parte do projeto.", name=assignee.name)
            if not repeats:
                repeat_day = None
            elif task and task.repeats and task.due_on == due_on:
                repeat_day = task.repeat_day
            else:
                repeat_day = due_on.day
            before = task.assignee_id if task else None
            previous_due = task.due_on if task else None
            existed = task is not None
            task = task or Task(created_by_id=current_user.id, status=Task.TODO)
            task.repeat_day = repeat_day
            history.save(task, **values)
            message += _follow(todo.move(task, status, today()))
            db.session.flush()
            if existed:
                todo.prune_notices(task)
                if task.due_on is None or task.due_on > today():
                    notices.settle(f"task-due:{task.id}")
                elif previous_due and previous_due != task.due_on:
                    notices.settle(f"task-due:{task.id}:{previous_due}")
            if task.assignee_id != before:
                todo.handed(task, current_user)
            return done(message, task)
    back = url_for("todo.show", task_id=task.id) if task else url_for("projects.show", project_id=shown.id) if shown else url_for("todo.index")
    return render_template("form.html", form=form, part="todo/_task.html", heading=_("Editar tarefa") if task else _("Nova tarefa"), back=local_target(request.values.get("next"), back), task=task,
                           projects=offered, people=people, milestones=milestones, states=Task.STATES, priorities=Task.PRIORITIES, repeats=Task.REPEATS), form.status


def _follow(task):
    return " " + _("A próxima ficou para {date}.", date=task.due_on.strftime("%d/%m/%Y")) if task else ""


@bp.route("/<int:task_id>")
@login_required
def show(task_id):
    options = (
        db.joinedload(Task.project).selectinload(Project.members), db.joinedload(Task.assignee), db.joinedload(Task.created_by), db.joinedload(Task.milestone),
        db.selectinload(Task.checklist), db.selectinload(Task.comments).joinedload(TaskComment.author),
        db.selectinload(Task.comments).selectinload(TaskComment.mentions).joinedload(TaskMention.user),
    )
    task = task_or_404(task_id, options=options)
    if todo.mark_seen(current_user, task):
        task = db.session.get(Task, task.id, options=options, populate_existing=True)
    manages = task.project and projects.may_manage(current_user, task.project) or current_user.is_admin
    entries = TaskEntry.query.filter_by(task_id=task.id).options(db.joinedload(TaskEntry.user)).order_by(TaskEntry.date.desc(), TaskEntry.id.desc()).all()
    changes = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter_by(kind="task", record_id=task.id).order_by(RecordChange.id.desc())
    return render_template("todo/show.html", task=task, day=today(), states=Task.STATES, priorities=Task.PRIORITIES, repeats=Task.REPEATS, worked=sum(item.hours for item in entries),
                           # What each colleague worked is for whoever leads the project.
                           entries=[item for item in entries if manages or item.user_id == current_user.id], readers=[person for person in todo.readers(task) if person.id != current_user.id],
                           can_delete=todo.may_delete(current_user, task), history=[history.describe(item) for item in changes])


@bp.route("/<int:task_id>/estado", methods=["POST"])
@login_required
def move(task_id):
    """Change only the status, from a list or the board."""
    task, status = task_or_404(task_id), request.form.get("status")
    if status not in Task.STATES:
        abort(400)
    same_version(task)
    message = _("«{title}» está agora em {status}.", title=task.title, status=_(Task.STATES[status])) + _follow(todo.move(task, status, today()))
    return done(message, task)


@bp.route("/<int:task_id>/apagar", methods=["POST"])
@login_required
def delete(task_id):
    """The hours already recorded stay in the work log."""
    task = task_or_404(task_id)
    if not todo.may_delete(current_user, task):
        abort(403)
    same_version(task)
    if Timer.query.filter_by(task_id=task.id).first():
        flash("Alguém está a contar tempo nesta tarefa. Pare o temporizador primeiro.", "error")
        return redirect(url_for("todo.show", task_id=task.id))
    db.session.execute(db.update(TaskEntry).where(TaskEntry.task_id == task.id).values(task_id=None).execution_options(synchronize_session=False))
    back = url_for("projects.show", project_id=task.project_id) if task.project_id else url_for("todo.index")
    history.record("apagou", task)
    notices.forget(f"task:{task.id}", f"task-due:{task.id}", f"mention:{task.id}")
    db.session.delete(task)
    db.session.commit()
    flash("Tarefa apagada.", "success")
    return redirect(back)


# ── Comments ──

@bp.route("/<int:task_id>/comentarios", methods=["POST"])
@login_required
def add_comment(task_id):
    task, body = task_or_404(task_id), request.form.get("body", "").replace("\r\n", "\n").strip()
    if not body or len(body) > 4000:
        flash("Escreva um comentário até 4000 caracteres.", "error")
        return redirect(url_for("todo.show", task_id=task.id, _anchor="comentarios"))
    called = [person.user_id for person in todo.comment(task, body, current_user).mentions]
    names = ", ".join(name for name, in db.session.query(User.name).filter(User.id.in_(called)).order_by(User.name))
    return done(_("Comentário guardado. Avisámos {names}.", names=names) if names else "Comentário guardado.", task, "comentarios")


@bp.route("/comentarios/<int:comment_id>/apagar", methods=["POST"])
@login_required
def delete_comment(comment_id):
    item = db.get_or_404(TaskComment, comment_id)
    task = task_or_404(item.task_id)
    item = db.session.get(TaskComment, comment_id, populate_existing=True) or abort(404)
    if item.author_id != current_user.id and not current_user.is_admin:
        abort(403)
    notices.forget(f"mention:{task.id}:{item.id}")
    db.session.delete(item)
    return done("Comentário apagado.", task, "comentarios")


# ── Checklist ──

@bp.route("/<int:task_id>/pontos", methods=["POST"])
@login_required
def add_item(task_id):
    """Add one step, or several when a list is pasted with one per line."""
    task = task_or_404(task_id)
    titles = [line.strip(" -*•\t") for line in request.form.get("title", "").splitlines()]
    titles = [title for title in titles if title]
    if not titles or any(len(title) > 200 for title in titles) or len(titles) + len(task.checklist) > 100:
        flash("Escreva um ponto por linha, até 200 caracteres cada e 100 pontos no total.", "error")
        return redirect(url_for("todo.show", task_id=task.id, _anchor="pontos"))
    db.session.add_all([ChecklistItem(task_id=task.id, title=title) for title in titles])
    return done("Lista atualizada.", task, "pontos")


def _item(item_id):
    item = db.get_or_404(ChecklistItem, item_id)
    task = task_or_404(item.task_id)
    return db.session.get(ChecklistItem, item_id, populate_existing=True) or abort(404), task


@bp.route("/pontos/<int:item_id>", methods=["POST"])
@login_required
def tick(item_id):
    item, task = _item(item_id)
    # The page says which state it wants, so two people ticking the same step agree.
    item.done = request.form.get("done") == "1"
    return done("Lista atualizada.", task, "pontos")


@bp.route("/pontos/<int:item_id>/apagar", methods=["POST"])
@login_required
def delete_item(item_id):
    item, task = _item(item_id)
    db.session.delete(item)
    return done("Lista atualizada.", task, "pontos")


# ── Timer ──

def _finish_timer(stopped, back, started=""):
    entry, hours, capped = stopped
    db.session.commit()
    if entry and (hours > todo.FORGOTTEN or capped):
        if started:
            flash(started, "success")
        if hours > todo.FORGOTTEN:
            flash(_("O temporizador esteve ligado {time}. Confirme as horas.", time=format_hours(hours)), "info")
        if capped:
            flash("O registo atingiu o limite de 24 horas. Reveja o total deste dia.", "info")
        return redirect(url_for("tasks.edit", task_id=entry.id, next=back))
    counted = _("{time} registados em «{title}».", time=format_hours(hours), title=entry.title) if entry else _("Passou menos de um minuto, por isso nada foi registado.")
    flash(" ".join(filter(None, (started, counted))), "success" if entry or started else "info")
    return redirect(back)


@bp.route("/<int:task_id>/temporizador", methods=["POST"])
@login_required
def start_timer(task_id):
    task = task_or_404(task_id)
    if task.project and task.project.is_template or not task.is_open:
        abort(409)
    stopped = todo.start(current_user, task, today())
    started = _("A contar o tempo em «{title}».", title=task.title)
    if stopped:
        back = local_target(request.form.get("next"), url_for("todo.show", task_id=task.id))
        return _finish_timer(stopped, back, started)
    return done(started, task)


@bp.route("/temporizador/parar", methods=["POST"])
@login_required
def stop_timer():
    back = local_target(request.form.get("next"), url_for("todo.index"))
    try:
        stopped = todo.stop(current_user)
    except todo.TimerError as error:
        flash(str(error), "info")
        return redirect(back)
    return _finish_timer(stopped, back)
