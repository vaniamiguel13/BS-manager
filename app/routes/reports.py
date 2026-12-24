"""What administrators read to run the company: the week in numbers and everything that changed."""
from datetime import timedelta

from flask import Blueprint, abort, render_template, request
from flask_login import current_user, login_required

from .. import db
from ..models import User
from ..services import trail, weekly
from ..utils import admin_required, parse_date, today

bp = Blueprint("reports", __name__, url_prefix="/gestao")

PAGE = 50


@bp.route("/semana")
@login_required
@admin_required
def week():
    """The last whole week unless another is asked for."""
    now = today()
    current = now - timedelta(days=now.weekday())
    day = parse_date(request.args.get("semana"), current - weekly.WEEK)
    if not 1901 <= day.year <= 9998:
        abort(400)
    monday = min(day - timedelta(days=day.weekday()), current)
    return render_template("reports/week.html", monday=monday, sunday=monday + timedelta(days=6), previous=monday - weekly.WEEK, following=monday + weekly.WEEK, current=current, day=now, ahead=now + weekly.AHEAD,
                           report=weekly.report(monday, current_user, now))


@bp.route("/historico")
@login_required
@admin_required
def changes():
    group = request.args.get("area", "")
    group = group if group in trail.GROUPS else ""
    actor_id = request.args.get("pessoa", type=int)
    first, last = (parse_date(request.args.get(name)) for name in ("de", "ate"))
    if any(day and not 1901 <= day.year <= 9998 for day in (first, last)):
        abort(400)
    page = db.paginate(trail.find(group, actor_id, first, last), per_page=PAGE, error_out=False)
    return render_template("reports/changes.html", page=page, rows=trail.describe(page.items), group=group, actor_id=actor_id, first=first, last=last,
                           groups={name: label for name, (label, _kinds) in trail.GROUPS.items()}, people=User.query.order_by(User.active.desc(), User.name).all())
