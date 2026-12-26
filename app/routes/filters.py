"""Filters of a list that a person keeps under a name."""
from urllib.parse import parse_qsl, urlencode

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db
from ..i18n import flash
from ..models import SavedFilter
from ..services.attendance import lock_users

bp = Blueprint("filters", __name__, url_prefix="/filtros")

# Lists with more than one filter. The names are stored, so an address may change later.
PAGES = {"organizacoes": "customers.index", "oportunidades": "opportunities.index", "faturas": "invoices.index",
         "despesas": "expenses.company", "tarefas": "todo.index", "equipamento": "equipment.index"}
MOST, LONGEST = 20, 500


def _tidy(pairs):
    """The filters in use, always written in the same way and without the page number."""
    return urlencode(sorted((name, value) for name, value in pairs if value and name != "page"))


def _kept(page):
    return SavedFilter.query.filter_by(user_id=current_user.id, page=page)


def kept_filters():
    """For the toolbar of this list: its name, the filters in use and those kept before."""
    page = next((name for name, endpoint in PAGES.items() if endpoint == request.endpoint), None)
    if page is None:
        return None
    using = _tidy(request.args.items(multi=True))
    rows = [{"id": item.id, "name": item.name, "url": f"{url_for(request.endpoint)}?{item.filters}", "current": item.filters == using} for item in _kept(page).order_by(SavedFilter.name)]
    return {"page": page, "using": using, "rows": rows, "known": any(row["current"] for row in rows), "too_long": len(using) > LONGEST}


@bp.app_context_processor
def helpers():
    return {"kept_filters": kept_filters}


@bp.route("/", methods=["POST"])
@login_required
def keep():
    """Keep the filters in use. The same name again replaces what it stood for."""
    page, name = request.form.get("page"), " ".join(request.form.get("name", "").split())
    raw = request.form.get("query", "")
    if len(raw) > 2 * LONGEST:
        abort(400)
    query = _tidy(parse_qsl(raw))
    if page not in PAGES or not query or len(query) > LONGEST:
        abort(400)
    lock_users(current_user.id)
    found = _kept(page).filter_by(name=name).first()
    if not name or len(name) > 60:
        flash("Indique um nome até 60 caracteres.", "error")
    elif found is None and _kept(page).count() >= MOST:
        flash("Já guardou 20 filtros nesta página. Apague um primeiro.", "error")
    else:
        found = found or SavedFilter(user_id=current_user.id, page=page, name=name)
        found.filters = query
        db.session.add(found)
        db.session.commit()
        flash("Filtros guardados.", "success")
    return redirect(f"{url_for(PAGES[page])}?{query}")


@bp.route("/<int:filter_id>/apagar", methods=["POST"])
@login_required
def delete(filter_id):
    lock_users(current_user.id)
    item = db.first_or_404(db.select(SavedFilter).filter_by(id=filter_id, user_id=current_user.id).execution_options(populate_existing=True))
    target = f"{url_for(PAGES[item.page])}?{item.filters}" if item.page in PAGES else url_for("dashboard.index")
    # Saving under the same name changes the query without changing the filter ID.
    if (request.form.get("page"), request.form.get("name"), request.form.get("query")) != (item.page, item.name, item.filters):
        return render_template("error.html", code=409, back=target,
                               message="Esta página ficou desatualizada e o pedido não foi guardado. Abra-a de novo e repita-o."), 409
    db.session.delete(item)
    db.session.commit()
    flash("Filtro apagado.", "success")
    return redirect(target)
