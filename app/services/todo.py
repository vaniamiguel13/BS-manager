"""Assigned tasks: who sees them, what repeats, who is called into a comment and the time spent on them."""
from datetime import date, datetime, time, timedelta
import re

from .. import db, history
from ..attendance_time import local_to_utc, to_local, utc_now
from ..holidays import is_working_day
from ..i18n import gettext as _
from ..models import ChecklistItem, Notification, Project, Task, TaskComment, TaskEntry, TaskMention, Timer, User
from ..models.customers import search_key
from . import notices, projects
from .attendance import lock_users
from .subscriptions import add_months

DAYS = {"semanal": 7, "quinzenal": 14}
MONTHS = {"mensal": 1, "trimestral": 3, "anual": 12}
# Priorities from the most to the least urgent, for sorting.
URGENCY = db.case({code: position for position, code in enumerate(Task.PRIORITIES)}, value=Task.priority)
# After this long, the timer was probably forgotten.
FORGOTTEN = 12


GROUPS = ("Em atraso", "Hoje", "Até ao fim da semana", "Mais tarde", "Sem data")


class TimerError(ValueError):
    """The text is shown to the person."""


# ── Access ──

def visible(user):
    """Tasks this person may open: those of their projects, and those outside a project that they wrote or have to do."""
    if user.is_admin:
        return Task.query
    mine = db.and_(Task.project_id.is_(None), db.or_(Task.created_by_id == user.id, Task.assignee_id == user.id))
    return Task.query.filter(db.or_(mine, Task.project.has(Project.members.any(User.id == user.id))))


def sees(user, task):
    if user.is_admin:
        return True
    return projects.sees(user, task.project) if task.project else user.id in (task.created_by_id, task.assignee_id)


def trackable(user, task):
    """Whether this person may open and log new hours against this task."""
    return bool(task) and sees(user, task) and not (task.project and task.project.is_template)


def may_delete(user, task):
    return task.created_by_id == user.id or (projects.may_manage(user, task.project) if task.project else user.is_admin)


def readers(task):
    """Active people who can open the task, and so can be called into its comments."""
    people = {person.id: person for person in (task.project.members if task.project else (task.created_by, task.assignee)) if person and person.active}
    people |= {person.id: person for person in User.query.filter(User.active, User.is_admin)}
    return sorted(people.values(), key=lambda person: search_key(person.name))


# ── Lists ──

def query(user, person_id=None, project_id=None, priority="", states=None):
    """Tasks that match every filter given: the closest date first, then the most urgent."""
    found = visible(user).options(db.joinedload(Task.project), db.joinedload(Task.assignee)) \
        .filter(~Task.project.has(Project.status == Project.TEMPLATE))
    if person_id:
        found = found.filter(Task.assignee_id == person_id)
    if project_id:
        found = found.filter(Task.project_id == project_id)
    if priority:
        found = found.filter(Task.priority == priority)
    return found.filter(Task.status.in_(states or Task.OPEN_STATES)).order_by(*ORDER)


ORDER = (Task.due_on.is_(None), Task.due_on, URGENCY, Task.id)


def with_counts(tasks):
    """Add the numbers shown on task cards without loading comments or checklist text."""
    if not tasks:
        return tasks
    ids = [task.id for task in tasks]
    comments = dict(db.session.query(TaskComment.task_id, db.func.count(TaskComment.id)).filter(
        TaskComment.task_id.in_(ids)).group_by(TaskComment.task_id).all())
    done = db.func.sum(db.case((ChecklistItem.done, 1), else_=0))
    checks = {task_id: (n, total) for task_id, n, total in db.session.query(ChecklistItem.task_id, done, db.func.count(ChecklistItem.id)).filter(
        ChecklistItem.task_id.in_(ids)).group_by(ChecklistItem.task_id)}
    for task in tasks:
        task.comment_count = comments.get(task.id, 0)
        task.checks_done, task.check_count = checks.get(task.id, (0, 0))
    return tasks


def due(user, day, days=7):
    """This person's tasks that are late, under way or due in the coming days, for the home page."""
    found = query(user, person_id=user.id).filter(db.or_(Task.due_on <= day + timedelta(days=days), Task.status == Task.DOING))
    return with_counts(found.limit(6).all())


def columns(user, project, person_id, day, recent):
    """The board of a project: (status, label, tasks). Finished tasks leave it after some days."""
    since = local_to_utc(datetime.combine(day - timedelta(days=recent), time.min), fold=0)
    found = Task.query.filter(Task.project_id == project.id, db.or_(Task.done_at.is_(None), Task.done_at >= since)) \
        .options(db.joinedload(Task.assignee))
    if person_id:
        found = found.filter(Task.assignee_id == person_id)
    tasks = with_counts(found.order_by(*ORDER).all())
    done = sorted((task for task in tasks if not task.is_open), key=lambda task: task.done_at, reverse=True)
    return [(status, label, done if status == Task.DONE else [task for task in tasks if task.status == status]) for status, label in Task.STATES.items()]


def groups(tasks, day):
    """Tasks by how soon they are due, in the order they should be looked at."""
    week = day + timedelta(days=6 - day.weekday())
    late, now, soon, later, never = GROUPS
    found = {name: [] for name in GROUPS}
    for task in tasks:
        found[never if task.due_on is None else late if task.due_on < day else now if task.due_on == day else soon if task.due_on <= week else later].append(task)
    return [(name, items) for name, items in found.items() if items]


# ── Status and repetition ──

def next_date(task, day):
    """The first date of the repetition after both the current date and today, or None past year 9998."""
    after, due_on = max(task.due_on, day), task.due_on
    limit = date(9998, 12, 31)
    try:
        if task.repeats == "diaria":
            due_on = after + timedelta(1)
            while due_on <= limit and not is_working_day(due_on):
                due_on += timedelta(1)
        elif task.repeats in DAYS:
            step = DAYS[task.repeats]
            due_on = due_on + timedelta(days=step * ((after - due_on).days // step + 1))
        else:
            turns = 1
            while add_months(due_on, turns * MONTHS[task.repeats], task.repeat_day) <= after:
                turns += 1
            due_on = add_months(due_on, turns * MONTHS[task.repeats], task.repeat_day)
    except (OverflowError, ValueError):
        return None
    return due_on if due_on <= limit else None


def move(task, status, day):
    """Change the status. Finishing a repeating task creates the next one, which carries the repetition on, so
    opening the finished one again never creates it twice. Returns the new task, if any."""
    follows = None
    if status == Task.DONE and task.is_open and task.repeats and not (task.project and task.project.is_template):
        next_due = next_date(task, day)
        if next_due is not None:
            follows = Task(project_id=task.project_id, title=task.title, description=task.description, priority=task.priority, due_on=next_due,
                           assignee_id=task.assignee_id if task.assignee and task.assignee.active else None, estimate_hours=task.estimate_hours, repeats=task.repeats,
                           repeat_day=task.repeat_day, created_by_id=task.created_by_id, checklist=[ChecklistItem(title=item.title) for item in task.checklist])
            db.session.add(follows)
            db.session.flush()
            history.record("criou", follows)
        task.repeats = None
    if (status == Task.DONE) != (task.status == Task.DONE):
        task.done_at = utc_now() if status == Task.DONE else None
    history.save(task, status=status)
    if status == Task.DONE:
        notices.settle(f"task:{task.id}", f"task-due:{task.id}")
    return follows


def handed(task, author):
    """Tell the person who now has to do it, unless they took it themselves. It no longer waits for anyone else."""
    notices.settle(f"task:{task.id}", f"task-due:{task.id}")
    if task.is_open and task.assignee and task.assignee_id != author.id and not (task.project and task.project.is_template):
        notices.tell([task.assignee], Notification.TASK, f"task:{task.id}", "{name} deu-lhe uma tarefa: {title}", "todo.show", {"task_id": task.id}, name=author.name, title=task.title)


def prune_notices(task):
    """Drop notifications for people who can no longer open this task, or everyone if it moved into a template."""
    keys = (f"task:{task.id}", f"task-due:{task.id}", f"mention:{task.id}")
    if task.project and task.project.is_template:
        notices.forget(*keys)
        return
    holders = User.query.filter(User.id.in_(db.select(Notification.user_id).where(notices._about(keys)).distinct())).all()
    gone = [person.id for person in holders if not sees(person, task)]
    if gone:
        notices.forget(*keys, user_ids=gone)


# ── Comments ──

def mentioned(body, people):
    """People called with @ and their full name, or their first name when only one person has it."""
    text, found = search_key(body), []
    first = [search_key(person.name).split(" ")[0] for person in people]
    for person, short in zip(people, first):
        names = [search_key(person.name), *([short] if first.count(short) == 1 else [])]
        if any(re.search(r"(?<!\w)@" + re.escape(name) + r"(?!\w)", text) for name in names):
            found.append(person)
    return found


def comment(task, body, author):
    """Add a comment and call the people it mentions."""
    called = [] if task.project and task.project.is_template else [person for person in mentioned(body, readers(task)) if person.id != author.id]
    item = TaskComment(task=task, author_id=author.id, body=body, mentions=[TaskMention(user_id=person.id) for person in called])
    db.session.add(item)
    db.session.flush()
    notices.tell(called, Notification.MENTION, f"mention:{task.id}:{item.id}", "{name} chamou por si em «{title}»", "todo.show", {"task_id": task.id, "_anchor": "comentarios"}, name=author.name, title=task.title)
    return item


def unseen(user):
    """Comments that call this person and that they have not opened yet."""
    found = TaskMention.query.filter_by(user_id=user.id, seen_at=None).join(TaskComment).options(
        db.contains_eager(TaskMention.comment).joinedload(TaskComment.author),
        db.contains_eager(TaskMention.comment).joinedload(TaskComment.task).joinedload(Task.project).selectinload(Project.members),
    ).order_by(TaskComment.id.desc())
    return [item.comment for item in found if trackable(user, item.comment.task)]


def mark_seen(user, task):
    comments = db.select(TaskComment.id).where(TaskComment.task_id == task.id)
    changed = db.session.execute(db.update(TaskMention).where(TaskMention.user_id == user.id, TaskMention.seen_at.is_(None), TaskMention.comment_id.in_(comments))
                                 .values(seen_at=utc_now()).execution_options(synchronize_session=False))
    if changed.rowcount:
        notices.settle(f"mention:{task.id}", user_ids=[user.id])
        db.session.commit()
    return bool(changed.rowcount)


# ── Time ──

def add_time(user_id, task, day, hours):
    """Add hours to the work log: one record per task and day, so stopping and starting does not fill it with lines."""
    entry = TaskEntry.query.filter_by(user_id=user_id, task_id=task.id, date=day).order_by(TaskEntry.id.desc()).first()
    if entry is None:
        entry = TaskEntry(user_id=user_id, task=task, project_id=task.project_id, date=day, title=task.title, hours=0)
        db.session.add(entry)
    total = entry.hours + hours
    entry.hours = min(total, 24)
    return entry, total > 24


def running(user):
    timer = db.session.get(Timer, user.id, options=(db.joinedload(Timer.task).joinedload(Task.project),))
    if timer is not None:
        timer.visible = trackable(user, timer.task)
    return timer


def stop(user):
    """Return the record, elapsed hours and whether the daily entry reached its limit before the timer stopped."""
    lock_users(user.id)
    timer = db.session.get(Timer, user.id, populate_existing=True, options=(db.joinedload(Timer.task).joinedload(Task.project),))
    if timer is None:
        raise TimerError("O temporizador já estava parado.")
    minutes = round((utc_now() - timer.started_at).total_seconds() / 60)
    entry, hours, capped = None, minutes / 60, False
    if minutes > 0:
        day = to_local(timer.started_at).date()
        if trackable(user, timer.task):
            entry, capped = add_time(user.id, timer.task, day, hours)
        else:
            capped = hours > 24
            entry = TaskEntry(user_id=user.id, date=day, title=_("Tempo registado"), hours=min(hours, 24))
            db.session.add(entry)
    db.session.delete(timer)
    db.session.flush()
    return entry, hours, capped


def start(user, task, day):
    """Start counting time on a task, after stopping any other."""
    lock_users(user.id)
    stopped = stop(user) if db.session.get(Timer, user.id, populate_existing=True) else None
    db.session.add(Timer(user_id=user.id, task_id=task.id))
    if task.status == Task.TODO:
        move(task, Task.DOING, day)
    return stopped
