"""Laptops, phones and keys: who has what, since when, and until when the warranty lasts."""
from datetime import date

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db, history
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import Equipment, EquipmentLoan, RecordChange, User
from ..models.customers import search_key
from ..services import notices
from ..utils import area_required, today
from .customers import submitted
from .subscriptions import same_version

bp = Blueprint("equipment", __name__, url_prefix="/equipamento")

STATES = {"": "Em uso e disponível", "uso": "Em uso", "disponivel": "Disponível", "abatido": "Abatido"}


def equipment_or_404(equipment_id):
    """One item, locked while the request changes it."""
    return db.session.get(Equipment, equipment_id, with_for_update=True if request.method == "POST" else None, populate_existing=True) or abort(404)


def done(message, item):
    db.session.commit()
    flash(message, "success")
    return redirect(local_target(request.form.get("next"), url_for("equipment.show", equipment_id=item.id)))


@bp.route("/")
@login_required
@area_required("pessoas")
def index():
    state, kind, text = request.args.get("estado", ""), request.args.get("tipo", ""), request.args.get("q", "").strip()[:200]
    state, kind = state if state in STATES else "", kind if kind in Equipment.KINDS else ""
    found = Equipment.query.filter(Equipment.retired_on.is_not(None) if state == "abatido" else Equipment.retired_on.is_(None))
    if kind:
        found = found.filter_by(kind=kind)
    if state in ("uso", "disponivel"):
        in_use = Equipment.loans.any(EquipmentLoan.until_on.is_(None))
        found = found.filter(in_use if state == "uso" else ~in_use)
    items = found.options(db.selectinload(Equipment.loans).joinedload(EquipmentLoan.user)).order_by(Equipment.name, Equipment.id).all()
    words = search_key(text).split()
    items = [item for item in items if all(word in search_key(f"{item.name} {item.serial} {item.loan.user.name if item.loan else ''}") for word in words)]
    return render_template("equipment/index.html", items=items, state=state, kind=kind, text=text, states=STATES, kinds=Equipment.KINDS, day=today(),
                           any_items=bool(items) or Equipment.query.first() is not None, can_edit=current_user.can("pessoas", edit=True))


@bp.route("/<int:equipment_id>")
@login_required
@area_required("pessoas")
def show(equipment_id):
    item = db.session.get(Equipment, equipment_id, options=(db.selectinload(Equipment.loans).joinedload(EquipmentLoan.user),), populate_existing=True) or abort(404)
    return _page(item, Form({"from_on": today(), "until_on": today()}))


def _page(item, form):
    people = User.query.filter(User.active).order_by(User.name).all()
    changes = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter_by(kind="equipment", record_id=item.id).order_by(RecordChange.id.desc())
    return render_template("equipment/show.html", item=item, form=form, kinds=Equipment.KINDS, people=people, can_edit=current_user.can("pessoas", edit=True),
                           history=[history.describe(change) for change in changes]), form.status


@bp.route("/novo", methods=["GET", "POST"])
@bp.route("/<int:equipment_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("pessoas", edit=True)
def edit(equipment_id=None):
    item = equipment_or_404(equipment_id) if equipment_id else None
    names = ("kind", "name", "serial", "bought_on", "warranty_until", "note")
    form = Form({name: getattr(item, name) for name in names} if item else {"kind": "portatil"}, submitted(), item and item.version)
    if form.submitted is not None:
        values = {"kind": form.choice("kind", Equipment.KINDS), "name": form.text("name", 120, required=True), "serial": form.text("serial", 80), "bought_on": form.date("bought_on"),
                  "warranty_until": form.date("warranty_until"), "note": form.text("note", 1000)}
        with db.session.no_autoflush:
            if values["serial"] and Equipment.query.filter(db.func.lower(Equipment.serial) == values["serial"].lower(), Equipment.id != (equipment_id or 0)).first():
                form.fail("serial", "Já existe equipamento com este número de série.")
        if form.accepted(item and item.version):
            item = item or Equipment()
            history.save(item, **values)
            return done("Equipamento guardado.", item)
    back = url_for("equipment.show", equipment_id=item.id) if item else url_for("equipment.index")
    return render_template("form.html", form=form, part="equipment/_equipment.html", heading=_("Editar equipamento") if item else _("Novo equipamento"), back=local_target(request.values.get("next"), back),
                           kinds=Equipment.KINDS), form.status


@bp.route("/<int:equipment_id>/entregar", methods=["POST"])
@login_required
@area_required("pessoas", edit=True)
def hand_over(equipment_id):
    item = equipment_or_404(equipment_id)
    if item.retired_on or item.loan:
        abort(409)
    form = Form({}, submitted())
    person = form.record("user_id", User.query.filter(User.active).all(), required=True)
    from_on = form.day("from_on", item.loans[0].until_on if item.loans else date(1950, 1, 1), today())
    note = form.text("note", 500)
    if not form.accepted():
        return _page(item, form)
    db.session.add(EquipmentLoan(equipment_id=item.id, user_id=person.id, from_on=from_on, note=note))
    history.record("entregou", item, {"holder": ["", person.name]})
    return done(_("Entregue a {name}.", name=person.name), item)


@bp.route("/<int:equipment_id>/receber", methods=["POST"])
@login_required
@area_required("pessoas", edit=True)
def take_back(equipment_id):
    item = equipment_or_404(equipment_id)
    # The page says who had it, so a form left open does not end a newer loan.
    loan = item.loan
    if loan is None or request.form.get("loan_id", type=int) != loan.id:
        abort(409)
    form = Form({}, submitted())
    until_on, note = form.day("until_on", loan.from_on, today()), form.text("note", 500)
    if not form.accepted():
        return _page(item, form)
    loan.until_on = until_on
    loan.note = " · ".join(filter(None, (loan.note, note)))[:500]
    history.record("recolheu", item, {"holder": [loan.user.name, ""]})
    notices.settle(f"loan:{loan.id}")
    return done("Equipamento recebido.", item)


@bp.route("/<int:equipment_id>/abater", methods=["POST"])
@login_required
@area_required("pessoas", edit=True)
def retire(equipment_id):
    """Take it out of use, or bring it back when that was a mistake."""
    item = equipment_or_404(equipment_id)
    same_version(item)
    if item.loan:
        abort(409)
    history.save(item, retired_on=None if item.retired_on else today())
    return done("Equipamento abatido." if item.retired_on else "Equipamento disponível de novo.", item)


@bp.route("/<int:equipment_id>/apagar", methods=["POST"])
@login_required
@area_required("pessoas", edit=True)
def delete(equipment_id):
    """Only something nobody ever had. Anything else is retired, so its history stays."""
    item = equipment_or_404(equipment_id)
    same_version(item)
    if item.loans:
        abort(409)
    history.record("apagou", item)
    db.session.delete(item)
    db.session.commit()
    flash("Equipamento apagado.", "success")
    return redirect(url_for("equipment.index"))
