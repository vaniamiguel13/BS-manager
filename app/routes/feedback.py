from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm.exc import StaleDataError

from .. import db
from ..attendance_time import utc_now
from ..i18n import flash, gettext as _, language_return_url, local_target
from ..models import Feedback, Notification, User
from ..services import notices
from ..utils import admin_required
from . import releases

bp = Blueprint("feedback", __name__, url_prefix="/comentarios")


def current_page():
    """The address of the page being shown, also when it does not exist."""
    if request.url_rule is None:
        return request.path
    return language_return_url()


@bp.app_context_processor
def feedback_page():
    return {"feedback_page": current_page, "feedback_kinds": Feedback.KINDS}


@bp.route("/")
@login_required
def index():
    query = Feedback.query if current_user.is_admin else Feedback.query.filter_by(user_id=current_user.id)
    status = request.args.get("estado", "")
    if status not in Feedback.STATUSES and status != "todos":
        status = ""
    shown = query
    if status in Feedback.STATUSES:
        shown = query.filter_by(status=status)
    elif not status and current_user.is_admin:
        shown = query.filter(Feedback.status.in_(Feedback.OPEN))
    return render_template("feedback/index.html", items=shown.options(db.joinedload(Feedback.user), db.joinedload(Feedback.reviewer)).order_by(Feedback.created_at.desc(), Feedback.id.desc()).all(),
                           status=status, statuses=Feedback.STATUSES, any_items=query.first() is not None)


@bp.route("/novo", methods=["GET", "POST"])
@login_required
def new():
    if request.method == "GET":
        title = releases.title_of(request.args.get("sobre"))
        return render_template("feedback/new.html", page=local_target(request.args.get("pagina"), "/"), about=f"{_(title)}: " if title else "")
    page = local_target(request.form.get("pagina"), "/")[:500]
    kind, body = request.form.get("kind"), request.form.get("body", "").strip()
    from_dialog = request.accept_mimetypes.best == "application/json"
    if kind not in Feedback.KINDS or not body or len(body) > 2000:
        error = "Escolha o tipo e escreva o comentário (até 2000 caracteres)."
        if from_dialog:
            return jsonify(error=_(error)), 400
        flash(error, "error")
        return render_template("feedback/new.html", page=page), 400
    item = Feedback(user_id=current_user.id, kind=kind, body=body, page=page, browser=request.headers.get("User-Agent", "")[:255])
    db.session.add(item)
    db.session.flush()
    notices.tell(notices.administrators(current_user), Notification.DECIDE, f"feedback:{item.id}", "{name} enviou um comentário sobre a aplicação", "feedback.index", name=current_user.name)
    db.session.commit()
    if from_dialog:
        return jsonify(status="ok"), 201
    flash("Comentário enviado. Obrigado.", "success")
    return redirect(page)


@bp.route("/<int:feedback_id>/rever", methods=["POST"])
@login_required
@admin_required
def review(feedback_id):
    item = db.session.get(Feedback, feedback_id, with_for_update=True, populate_existing=True) or abort(404)
    status, reply = request.form.get("status"), request.form.get("reply", "").strip()
    if status not in Feedback.STATUSES or len(reply) > 1000:
        abort(400)
    if request.form.get("version", type=int) != item.version:
        abort(409)
    item.status, item.reply = status, reply
    item.reviewer_id, item.reviewed_at = current_user.id, utc_now()
    notices.settle(f"feedback:{item.id}")
    if item.user_id != current_user.id:
        notices.tell([db.session.get(User, item.user_id)], Notification.DECISION, f"feedback-answer:{item.id}", "O seu comentário sobre a aplicação teve resposta", "feedback.index")
    try:
        db.session.commit()
    except StaleDataError:  # Another administrator saved between the check and this commit.
        db.session.rollback()
        abort(409)
    flash("Comentário atualizado.", "success")
    return redirect(local_target(request.form.get("next"), url_for("feedback.index")))
