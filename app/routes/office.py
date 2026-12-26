"""Who goes to the office on each day. Everybody else works remotely or is away."""
from datetime import timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db
from ..holidays import holidays
from ..i18n import flash, local_target
from ..services import office
from ..utils import parse_date, today

bp = Blueprint("office", __name__, url_prefix="/escritorio")

# How far ahead someone may say that they go.
AHEAD = timedelta(days=365)


@bp.route("/")
@login_required
def index():
    now = today()
    day = parse_date(request.args.get("semana"), now)
    if not 1900 <= day.year <= 9998:
        abort(400)
    monday = day - timedelta(days=day.weekday())
    present, absent = office.schedule(monday, monday + timedelta(days=6))
    # Weekends only take room when someone goes.
    days = [(on, people, holidays(on.year).get(on), current_user in people, current_user.id in absent[on])
            for on, people in present.items() if on.weekday() < 5 or people]
    weekend = [on for on, people in present.items() if on.weekday() >= 5 and not people and now <= on <= now + AHEAD and current_user.id not in absent[on]]
    return render_template("office/index.html", days=days, weekend=weekend, monday=monday, previous=monday - timedelta(days=7), following=monday + timedelta(days=7), last=now + AHEAD, one_day=timedelta(days=1),
                           usual=current_user.office_weekdays.split(","))


@bp.route("/dia", methods=["POST"])
@login_required
def mark():
    day = parse_date(request.form.get("day"))
    if day is None or not today() <= day <= today() + AHEAD or request.form.get("going") not in ("0", "1"):
        abort(400)
    going = request.form["going"] == "1"
    marked = office.mark(current_user._get_current_object(), day, going)
    db.session.commit()
    if marked:
        flash("Marcado: vai ao escritório." if going else "Marcado: não vai ao escritório.", "success")
    else:
        flash("Não foi possível marcar a ida ao escritório durante uma ausência aprovada.", "info")
    return redirect(local_target(request.form.get("next"), url_for("office.index", semana=day.isoformat())))


@bp.route("/habituais", methods=["POST"])
@login_required
def usual():
    chosen = request.form.getlist("weekdays")
    if any(day not in "0123456" or len(day) != 1 for day in chosen):
        abort(400)
    office.set_usual(current_user._get_current_object(), chosen)
    db.session.commit()
    flash("Dias habituais guardados.", "success")
    return redirect(url_for("office.index"))
