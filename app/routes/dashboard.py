from datetime import datetime, time, timedelta

from flask import Blueprint, render_template
from flask_login import current_user, login_required

from .. import db
from ..models import EventGuest, LeaveRequest, Task, TaskEntry, User
from ..services import attendance, attendance_requests, customers, events as team_events, finance, hours, leave, office, people, projects, subscriptions, todo
from ..utils import WEEKDAYS, today
from .attendance import slices_between

bp = Blueprint("dashboard", __name__)


@bp.route("/")
@login_required
def index():
    d = today()
    day_start = datetime.combine(d, time.min)
    week_start = day_start - timedelta(days=d.weekday())

    upcoming = (
        LeaveRequest.query.filter(
            LeaveRequest.status == LeaveRequest.APPROVED,
            LeaveRequest.user.has(active=True),
            LeaveRequest.end_date >= d,
            LeaveRequest.start_date <= d + timedelta(days=30),
        )
        .options(db.joinedload(LeaveRequest.user).joinedload(User.record))
        .order_by(LeaveRequest.start_date)
        .all()
    )
    out_today = [item for item in upcoming if item.start_date <= d and not item.is_remote]
    absent = {item.user_id for item in out_today if not item.half}
    decides = current_user.is_admin or bool(people.team(current_user))
    pending_leave = sum(leave.may_decide(current_user, item) for item in leave.waiting(current_user)) if decides else 0
    pending_corrections = len(attendance_requests.waiting(current_user)) if decides else 0
    today_tasks = TaskEntry.query.filter_by(user_id=current_user.id, date=d).options(db.joinedload(TaskEntry.project)).all()
    week_rows = slices_between(current_user.id, week_start.date(), week_start.date() + timedelta(days=7))
    per_day = {}
    for row in week_rows:
        per_day[row.day] = per_day.get(row.day, timedelta()) + row.duration
    # Bars scale to a full working day unless a longer day was recorded.
    scale = max([timedelta(minutes=current_user.daily_minutes), *per_day.values()])
    week = [
        {"date": day, "label": WEEKDAYS[day.weekday()], "duration": per_day.get(day, timedelta()),
         "percent": round(100 * per_day.get(day, timedelta()) / scale), "is_today": day == d}
        for day in (week_start.date() + timedelta(days=i) for i in range(7))
    ]
    month = d.replace(day=1)
    sells = current_user.can("comercial")
    sees_money = current_user.can("financas")

    return render_template(
        "dashboard.html",
        open_session=current_user.open_session(),
        today_sessions=[row for row in week_rows if row.day == d],
        worked_today=per_day.get(d, timedelta()),
        worked_week=sum(per_day.values(), timedelta()),
        week=week,
        day=d,
        balance=current_user.vacation_balance(d.year),
        out_today=out_today,
        remote_today=[item for item in upcoming if item.start_date <= d and item.is_remote and item.user_id not in absent],
        out_soon=[item for item in upcoming if item.start_date > d and not item.is_remote],
        decides=decides,
        pending_leave=pending_leave,
        pending_corrections=pending_corrections,
        today_tasks=today_tasks,
        events=team_events.between(d, d + timedelta(days=7)),
        invitations=team_events.invitations(current_user, d),
        replies=EventGuest.REPLIES,
        on_break=attendance.on_break(current_user),
        month_to_confirm=hours.to_confirm(current_user),
        month_balance=hours.total(hours.between(current_user, month, hours.next_month(month))).balance,
        at_office=office.present(d, d)[d],
        projects=projects.choices(),
        announcements=people.announcements(d),
        unread=people.unread(current_user),
        expiring_training=people.expiring_training(d, current_user),
        staff_alerts=people.alerts(d) if current_user.can("pessoas") else [],
        celebrations=people.celebrations(d, d + timedelta(days=people.CELEBRATION_DAYS)),
        assigned=todo.due(current_user, d),
        mentions=todo.unseen(current_user),
        states=Task.STATES,
        priorities=Task.PRIORITIES,
        steps=customers.due_follow_ups(current_user) if sells else [],
        expiring=customers.expiring_files(current_user) if sells else [],
        renewals=subscriptions.renewals_of(current_user, d) if sells else [],
        money=finance.attention(current_user, d) if sees_money else [],
        deadlines=finance.next_deadlines(d) if sees_money else [],
        can_sell=current_user.can("comercial", edit=True),
    )
