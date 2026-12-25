"""The company's own choices, and the personal data of people who left. Only administrators."""
from flask import Blueprint, abort, render_template, redirect, request, send_file, url_for
from flask_login import current_user, login_required

from .. import db, history
from ..forms import Form
from ..i18n import flash
from ..models import User
from ..models.finance import VAT_RATES
from ..services import backups, notices, personal, settings, two_step
from ..utils import admin_required, edit_hours, today
from .customers import submitted

bp = Blueprint("settings", __name__, url_prefix="/gestao")

# Whole numbers and their limits.
NUMBERS = {
    settings.VACATION_DAYS: (0, 366), settings.INVOICE_DAYS: (0, 365), settings.TERM_MONTHS: (1, 120), settings.NOTICE_DAYS: (0, 365), settings.PAYMENT_DAYS: (0, 365),
    settings.RETENTION_YEARS: (1, 50),
}


def _field(name):
    return name.replace(".", "_")


@bp.route("/definicoes", methods=["GET", "POST"])
@login_required
@admin_required
def index():
    if request.method == "POST":
        settings.lock()
    initial = {_field(name): settings.get(name) for name in settings.DEFAULTS} | {_field(settings.DAILY_MINUTES): edit_hours(settings.get(settings.DAILY_MINUTES) / 60)}
    form = Form(initial, submitted(), settings.version())
    if form.submitted is not None:
        values = {name: form.integer(_field(name), *limits) for name, limits in NUMBERS.items()}
        values[settings.COMPANY] = form.text(_field(settings.COMPANY), 120, required=True)
        hours = form.hours(_field(settings.DAILY_MINUTES), 24)
        if hours is None:
            form.fail(_field(settings.DAILY_MINUTES), "Preencha este campo.")
        values[settings.DAILY_MINUTES] = round(60 * (hours or 0))
        values[settings.VAT_RATE] = form.choice(_field(settings.VAT_RATE), VAT_RATES)
        values[settings.AWAY_LIMIT] = form.integer(_field(settings.AWAY_LIMIT), 1, 500) if form.raw(_field(settings.AWAY_LIMIT)) else None
        who = form.raw(_field(settings.TWO_STEP))
        if who not in history.TWO_STEP:
            form.fail(_field(settings.TWO_STEP), "Escolha uma opção da lista.")
        elif who and current_user.two_step_since is None:
            form.fail(_field(settings.TWO_STEP), "Ative primeiro os dois passos na sua conta, no seu perfil.")
        values[settings.TWO_STEP] = who
        if form.accepted(settings.version()):
            before_retention = settings.get(settings.RETENTION_YEARS)
            for name, value in values.items():
                settings.put(name, value)
            if values[settings.RETENTION_YEARS] > before_retention:
                day = today()
                kept = [f"retention:{person.id}" for person in User.query.filter(User.active.is_(False), User.left_on.is_not(None), User.anonymised_at.is_(None))
                        if (until := personal.kept_until(person)) is None or until >= day]
                notices.settle(*kept)
            db.session.commit()
            flash("Definições guardadas.", "success")
            return redirect(url_for("settings.index"))
    return render_template("settings/index.html", form=form, vat_rates=VAT_RATES, who=history.TWO_STEP, backup=backups.state(), protected=two_step.protected(), names=settings, field=_field), form.status


# ── Personal data ──

@bp.route("/dados-pessoais")
@login_required
@admin_required
def personal_data():
    left = User.query.filter(User.active.is_(False)).order_by(User.anonymised_at.is_not(None), User.left_on, User.name).all()
    return render_template("settings/personal.html", people=[(person, personal.kept_until(person)) for person in left], active=User.query.filter(User.active).order_by(User.name).all(),
                           day=today(), years=settings.get(settings.RETENTION_YEARS))


@bp.route("/dados-pessoais/copia")
@login_required
@admin_required
def copy():
    """For a person who asks for their data and can no longer sign in, or who asks People for it."""
    person = db.session.get(User, request.args.get("pessoa", 0, type=int)) or abort(404)
    return send_file(personal.copy_for(person, own=False), mimetype="application/zip", as_attachment=True, download_name=f"dados-pessoais-{person.id}-{today()}.zip")


@bp.route("/dados-pessoais/<int:user_id>/anonimizar", methods=["GET", "POST"])
@login_required
@admin_required
def anonymise(user_id):
    """This cannot be undone, so the person's email has to be typed first."""
    person = db.session.get(User, user_id, with_for_update={"key_share": True} if request.method == "POST" else None, populate_existing=True) or abort(404)
    if person.anonymised_at:
        abort(404)
    until = personal.kept_until(person)
    if until is None or until >= today():
        abort(409)
    form = Form({}, submitted())
    if form.submitted is not None:
        if form.text("email", 255, required=True).lower() != person.email:
            form.fail("email", "Escreva o email desta pessoa para confirmar.")
        if form.accepted():
            personal.anonymise(person)
            db.session.commit()
            flash("Os dados pessoais foram apagados.", "success")
            return redirect(url_for("settings.personal_data"))
    return render_template("settings/anonymise.html", form=form, person=person, until=until, shift=person.open_session()), form.status
