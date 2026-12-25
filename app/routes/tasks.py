from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

from flask import Blueprint, abort, redirect, render_template, request, url_for
from ..i18n import flash, gettext as _, local_target
from flask_login import current_user, login_required

from .. import db
from ..csv_files import csv_response, csv_text
from ..models import Project, Task, TaskEntry, User
from ..services import projects, timesheet, todo
from ..services.attendance import lock_users
from ..utils import parse_date, parse_hours, parse_month, today

bp = Blueprint("tasks", __name__, url_prefix="/tarefas")


def _filtered_query():
    first, following = parse_month(request.args.get("mes"))
    query = TaskEntry.query.filter(TaskEntry.date >= first, TaskEntry.date < following)
    user_id = request.args.get("user", type=int)
    if current_user.is_admin:
        if user_id:
            query = query.filter(TaskEntry.user_id == user_id)
    else:
        query = query.filter(TaskEntry.user_id == current_user.id)
    project_id = request.args.get("projeto", type=int)
    if project_id:
        query = query.filter(TaskEntry.project_id == project_id)
    return first, following, query.options(db.joinedload(TaskEntry.project), db.joinedload(TaskEntry.user)).order_by(TaskEntry.date.desc(), TaskEntry.id.desc())


def _recorded_projects():
    """Projects with work recorded, to filter the list. Without administration, only this person's own work."""
    used = db.select(TaskEntry.project_id).where(TaskEntry.project_id.is_not(None))
    if not current_user.is_admin:
        used = used.where(TaskEntry.user_id == current_user.id)
    return Project.query.filter(Project.id.in_(used)).order_by(Project.name_key).all()


def _get_own_or_admin(task_id):
    task = db.get_or_404(TaskEntry, task_id)
    if task.user_id != current_user.id and not current_user.is_admin:
        abort(403)
    return task


@bp.route("/")
@login_required
def index():
    first, following, query = _filtered_query()
    entries = query.all()
    days, per_project = {}, {}
    for entry in entries:
        days.setdefault(entry.date, []).append(entry)
        name = entry.project.name if entry.project else ""
        per_project[name] = per_project.get(name, 0) + entry.hours
    return render_template(
        "tasks/index.html",
        entries=entries,
        days=days,
        by_project=sorted(per_project.items(), key=lambda item: (-item[1], item[0])),
        total=sum(e.hours for e in entries),
        first=first,
        prev_month=(first - timedelta(days=1)).strftime("%Y-%m"),
        next_month=following.strftime("%Y-%m"),
        projects=_recorded_projects(),
        users=User.query.order_by(User.name).all() if current_user.is_admin else [],
    )


def _after_save(task):
    """Return to the list the entry was opened from, unless it now belongs to another month."""
    month = task.date.strftime("%Y-%m")
    listing = url_for("tasks.index", mes=month, user=task.user_id if current_user.is_admin else None)
    target = local_target(request.form.get("next"), listing)
    parts = urlsplit(target)
    if parts.path == url_for("tasks.index"):
        shown = parse_qs(parts.query).get("mes", [today().strftime("%Y-%m")])[0]
        return target if shown == month else listing
    return target


@bp.route("/nova", methods=["GET", "POST"])
@bp.route("/<int:task_id>/editar", methods=["GET", "POST"])
@login_required
def edit(task_id=None):
    task = _get_own_or_admin(task_id) if task_id else None
    if task and task.user.anonymised_at:
        abort(404)
    submitted = request.form if request.method == "POST" else None
    source_id = request.args.get("de", type=int) if task is None else None
    source = _get_own_or_admin(source_id) if source_id else None
    # The assigned task these hours belong to, when opened from it.
    planned = (task or source).task if task or source else db.session.get(Task, request.values.get("tarefa", 0, type=int))
    if planned and not (task or source):
        if not todo.sees(current_user, planned):
            abort(403)
        if planned.project and planned.project.is_template:
            abort(409)
    if planned and not todo.trackable(current_user, planned):
        planned = None
    offered = projects.choices(*(item.project for item in (task, source, planned) if item))
    page = {"task": task, "source": source, "planned": planned, "projects": offered, "default_date": today(), "submitted": submitted,
            "users": User.query.filter(User.anonymised_at.is_(None)).order_by(User.name).all() if current_user.is_admin else []}
    if request.method == "POST":
        title = request.form.get("title", "").strip()
        task_date = parse_date(request.form.get("date"))
        raw_date = request.form.get("date", "")
        try:
            hours = parse_hours(request.form.get("hours", "").strip() or "0")
        except ValueError:
            hours = None
        description = request.form.get("description", "").strip()
        project = next((item for item in offered if str(item.id) == request.form.get("project_id")), None)
        target_user_id = (request.form.get("user_id", type=int) if "user_id" in request.form else (task.user_id if task else current_user.id)) if current_user.is_admin else current_user.id
        errors = []
        if not task_date or not 1900 <= task_date.year <= 9998 or not raw_date or raw_date != task_date.isoformat():
            errors.append("Indique uma data válida.")
        if not title:
            errors.append("Indique o título da tarefa.")
        if hours is None or hours > 24:
            errors.append("Indique as horas como 1:30 ou 1,5, até 24.")
        if len(description) > 10000:
            errors.append("A descrição não pode exceder 10000 caracteres.")
        if request.form.get("project_id") and project is None:
            errors.append("Escolha um projeto da lista.")
        if len(title) > 200:
            errors.append("O título não pode exceder 200 caracteres.")
        target_user = db.session.get(User, target_user_id) if target_user_id else None
        if target_user is None or target_user.anonymised_at:
            errors.append("Escolha um colaborador válido.")
        if errors:
            for message in errors:
                flash(message, "error")
        else:
            if task is None:
                task = TaskEntry(user_id=target_user_id)
                db.session.add(task)
            elif current_user.is_admin:
                task.user_id = target_user_id
            task.date = task_date
            task.title = title
            task.project = project
            if planned is not None:
                task.task = planned if project and planned.project_id == project.id or not (project or planned.project_id) else None
            elif task.task is not None and not (project and task.task.project_id == project.id or not (project or task.task.project_id)):
                task.task = None
            task.description = description
            task.hours = hours
            db.session.commit()
            flash("Registo guardado.", "success")
            return redirect(_after_save(task))
        return render_template("tasks/edit.html", default_user_id=current_user.id, **page), 400
    return render_template("tasks/edit.html", default_user_id=request.args.get("user", type=int) or current_user.id, **page)


@bp.route("/<int:task_id>/apagar", methods=["POST"])
@login_required
def delete(task_id):
    task = _get_own_or_admin(task_id)
    if task.user.anonymised_at:
        abort(404)
    month = task.date.strftime("%Y-%m")
    db.session.delete(task)
    db.session.commit()
    flash("Registo apagado.", "success")
    return redirect(local_target(request.form.get("next"), url_for("tasks.index", mes=month)))


@bp.route("/exportar")
@login_required
def export():
    first, _following, query = _filtered_query()
    header = [_(label) for label in ["Colaborador", "Data", "Projeto", "Tarefa", "Descrição", "Horas"]]
    return csv_response(f"tarefas-{first:%Y-%m}", header, (
        [csv_text(e.user.name), e.date.isoformat(), csv_text(e.project.name if e.project else ""), csv_text(e.title), csv_text(e.description),
         f"{e.hours:.2f}".replace(".", ",")] for e in query))


# ── The week as a grid ──

def _week_page(person, monday, lines, status=200):
    return render_template("tasks/week.html", person=person, monday=monday, lines=lines, totals=[sum(line.hours[index] for line in lines) for index in range(7)], days=[monday + timedelta(days=index) for index in range(7)],
                           previous=monday - timedelta(days=7), following=monday + timedelta(days=7), this_week=timesheet.monday_of(today()), projects=projects.choices(),
                           users=User.query.filter(User.active).order_by(User.name).all() if current_user.is_admin else []), status


@bp.route("/semana", methods=["GET", "POST"])
@login_required
def week():
    """Hours of one week, for this person or, for administrators, anyone."""
    person = current_user
    if current_user.is_admin and (user_id := request.args.get("user", type=int)):
        person = db.get_or_404(User, user_id)
    if person.anonymised_at:
        abort(404)
    monday = timesheet.monday_of(parse_date(request.args.get("semana"), today()))
    if not 1900 <= monday.year <= 9997:
        abort(400)
    if request.method == "GET":
        return _week_page(person, monday, timesheet.lines(person, monday, previous=request.args.get("linhas") == "anteriores", viewer=current_user))
    lock_users(person.id)  # Two windows saving the same week wait for each other.
    if db.session.get(User, person.id, populate_existing=True).anonymised_at:
        abort(404)
    lines = timesheet.typed(request.form, person, monday, projects.choices(), viewer=current_user)
    if any(line.error or any(cell.error for cell in line.cells) for line in lines):
        db.session.rollback()
        flash("Reveja os campos assinalados. Nada foi guardado.", "error")
        return _week_page(person, monday, lines, 400)
    changed = timesheet.save(person, monday, lines)
    db.session.commit()
    flash("Semana guardada." if changed else "Nada mudou nesta semana.", "success" if changed else "info")
    return redirect(url_for("tasks.week", semana=monday.isoformat(), user=person.id if person.id != current_user.id else None))
