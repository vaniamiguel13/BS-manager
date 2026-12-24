from datetime import timedelta

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db, history
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import Opportunity, Organisation
from ..money import edit_money
from ..services import customers
from ..utils import area_required, parse_date, today
from .customers import active, can_edit, child, people, submitted

bp = Blueprint("opportunities", __name__, url_prefix="/oportunidades")

STATES = {"abertas": "Abertas", "ganho": "Ganhas", "perdido": "Perdidas", "todas": "Todas"}


@bp.route("/")
@login_required
@area_required("comercial")
def index():
    state = request.args.get("estado", "")
    state = state if state in STATES else "abertas"
    # Closed opportunities are a record to look up, so they are always a list.
    board = request.args.get("vista") != "lista" and state == "abertas"
    owner_id = request.args.get("responsavel", type=int)
    query = Opportunity.query.join(Organisation).filter(Organisation.archived_at.is_(None)) \
        .options(db.contains_eager(Opportunity.organisation), db.joinedload(Opportunity.owner))
    if state != "todas":
        query = query.filter(Opportunity.stage.in_(Opportunity.OPEN_STAGES if state == "abertas" else (state,)))
    if owner_id:
        query = query.filter(Opportunity.owner_id == owner_id)
    # Closest expected date first; those without a date go last.
    items = query.order_by(Opportunity.closed_on.is_not(None), Opportunity.closed_on.desc(), Opportunity.expected_on.is_(None), Opportunity.expected_on, Opportunity.id).all()
    columns = [(stage, label, [item for item in items if item.stage == stage]) for stage, label in Opportunity.OPEN_STAGES.items()] if board else []
    return render_template("opportunities/index.html", items=items, columns=columns, board=board, state=state, states=STATES,
                           owner_id=owner_id, owners=people(), stages=Opportunity.STAGES, can_edit=can_edit(),
                           any_items=bool(items) or Opportunity.query.first() is not None, reasons=Opportunity.LOST_REASONS)


def _win(opportunity):
    """A first sale turns a possible customer into a customer."""
    organisation = opportunity.organisation
    if opportunity.stage != Opportunity.WON or organisation.kind != Organisation.LEAD:
        return ""
    history.save(organisation, kind=Organisation.CUSTOMER)
    return " " + _("{name} passou a cliente.", name=organisation.name)


@bp.route("/nova", methods=["GET", "POST"])
@bp.route("/<int:opportunity_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("comercial", edit=True)
def edit(opportunity_id=None):
    opportunity = child(Opportunity, opportunity_id) if opportunity_id else None
    if opportunity:
        initial = {name: getattr(opportunity, name) for name in ("title", "expected_on", "owner_id", "stage", "lost_reason", "lost_note", "closed_on")}
        initial["value"] = edit_money(opportunity.value_cents)
        organisations = []
    else:
        initial = {"stage": "novo", "owner_id": current_user.id, "organisation_id": request.args.get("organizacao", type=int)}
        organisations = customers.search().with_entities(Organisation.id, Organisation.name).all()
    if request.method == "GET" and request.args.get("fase") in Opportunity.STAGES:
        initial["stage"] = request.args["fase"]
    owners = people(opportunity and opportunity.owner)
    form = Form(initial, submitted(), opportunity and opportunity.version)
    if form.submitted is not None:
        chosen = None if opportunity else form.record("organisation_id", organisations, required=True)
        stage = form.choice("stage", Opportunity.STAGES)
        values = {"title": form.text("title", 200, required=True), "value_cents": form.money("value"), "stage": stage,
                  "expected_on": form.date("expected_on"), "owner": form.record("owner_id", owners),
                  "closed_on": None, "lost_reason": None, "lost_note": ""}
        if stage == Opportunity.LOST:
            values |= {"lost_reason": form.choice("lost_reason", Opportunity.LOST_REASONS), "lost_note": form.text("lost_note", 500)}
        if stage in (Opportunity.WON, Opportunity.LOST):
            values["closed_on"] = form.date("closed_on") or today()
            if values["closed_on"] > today():
                form.fail("closed_on", "A data não pode ser no futuro.")
        if form.accepted(opportunity and opportunity.version):
            opportunity = opportunity or Opportunity(organisation=active(chosen.id))
            history.save(opportunity, **values)
            message = _("Oportunidade guardada.") + _win(opportunity)
            db.session.commit()
            flash(message, "success")
            return redirect(local_target(request.form.get("next"), url_for("opportunities.index")))
    return render_template("opportunities/edit.html", form=form, opportunity=opportunity, organisations=organisations, owners=owners,
                           stages=Opportunity.STAGES, reasons=Opportunity.LOST_REASONS,
                           back=local_target(request.values.get("next"), url_for("opportunities.index"))), form.status


@bp.route("/<int:opportunity_id>/fase", methods=["POST"])
@login_required
@area_required("comercial", edit=True)
def move(opportunity_id):
    """Change only the stage, from the board."""
    opportunity = child(Opportunity, opportunity_id)
    stage, back = request.form.get("stage"), local_target(request.form.get("next"), url_for("opportunities.index"))
    if stage not in Opportunity.STAGES:
        abort(400)
    if request.form.get("version", type=int) != opportunity.version:
        abort(409)
    if stage == Opportunity.LOST:  # The reason is needed too.
        return redirect(url_for("opportunities.edit", opportunity_id=opportunity.id, fase=stage, next=back))
    history.save(opportunity, stage=stage, closed_on=today() if stage == Opportunity.WON else None, lost_reason=None, lost_note="")
    message = _("«{title}» está agora em {stage}.", title=opportunity.title, stage=_(Opportunity.STAGES[stage])) + _win(opportunity)
    db.session.commit()
    flash(message, "success")
    return redirect(back)


@bp.route("/relatorio")
@login_required
@area_required("comercial")
def report():
    day = today()
    last = parse_date(request.args.get("ate"), day)
    first = parse_date(request.args.get("de"), (last - timedelta(days=364)).replace(day=1))
    if first > last or not 1900 <= first.year <= last.year <= 9998:
        flash("O fim do período não pode ser anterior ao início.", "error")
        first, last = (day - timedelta(days=364)).replace(day=1), day
    return render_template("opportunities/report.html", first=first, last=last, report=customers.report(first, last),
                           stages=Opportunity.STAGES, reasons=Opportunity.LOST_REASONS)
