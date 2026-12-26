from datetime import datetime, time, timedelta

from flask import Blueprint, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db
from ..forms import Form
from ..i18n import flash, gettext as _
from ..models import EventGuest, LeaveRequest, Preference, Task, TaskEntry, User
from ..services import attendance, attendance_requests, customers, events as team_events, finance, hours, leave, notices, office, people, projects, subscriptions, todo
from ..utils import WEEKDAYS, today
from .attendance import slices_between
from .customers import submitted

bp = Blueprint("dashboard", __name__)

# Cards that may be hidden: their name and the area they belong to. The clock, announcements and anything that waits
# for an answer always stay.
CARDS = {
    "resumo": ("Horas, férias e pedidos", None), "trabalho": ("Trabalho de hoje", None), "documentos": ("Documentos e certificados", None),
    "tarefas": ("As minhas tarefas", None), "comentarios": ("Comentários para si", None),
    "passos": ("Os meus próximos passos", "comercial"), "ficheiros": ("Documentos a expirar", "comercial"), "renovacoes": ("Renovações e testes a decidir", "comercial"),
    "financas": ("Finanças a tratar", "financas"), "pessoas": ("Pessoas a tratar", "pessoas"),
    "eventos": ("Eventos nos próximos 7 dias", None), "semana": ("Horas por dia", None), "equipa": ("Equipa nos próximos 30 dias", None),
}


def cards():
    """The cards this person may have, by what they are allowed to open."""
    return {name: label for name, (label, area) in CARDS.items() if area is None or current_user.can(area)}


@bp.route("/inicio/cartoes", methods=["GET", "POST"])
@login_required
def choose():
    if request.method == "POST":
        attendance.lock_users(current_user.id)
    hidden = notices.chosen(current_user.id, Preference.HIDDEN)
    offered = cards()
    form = Form({name: name not in hidden for name in offered}, submitted())
    if form.submitted is not None:
        # A card of an area the person cannot open now stays as it was.
        notices.choose(current_user, Preference.HIDDEN, [name for name in CARDS if (not form.checked(name) if name in offered else name in hidden)])
        db.session.commit()
        flash("Escolha guardada.", "success")
        return redirect(url_for("dashboard.index"))
    return render_template("form.html", form=form, part="dashboard/_choose.html", heading=_("Escolher cartões"), back=url_for("dashboard.index"), cards=offered)


@bp.route("/")
@login_required
def index():
    d = today()
    day_start = datetime.combine(d, time.min)
    week_start = day_start - timedelta(days=d.weekday())
    hidden = notices.chosen(current_user.id, Preference.HIDDEN)
    show = {name: name not in hidden for name in cards()}
    # Run bring_up_to_date() inside finance.attention() before loading dashboard ORM rows,
    # so any commit does not expire objects right before rendering the template.
    money = finance.attention(current_user, d) if show.get("financas") else []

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
    ) if show["equipa"] else []
    out_today = [item for item in upcoming if item.start_date <= d and not item.is_remote]
    absent = office.absent_all_day(out_today)
    away_halves = {(item.user_id, item.half) for item in out_today if item.half}
    decides = show["resumo"] and (current_user.is_admin or bool(people.team(current_user)))
    pending_leave = sum(leave.may_decide(current_user, item) for item in leave.waiting(current_user)) if decides else 0
    pending_corrections = len(attendance_requests.waiting(current_user)) if decides else 0
    entries = TaskEntry.query.filter_by(user_id=current_user.id, date=d)
    today_tasks = entries.options(db.joinedload(TaskEntry.project)).all() if show["trabalho"] else []
    entry_count = entries.count() if show["resumo"] and not decides and not show["trabalho"] else len(today_tasks)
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

    return render_template(
        "dashboard.html",
        show=show,
        open_session=current_user.open_session(),
        today_sessions=[row for row in week_rows if row.day == d],
        worked_today=per_day.get(d, timedelta()),
        worked_week=sum(per_day.values(), timedelta()),
        week=week,
        day=d,
        balance=current_user.vacation_balance(d.year) if show["resumo"] else None,
        out_today=out_today,
        remote_today=[item for item in upcoming if item.start_date <= d and item.is_remote
                      and item.user_id not in absent and (item.user_id, item.half) not in away_halves],
        out_soon=[item for item in upcoming if item.start_date > d and not item.is_remote],
        decides=decides,
        pending_leave=pending_leave,
        pending_corrections=pending_corrections,
        today_tasks=today_tasks,
        entry_count=entry_count,
        events=team_events.between(d, d + timedelta(days=7)) if show["eventos"] else [],
        invitations=team_events.invitations(current_user, d),
        replies=EventGuest.REPLIES,
        on_break=attendance.on_break(current_user),
        month_to_confirm=hours.to_confirm(current_user),
        month_balance=hours.total(hours.between(current_user, month, hours.next_month(month))).balance if show["semana"] else None,
        at_office=office.present(d, d)[d] if show["equipa"] else [],
        projects=projects.choices() if show["trabalho"] else [],
        announcements=people.announcements(d),
        unread=people.unread(current_user) if show["documentos"] else [],
        expiring_training=people.expiring_training(d, current_user) if show["documentos"] else [],
        staff_alerts=people.alerts(d) if show.get("pessoas") else [],
        celebrations=people.celebrations(d, d + timedelta(days=people.CELEBRATION_DAYS)) if show["equipa"] else [],
        assigned=todo.due(current_user, d) if show["tarefas"] else [],
        mentions=todo.unseen(current_user) if show["comentarios"] else [],
        states=Task.STATES,
        priorities=Task.PRIORITIES,
        steps=customers.due_follow_ups(current_user) if show.get("passos") else [],
        expiring=customers.expiring_files(current_user) if show.get("ficheiros") else [],
        renewals=subscriptions.renewals_of(current_user, d) if show.get("renovacoes") else [],
        money=money,
        deadlines=finance.next_deadlines(d) if show.get("financas") else [],
        can_sell=current_user.can("comercial", edit=True),
    )
