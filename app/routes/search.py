"""Search everything this person may open."""
from flask import Blueprint, render_template, request
from flask_login import current_user, login_required

from .. import navigation
from ..services import search

bp = Blueprint("search", __name__, url_prefix="/pesquisar")


@bp.route("/")
@login_required
def index():
    text = request.args.get("q", "").strip()[:200]
    groups = search.find(current_user, text, navigation.pages())
    return render_template("search/index.html", text=text, groups=groups, shortest=search.SHORTEST)
