"""What each person was told, and which kinds they want."""
from itertools import groupby

from flask import Blueprint, g, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db
from ..attendance_time import to_local
from ..forms import Form
from ..i18n import flash, gettext as _
from ..models import Notification, Preference
from ..services import coming, notices
from ..services.attendance import lock_users
from ..utils import today
from .customers import submitted

bp = Blueprint("notices", __name__, url_prefix="/notificacoes")

PAGE = 50


@bp.before_app_request
def look():
    """Before a page is built: today's dates, what this page is about, and how many are left to read."""
    if request.method != "GET" or not current_user.is_authenticated or request.endpoint in (None, "static"):
        return
    coming.look(current_user, today())
    g.unread = notices.visit(current_user, request.endpoint, request.full_path.rstrip("?"))


@bp.app_context_processor
def count():
    return {"unread_notices": g.get("unread", 0)}


@bp.route("/")
@login_required
def index():
    page = notices.recent(current_user).paginate(per_page=PAGE, error_out=False)
    rows = [{"item": item, "text": notices.sentence(item), "url": notices.address(item), "at": to_local(item.created_at)} for item in page.items]
    days = [(day, list(found)) for day, found in groupby(rows, key=lambda row: row["at"].date())]
    return render_template("notices/index.html", page=page, days=days, kinds=Notification.KINDS)


@bp.route("/lidas", methods=["POST"])
@login_required
def read_all():
    notices.read_all(current_user)
    db.session.commit()
    return redirect(url_for("notices.index"))


@bp.route("/escolher", methods=["GET", "POST"])
@login_required
def choose():
    """Which kinds this person wants. Turning one off changes nothing on the pages themselves."""
    if request.method == "POST":
        lock_users(current_user.id)
    quiet = notices.chosen(current_user.id, Preference.QUIET)
    form = Form({kind: kind not in quiet for kind in Notification.KINDS}, submitted())
    if form.submitted is not None:
        notices.choose(current_user, Preference.QUIET, [kind for kind in Notification.KINDS if not form.checked(kind)])
        db.session.commit()
        flash("Escolha guardada.", "success")
        return redirect(url_for("notices.index"))
    return render_template("form.html", form=form, part="notices/_choose.html", heading=_("Escolher notificações"), back=url_for("notices.index"), kinds=Notification.KINDS)
