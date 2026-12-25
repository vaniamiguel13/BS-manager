"""Policies and other documents, with the confirmation that each person read them."""
from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db, files, history
from ..attendance_time import utc_now
from ..forms import Form
from ..i18n import flash, gettext as _, local_target
from ..models import Document, DocumentEdition, DocumentReading, RecordChange, User
from ..services import notices, people
from ..utils import area_required
from .customers import submitted
from .subscriptions import same_version

bp = Blueprint("documents", __name__, url_prefix="/documentos")


def document_or_404(document_id, options=()):
    """A document this person may read, locked while the request changes it."""
    item = db.session.get(Document, document_id, with_for_update=True if request.method == "POST" else None, options=options, populate_existing=True) or abort(404)
    if not current_user.can("pessoas"):
        if item.user_id not in (None, current_user.id):
            abort(403)
        if item.archived_at:
            abort(404)
    return item


def done(message, item):
    db.session.commit()
    flash(message, "success")
    return redirect(local_target(request.form.get("next"), url_for("documents.show", document_id=item.id)))


@bp.route("/")
@login_required
def index():
    manages = current_user.can("pessoas")
    archived = manages and request.args.get("estado") == "arquivado"
    found = Document.query.filter(Document.archived_at.is_not(None) if archived else Document.archived_at.is_(None)) if manages else people.documents_for(current_user)
    items = found.options(db.selectinload(Document.editions), db.selectinload(Document.readings), db.joinedload(Document.user)).order_by(Document.title, Document.id).all()
    mine = {}
    for reading in DocumentReading.query.filter_by(user_id=current_user.id).order_by(DocumentReading.edition):
        mine[reading.document_id] = reading
    active_people = User.query.filter(User.active).order_by(User.name).all() if manages else None
    rows = [(item, mine.get(item.id) if mine.get(item.id) and mine[item.id].edition >= item.read_from else None, people.readers(item, active_people) if manages and item.needs_reading else []) for item in items]
    # What this person still has to read comes first.
    rows.sort(key=lambda row: not (row[0].needs_reading and row[1] is None and row[0].user_id in (None, current_user.id)))
    return render_template("documents/index.html", rows=rows, manages=manages, archived=archived, can_edit=current_user.can("pessoas", edit=True))


@bp.route("/<int:document_id>")
@login_required
def show(document_id):
    item = document_or_404(document_id, options=(
        db.joinedload(Document.user), db.selectinload(Document.readings),
        db.selectinload(Document.editions).joinedload(DocumentEdition.published_by),
        db.selectinload(Document.editions).joinedload(DocumentEdition.file),
    ))
    manages = current_user.can("pessoas")
    concerned = item.user_id in (None, current_user.id)
    changes = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter_by(kind="document", record_id=item.id).order_by(RecordChange.id.desc()) if manages else []
    confirmed = max((reading for reading in item.readings if reading.user_id == current_user.id and reading.edition >= item.read_from), key=lambda reading: reading.edition, default=None)
    return render_template("documents/show.html", item=item, edition=item.current, confirmed=confirmed, asks=item.needs_reading and concerned and not confirmed and not item.archived_at,
                           readers=people.readers(item) if manages and item.needs_reading else [], manages=manages, can_edit=current_user.can("pessoas", edit=True),
                           history=[history.describe(change) for change in changes])


@bp.route("/<int:document_id>/ficheiro/<int:number>")
@login_required
def download(document_id, number):
    item = document_or_404(document_id)
    edition = next((edition for edition in item.editions if edition.number == number), None)
    return files.send(edition.file if edition and edition.file else abort(404))


@bp.route("/<int:document_id>/confirmar", methods=["POST"])
@login_required
def confirm(document_id):
    item = document_or_404(document_id)
    if item.user_id not in (None, current_user.id) or not item.needs_reading or item.archived_at:
        abort(409)
    # Confirm what was on the page, not something published a moment ago.
    if request.form.get("edition", type=int) != item.current.number:
        flash("Este documento mudou entretanto. Leia a nova edição antes de confirmar.", "error")
        return redirect(url_for("documents.show", document_id=item.id))
    people.confirm(item, current_user)
    notices.settle(f"document:{item.id}", user_ids=[current_user.id])
    return done("Leitura confirmada.", item)


@bp.route("/novo", methods=["GET", "POST"])
@bp.route("/<int:document_id>/editar", methods=["GET", "POST"])
@login_required
@area_required("pessoas", edit=True)
@files.accepts_upload()
def edit(document_id=None):
    item = document_or_404(document_id) if document_id else None
    if item and item.archived_at:
        abort(409)
    team = User.query.filter(User.active).order_by(User.name).all()
    latest = item.current if item else None
    initial = {"title": item.title, "needs_reading": item.needs_reading, "body": latest.body} if item else {"needs_reading": True, "user_id": request.args.get("pessoa", type=int)}
    form = Form(initial, submitted(), item and item.version)
    if form.submitted is not None:
        values = {"title": form.text("title", 200, required=True), "needs_reading": form.checked("needs_reading")}
        if not item:
            values["user"] = form.record("user_id", team)
        body, stored = form.text("body", 20000), files.read_upload(form, "file", required=False)
        if not body and not stored and not (latest and latest.file):
            form.fail("body", "Escreva o texto ou junte um ficheiro.")
        if form.accepted(item and item.version):
            again = latest is not None and form.checked("again")
            changed = latest is None or stored is not None or body != latest.body or again
            number = latest.number + changed if latest else 1
            item = item or Document()
            if again:
                item.read_from = number
            history.save(item, edition=number, **values)
            if not values["needs_reading"]:
                notices.settle(f"document:{item.id}")
            if changed:
                db.session.add(DocumentEdition(document_id=item.id, number=number, body=body, file=stored or (latest.file if latest else None), published_by_id=current_user.id))
            return done("Documento guardado.", item)
    back = url_for("documents.show", document_id=item.id) if item else url_for("documents.index")
    return render_template("form.html", form=form, part="documents/_document.html", heading=_("Editar documento") if item else _("Novo documento"), back=local_target(request.values.get("next"), back),
                           item=item, latest=latest, people=team, upload=True), form.status


@bp.route("/<int:document_id>/arquivar", methods=["POST"])
@login_required
@area_required("pessoas", edit=True)
def archive(document_id):
    item = document_or_404(document_id)
    same_version(item)
    history.record("reativou" if item.archived_at else "arquivou", item)
    item.archived_at = None if item.archived_at else utc_now()
    if item.archived_at:
        notices.forget(f"document:{item.id}")
    return done("Documento arquivado." if item.archived_at else "Documento reativado.", item)
