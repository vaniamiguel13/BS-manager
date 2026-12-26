"""One week of the work log as a grid: a line for each task and a column for each day."""
from datetime import timedelta
from types import SimpleNamespace

from .. import db
from ..models import Project, Task, TaskEntry
from ..utils import edit_hours, parse_hours
from . import projects, todo


def monday_of(day):
    return day - timedelta(days=day.weekday())


def _key(entry):
    return (entry.task_id, None, "") if entry.task_id else (None, entry.project_id, entry.title)


def entries(user_id, monday):
    """{(task, project, title): seven lists of records}"""
    found = {}
    for entry in TaskEntry.query.filter(TaskEntry.user_id == user_id, TaskEntry.date.between(monday, monday + timedelta(days=6))) \
            .options(db.joinedload(TaskEntry.project), db.joinedload(TaskEntry.task)).order_by(TaskEntry.id):
        found.setdefault(_key(entry), [[] for _day in range(7)])[entry.date.weekday()].append(entry)
    return found


def _line(task, project, title, days=None, linked=True, new=False):
    """A line of the grid. A day with several records shows their sum and is changed in the work log."""
    cells = []
    for items in days or [[] for _day in range(7)]:
        value = edit_hours(sum(item.hours for item in items)) if items else ""
        cells.append(SimpleNamespace(value=value, saved=value, several=len(items) > 1, error=None))
    # Validation releases the lock before rendering. Keep the display values across rollback.
    return SimpleNamespace(task_id=task.id if task else None, task_project_id=task.project_id if task else None,
                           project_id=project.id if project else None, project_name=project.name if project else "", project_key=project.name_key if project else "",
                           title=task.title if task and linked else title, linked=bool(task) and linked, new=new, cells=cells, error=None,
                           hours=[sum(item.hours for item in items) for items in days or [[]] * 7])


def lines(user, monday, previous=False, viewer=None):
    """What was recorded in the week, then tasks under way and, when asked, the lines of the week before."""
    viewer = viewer or user
    found = entries(user.id, monday)
    known = {key: next(items[0] for items in days if items) for key, days in found.items()}
    if previous:
        for key, days in entries(user.id, monday - timedelta(days=7)).items():
            sample = next(items[0] for items in days if items)
            if sample.task and not todo.trackable(viewer, sample.task):
                continue
            if not sample.task and sample.project and not (projects.sees(viewer, sample.project) and sample.project.status in Project.OPEN_STATES):
                continue
            known.setdefault(key, sample)
    result = [_line(entry.task, entry.project, entry.title, found.get(key), linked=todo.trackable(viewer, entry.task)) for key, entry in known.items()]
    doing = todo.query(user, person_id=user.id, states=(Task.DOING,)).all()
    result += [_line(task, task.project, task.title) for task in doing if (task.id, None, "") not in known]
    return sorted(result, key=lambda line: (line.project_id is None, line.project_key, line.title.casefold()))


def typed(form, user, monday, offered, viewer=None):
    """The submitted lines, with an error on every cell that cannot be saved. offered are the projects the person may choose."""
    viewer = viewer or user
    allowed, found, seen, result = {project.id: project for project in offered}, entries(user.id, monday), set(), []
    # Every rendered line has a title field. Bound the work by submitted fields, even if the hidden count is wrong.
    count = min(form.get("linhas", 0, type=int), len(form))
    rows = {index: form.get(f"task-{index}", type=int) for index in range(count) if f"title-{index}" in form or f"task-{index}" in form}
    ids = {number for number in rows.values() if number}
    tasks = {task.id: task for task in Task.query.filter(Task.id.in_(ids)).options(
        db.joinedload(Task.project).selectinload(Project.members))} if ids else {}
    for index, number in rows.items():
        task = tasks.get(number)
        project_id, title = form.get(f"project-{index}", type=int), form.get(f"title-{index}", "").strip()
        days = found.get((task.id, None, "") if task else (None, project_id, title))
        usable = todo.trackable(viewer, task)
        # A line without records yet needs the same access as a new record.
        hidden = bool(task) and not days and not usable
        task = None if hidden else task
        linked = bool(task) and usable
        project = next((item.project for items in days or () for item in items), None) if days else allowed.get(project_id)
        if task and days and not linked:
            title = next((item.title for items in days for item in items), title)
        line = _line(task, project, title, days, linked=linked, new=index == count - 1 and not (task or days or hidden))
        if hidden or not days and (project_id and not task and project is None or len(title) > 200):
            line.error = "Escolha um projeto da lista e uma tarefa até 200 caracteres."
        key = (task.id, None, "") if task else (None, project.id if project else None, title)
        if not line.error and (task or title):
            if key in seen:
                line.error = "Esta tarefa aparece repetida na grelha."
            else:
                seen.add(key)
        for day, cell in enumerate(line.cells):
            value, before = form.get(f"h-{index}-{day}", "").strip(), form.get(f"o-{index}-{day}", "")
            if value == before:
                continue
            if cell.several or before != cell.saved:
                cell.error = "Estas horas mudaram entretanto."
            if cell.several:
                continue  # Keep the new sum and the link to the individual records.
            cell.value = value
            if value and task and not linked and not days[day]:
                cell.error = "Já não tem acesso a esta tarefa."
                continue
            try:
                if value and parse_hours(value) > 24:
                    raise ValueError(value)
            except ValueError:
                cell.error = "Use 1:30 ou 1,5, até 24."
        if not line.error and not line.title and any(cell.value for cell in line.cells):
            line.error = "Indique o título da tarefa."
        if days or task or title or line.error or any(cell.value for cell in line.cells):  # The empty line for something new is offered again anyway.
            result.append(line)
    return result


def save(user, monday, submitted):
    """Store the cells that changed. Emptying a cell deletes its record, unless it has a description to keep."""
    changed = 0
    found = entries(user.id, monday)
    for line in submitted:
        days = found.get((line.task_id, None, "") if line.task_id else (None, line.project_id, line.title), [[] for _day in range(7)])
        for day, cell in enumerate(line.cells):
            if cell.value == cell.saved:
                continue
            hours, entry = parse_hours(cell.value) if cell.value else 0, next(iter(days[day]), None)
            if (entry and cell.value and edit_hours(entry.hours) == edit_hours(hours)) or not (entry or hours):
                continue
            changed += 1
            if entry is None:
                project_id = line.task_project_id if line.task_id else line.project_id
                db.session.add(TaskEntry(user_id=user.id, date=monday + timedelta(days=day), task_id=line.task_id, project_id=project_id, title=line.title, hours=hours))
            elif cell.value or entry.description:
                entry.hours = hours
            else:
                db.session.delete(entry)
    return changed

