"""Who works on which project, how far it is, what it cost and how busy everyone is."""
from datetime import date, timedelta
from types import SimpleNamespace

from flask_login import current_user

from .. import db, history
from ..holidays import holidays, is_working_day
from ..models import (Budget, ChecklistItem, Expense, LeaveRequest, Milestone, Project, ProjectMember, RecordChange, RecurringCost, Task, TaskEntry, User)
from . import expenses, notices

# How many weeks the workload page looks ahead.
WEEKS = 6


# ── Access ──

def visible(user):
    """Projects this person may open."""
    return Project.query if user.is_admin else Project.query.filter(Project.members.any(User.id == user.id))


def sees(user, project):
    return user.is_admin or any(member.id == user.id for member in project.members)


def may_manage(user, project):
    """Change the plan, the people and the milestones."""
    return user.is_admin or project.lead_id == user.id


def sees_value(user):
    return user.can("financas") or user.can("comercial")


def choices(*current, finance=False):
    """Projects offered in a form, keeping those already chosen. Finance also sorts the costs of projects
    that other people work on or that have ended."""
    everything = finance and current_user.can("financas")
    states = [*Project.OPEN_STATES, *([Project.CLOSED] if everything else [])]
    offered = (Project.query if everything else visible(current_user)).filter(Project.status.in_(states)).order_by(Project.name_key, Project.id).all()
    return offered + [item for item in current if item is not None and item not in offered]


# ── Numbers ──

def progress():
    """{project: (finished tasks, all tasks)}"""
    done = db.func.sum(db.case((Task.status == Task.DONE, 1), else_=0))
    found = db.session.query(Task.project_id, done, db.func.count(Task.id)).filter(Task.project_id.is_not(None)).group_by(Task.project_id)
    return {project_id: (int(finished), total) for project_id, finished, total in found}


def hours():
    """{project: hours worked}"""
    return dict(db.session.query(TaskEntry.project_id, db.func.sum(TaskEntry.hours)).filter(TaskEntry.project_id.is_not(None)).group_by(TaskEntry.project_id).all())


def hours_by_person(project):
    total = db.func.sum(TaskEntry.hours)
    return db.session.query(User, total).join(TaskEntry, TaskEntry.user_id == User.id).filter(TaskEntry.project_id == project.id) \
        .group_by(User.id).order_by(total.desc(), User.name).all()


def level(used, limit):
    """How close a total is to its limit."""
    if not limit:
        return ""
    return "over" if used > limit else "near" if 100 * used >= expenses.NEAR * limit else ""


def results(chosen):
    """What each project took and gave, without VAT and without putting a price on people's time."""
    worked = hours()
    net = db.func.sum(Expense.total_cents - Expense.vat_cents)
    spent = {project_id: int(cents) for project_id, cents in db.session.query(Expense.project_id, net).filter(
        Expense.project_id.is_not(None), Expense.status == Expense.APPROVED).group_by(Expense.project_id)}
    rows = []
    for project in chosen:
        used, cost = worked.get(project.id, 0), spent.get(project.id, 0)
        left = None if project.value_cents is None else project.value_cents - cost
        rows.append(SimpleNamespace(project=project, hours=used, level=level(used, project.budget_hours), spent=cost, left=left,
                                    per_hour=round(left / used) if left is not None and used >= 1 else None))
    return rows


# ── Changes ──

def forget_notices(project, user_ids=None):
    """Remove task, mention and milestone notices for a project, for everyone or only for people who left it."""
    if not project.id:
        return
    if user_ids is not None:
        user_ids = [uid for uid, in db.session.query(User.id).filter(User.id.in_(user_ids), User.is_admin.is_(False))]
        if not user_ids:
            return
    task_ids = [tid for tid, in db.session.query(Task.id).filter_by(project_id=project.id)]
    milestone_ids = [mid for mid, in db.session.query(Milestone.id).filter_by(project_id=project.id)]
    keys = [key for tid in task_ids for key in (f"task:{tid}", f"task-due:{tid}", f"mention:{tid}")] + [f"milestone:{mid}" for mid in milestone_ids]
    notices.forget(*keys, user_ids=user_ids)


def set_members(project, people):
    """Replace the people of a project. Returns {field: [before, after]} and how many tasks lost their person."""
    before, after = (", ".join(sorted(person.name for person in group)) for group in (project.members, people))
    if {member.id for member in project.members} == {person.id for person in people}:
        return {}, 0
    gone = {member.id for member in project.members} - {person.id for person in people}
    project.members = people
    history.touch(project)
    freed = 0
    if gone and project.id:
        for task in Task.query.filter(Task.project_id == project.id, Task.assignee_id.in_(gone), Task.status != Task.DONE).order_by(Task.id):
            history.save(task, assignee=None)
            freed += 1
        forget_notices(project, gone)
    return {"members": [before, after]}, freed


def _next_working_day(day):
    while not is_working_day(day):
        day += timedelta(1)
    return day


def copy_plan(source, project, author):
    """Copy tasks, checklists and milestones to a new project. Dates move with the start of the project."""
    tasks = Task.query.filter_by(project_id=source.id).order_by(Task.id).all()
    dates = [task.due_on for task in tasks if task.due_on] + [item.due_on for item in source.milestones]
    begins = source.starts_on or min(dates, default=None)
    shift = project.starts_on - begins if project.starts_on and begins else timedelta(0)

    def moved(day):
        if not day or not shift:
            return day
        try:
            target = day + shift
        except OverflowError:
            target = date(9998, 12, 31) if shift > timedelta(0) else date(1900, 1, 1)
        if target < date(1900, 1, 1):
            target = date(1900, 1, 1)
        elif target > date(9998, 12, 31):
            target = date(9998, 12, 31)
        return min(_next_working_day(target), date(9998, 12, 31))

    milestones = {}
    for item in source.milestones:
        milestones[item.id] = Milestone(project=project, title=item.title, due_on=moved(item.due_on))
        db.session.add(milestones[item.id])
    members = {member.id for member in project.members}
    for task in tasks:
        if task.repeat_day and not task.repeats:
            continue  # An earlier turn of a repeating task.
        due_on = moved(task.due_on)
        copy = Task(project=project, milestone=milestones.get(task.milestone_id), title=task.title, description=task.description, priority=task.priority,
                    assignee_id=task.assignee_id if task.assignee_id in members else None, due_on=due_on, estimate_hours=task.estimate_hours, repeats=task.repeats,
                    repeat_day=due_on.day if task.repeats else None, created_by_id=author.id,
                    checklist=[ChecklistItem(title=item.title) for item in task.checklist])
        db.session.add(copy)


def in_use(project):
    """Whether anything belongs to the project, so it cannot simply be deleted."""
    return any(db.session.query(model.id).filter(model.project_id == project.id).first() for model in (Task, TaskEntry, Milestone, Expense, RecurringCost, Budget))


def merge(keep, other):
    """Move everything from one project to the one that stays, which only gains missing details."""
    changes = {"merged": ["", other.name]}
    names = ("organisation", "lead", "budget_hours", "value_cents", "description", *(() if keep.starts_on or keep.ends_on else ("starts_on", "ends_on")))
    changes |= history.change(keep, **{name: getattr(other, name) for name in names if getattr(keep, name) in (None, "") and getattr(other, name) not in (None, "")})
    members, _freed = set_members(keep, sorted({*keep.members, *other.members}, key=lambda person: person.name))
    other_milestones = [mid for mid, in db.session.query(Milestone.id).filter_by(project_id=other.id)]
    keep_lead_id = keep.lead.id if keep.lead else keep.lead_id
    if other.lead_id and other.lead_id != keep_lead_id and other_milestones:
        notices.forget(*(f"milestone:{mid}" for mid in other_milestones), user_ids=[other.lead_id])
    for model in (Task, Milestone, TaskEntry, Expense, RecurringCost, Budget):
        db.session.execute(db.update(model).where(model.project_id == other.id).values(project_id=keep.id).execution_options(synchronize_session=False))
    if keep.is_template:
        forget_notices(keep)
    elif keep.status == Project.CLOSED and other_milestones:
        notices.settle(*(f"milestone:{mid}" for mid in other_milestones))
    db.session.execute(db.update(RecordChange).where(RecordChange.kind == "project", RecordChange.record_id == other.id).values(record_id=keep.id)
                       .execution_options(synchronize_session=False))
    db.session.execute(db.delete(ProjectMember).where(ProjectMember.project_id == other.id).execution_options(synchronize_session=False))
    history.record("uniu", keep, changes | members)
    db.session.flush()
    db.session.execute(db.delete(Project).where(Project.id == other.id).execution_options(synchronize_session=False))
    db.session.expire_all()


# ── Timeline ──

def timeline(chosen, day):
    """Projects with dates as bars over the months they cover, at most two years. Positions are percentages."""
    dated = []
    for project in chosen:
        marks = [item.due_on for item in project.milestones]
        begins = min(filter(None, (project.starts_on, *marks)), default=project.ends_on)
        ends = max(filter(None, (project.ends_on, *marks)), default=None)
        if begins:
            dated.append((project, begins, ends or max(begins, day)))
    if not dated:
        return None
    first = max(min([day, *(item[1] for item in dated)]), day - timedelta(days=365)).replace(day=1)
    last = min(max([day, *(item[2] for item in dated)]), day + timedelta(days=365))
    months, month = [], first
    while month <= last:
        months.append(month)
        month = (month + timedelta(days=32)).replace(day=1)
    span = (month - first).days

    def place(moment):
        return round(100 * min(max((moment - first).days, 0), span) / span, 2)

    step = -(-len(months) // 6)
    rows = [SimpleNamespace(project=project, left=place(begins), width=max(place(ends + timedelta(1)) - place(begins), 1), begins=begins, ends=ends,
                            marks=[(item, place(item.due_on)) for item in project.milestones if first <= item.due_on < month])
            for project, begins, ends in sorted(dated, key=lambda item: (item[1], item[0].name_key))]
    return SimpleNamespace(rows=rows, today=place(day), months=[(month, place(month)) for month in months[::step]])


# ── Workload ──

def planned_for(user):
    """People whose hours this person may see: everyone for administrators, otherwise their own and those of the projects they lead."""
    found = User.query.filter(User.active)
    if not user.is_admin:
        led = db.session.query(ProjectMember.user_id).join(Project, Project.id == ProjectMember.project_id).filter(Project.lead_id == user.id)
        found = found.filter(db.or_(User.id == user.id, User.id.in_(led)))
    return found.order_by(User.name).all()


def _free_days(person, absences, day, until):
    """{day: hours} this person works, from today. A half day away leaves half the hours."""
    weekdays, free = {int(value) for value in person.working_weekdays.split(",")}, {}
    while day <= until:
        away = sum(.5 if item.half else 1 for item in absences if item.overlaps(day, day))
        if day.weekday() in weekdays and day not in holidays(day.year) and away < 1:
            free[day] = person.daily_minutes / 60 * (1 - away)
        day += timedelta(1)
    return free


def workload(people, day):
    """Hours still to do per person and week. Spread the remaining estimate in proportion to the hours available
    through the due date. Work with no time left counts today."""
    monday = day - timedelta(days=day.weekday())
    weeks = [monday + timedelta(weeks=index) for index in range(WEEKS)]
    end, horizon = weeks[-1] + timedelta(days=6), day + timedelta(days=366)
    ids = [person.id for person in people]
    tasks, absences = {}, {}
    for task in Task.query.outerjoin(Project).filter(Task.assignee_id.in_(ids), Task.status != Task.DONE,
                                                     db.or_(Task.project_id.is_(None), Project.status.in_(Project.OPEN_STATES))):
        tasks.setdefault(task.assignee_id, []).append(task)
    for item in LeaveRequest.query.filter(LeaveRequest.user_id.in_(ids), LeaveRequest.status == LeaveRequest.APPROVED, LeaveRequest.end_date >= day,
                                          LeaveRequest.kind != LeaveRequest.REMOTE):
        absences.setdefault(item.user_id, []).append(item)
    task_ids = [task.id for items in tasks.values() for task in items]
    worked = dict(db.session.query(TaskEntry.task_id, db.func.sum(TaskEntry.hours)).filter(
        TaskEntry.task_id.in_(task_ids)).group_by(TaskEntry.task_id).all()) if task_ids else {}
    rows = []
    for person in people:
        mine = tasks.get(person.id, [])
        until = min(max([end, *(task.due_on for task in mine if task.due_on)]), horizon)
        free = _free_days(person, absences.get(person.id, []), day, until)
        planned, undated = dict.fromkeys(weeks, 0), 0
        for task in mine:
            left = max((task.estimate_hours or 0) - worked.get(task.id, 0), 0)
            if task.due_on is None:
                undated += left
                continue
            days = [item for item in free if item <= task.due_on]
            available = sum(free[item] for item in days)
            if not available:
                planned[monday] += left
                continue
            for item in days:
                week = item - timedelta(days=item.weekday())
                if week in planned:
                    planned[week] += left * free[item] / available
        cells = []
        for week in weeks:
            capacity = sum(hours for item, hours in free.items() if week <= item < week + timedelta(7))
            cells.append(SimpleNamespace(week=week, hours=planned[week], capacity=capacity, percent=min(100, round(100 * planned[week] / capacity)) if capacity else 100 if planned[week] else 0,
                                         level="over" if planned[week] > capacity + .01 else ""))
        rows.append(SimpleNamespace(person=person, cells=cells, undated=undated, tasks=len(mine), without=sum(task.estimate_hours is None for task in mine)))
    return weeks, rows

