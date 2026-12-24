from datetime import timedelta

from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for
from ..i18n import flash, gettext as _
from flask_login import current_user, login_required

from .. import db
from ..holidays import holidays
from ..models import Event, LeaveRequest, Milestone, Organisation, Project, User
from ..services import people, projects
from ..utils import parse_date, parse_datetime, today

bp = Blueprint("calendar", __name__, url_prefix="/calendario")


@bp.route("/")
@login_required
def index():
    return render_template("calendar/index.html", organisations=_organisations())


def _organisations(event=None):
    """Organisations a meeting can be linked to, or None for people without access to them."""
    if not current_user.can("comercial"):
        return None
    linked = event.organisation_id if event else None
    return Organisation.query.filter(db.or_(Organisation.archived_at.is_(None), Organisation.id == linked)) \
        .order_by(Organisation.name_key).with_entities(Organisation.id, Organisation.name).all()


def _edit_page(event):
    return render_template("calendar/edit.html", event=event, organisations=_organisations(event),
                           chosen_organisation=event.organisation_id if event else request.args.get("organizacao", type=int))


def _event_ink(color):
    """Pick dark or white event text, whichever contrasts more with the event colour."""
    if not isinstance(color, str) or len(color) != 7 or color[0] != "#":
        return None
    try:
        channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    except ValueError:
        return None
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    luminance = 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    return "#10231d" if (luminance + 0.05) / 0.064 > 1.05 / (luminance + 0.05) else "#ffffff"


@bp.route("/eventos")
@login_required
def events():
    """Fonte JSON para o FullCalendar: feriados, ausências e eventos da equipa."""
    start = parse_date(request.args["start"][:10]) if request.args.get("start") else today().replace(day=1)
    if not start or not 1900 <= start.year <= 9998:
        abort(400)
    end = parse_date(request.args["end"][:10]) if request.args.get("end") else start + timedelta(days=42)
    if not end or not start < end or (end-start).days > 732:
        abort(400)
    result = []

    for year in range(start.year, end.year + 1):
        for d, name in holidays(year).items():
            if start <= d < end:
                result.append({
                    "title": "", "start": d.isoformat(), "allDay": True,
                    "display": "background", "color": "#fca5a5", "kind": "feriado",
                })
                result.append({
                    "title": _(name), "start": d.isoformat(), "allDay": True,
                    "color": "#dc2626", "kind": "feriado",
                })

    leaves = LeaveRequest.query.filter(
        LeaveRequest.status.in_((LeaveRequest.APPROVED, LeaveRequest.PENDING)),
        LeaveRequest.user.has(active=True),
        LeaveRequest.start_date < end,
        LeaveRequest.end_date >= start,
    ).options(db.joinedload(LeaveRequest.user).joinedload(User.record)).all()
    for leave in leaves:
        pending = leave.status == LeaveRequest.PENDING
        # Pedidos pendentes só são visíveis para o próprio, para quem lidera a sua equipa e para administradores.
        if pending and leave.user_id != current_user.id and not current_user.is_admin and not current_user.leads(leave.user):
            continue
        label = _(leave.label_for(current_user))
        result.append({
            "title": f"{leave.user.name} – {label}" + (_(" (pendente)") if pending else ""),
            "start": leave.start_date.isoformat(),
            "end": (leave.end_date + timedelta(days=1)).isoformat(),
            "allDay": True,
            "color": leave.user.color,
            "textColor": _event_ink(leave.user.color),
            "classNames": ["pending"] if pending else [],
            "kind": "ausencia",
        })

    team_events = Event.query.filter(
        Event.start < parse_datetime(f"{end} 00:00"),
        db.or_(Event.end >= parse_datetime(f"{start} 00:00"), Event.start >= parse_datetime(f"{start} 00:00")),
    ).options(db.joinedload(Event.organisation)).all()
    sells = current_user.can("comercial")
    for ev in team_events:
        item = {
            "id": ev.id,
            "title": ev.title,
            "allDay": ev.all_day,
            "color": "#0f766e",
            "textColor": "#ffffff",
            "kind": "evento",
            "description": ev.description,
            "author": ev.created_by.name,
            "canEdit": current_user.is_admin or ev.created_by_id == current_user.id,
        }
        if ev.organisation and sells:
            item["link"] = ev.organisation.name
            item["linkUrl"] = url_for("customers.show", organisation_id=ev.organisation_id)
        if ev.all_day:
            item["start"] = ev.start.date().isoformat()
            item["end"] = ((ev.end or ev.start).date() + timedelta(days=1)).isoformat()
        else:
            item["start"] = ev.start.isoformat()
            if ev.end:
                item["end"] = ev.end.isoformat()
        result.append(item)

    # Milestones only appear to people who can open the project.
    shown = projects.visible(current_user).filter(Project.status.in_((*Project.OPEN_STATES, Project.CLOSED))).with_entities(Project.id)
    for item in Milestone.query.join(Project).filter(Milestone.project_id.in_(shown), Milestone.due_on >= start, Milestone.due_on < end).options(db.contains_eager(Milestone.project)):
        result.append({
            "title": f"{item.title} – {item.project.name}", "start": item.due_on.isoformat(), "allDay": True, "color": "#6d4bb8", "textColor": "#ffffff", "kind": "marco",
            "description": _("Marco concluído.") if item.done_on else "", "link": _("Abrir o projeto"), "linkUrl": url_for("projects.show", project_id=item.project_id),
        })

    for item in people.celebrations(start, end - timedelta(days=1)):
        result.append({"title": _celebration(item), "start": item.on.isoformat(), "allDay": True, "color": "#a21caf", "textColor": "#ffffff", "kind": "celebracao"})

    return jsonify(result)


def _celebration(item):
    if item.years is None:
        return _("Aniversário de {name}", name=item.person.name)
    return _("{name}: 1 ano na equipa" if item.years == 1 else "{name}: {years} anos na equipa", name=item.person.name, years=item.years)


@bp.route("/evento", methods=["POST"])
@bp.route("/evento/novo", methods=["GET", "POST"], endpoint="new_event")
@bp.route("/evento/<int:event_id>/editar", methods=["GET", "POST"])
@login_required
def create_event(event_id=None):
    event = db.get_or_404(Event, event_id) if event_id else None
    if event and event.created_by_id != current_user.id and not current_user.is_admin:
        abort(403)
    # The calendar page submits its dialog here; rejected input comes back as this full page,
    # because a message behind an open dialog would go unnoticed.
    if request.method == "GET":
        return _edit_page(event)
    title = request.form.get("title", "").strip()
    all_day = bool(request.form.get("all_day"))
    if all_day:
        start_d = parse_date(request.form.get("start_date"))
        end_d = parse_date(request.form.get("end_date")) if request.form.get("end_date") else start_d
        start = parse_datetime(f"{start_d} 00:00") if start_d else None
        end = parse_datetime(f"{end_d} 00:00") if end_d else None
    else:
        start = parse_datetime(request.form.get("start"))
        end = parse_datetime(request.form.get("end"))

    if len(title) > 200 or len(request.form.get("description", "")) > 10000:
        flash("Título ou descrição demasiado longos.", "error")
        return _edit_page(event), 400
    organisations = _organisations(event)
    organisation_id = request.form.get("organisation_id", type=int)
    if organisation_id and organisation_id not in [item.id for item in organisations or []]:
        flash("Escolha uma organização da lista.", "error")
        return _edit_page(event), 400
    if not title or not start or (not all_day and request.form.get("end") and end is None) or (all_day and request.form.get("end_date") and end_d is None):
        flash("Indique o título e o início do evento.", "error")
    elif end and (end < start or (not all_day and end == start)):
        flash("O fim tem de ser posterior ao início." if not all_day else "O fim não pode ser anterior ao início.", "error")
    elif not 1900 <= start.year <= 9998 or (end and ((end-start).days > 730 or not 1900 <= end.year <= 9998)):
        flash("Escolha um período até dois anos, entre 1900 e 9998.", "error")
    else:
        if event is None:
            event = Event(created_by_id=current_user.id)
            db.session.add(event)
        event.title = title
        event.description = request.form.get("description", "").strip()
        event.start, event.end, event.all_day = start, end, all_day
        if "organisation_id" in request.form:  # Someone without access to customers keeps the existing link.
            event.organisation_id = organisation_id
        db.session.commit()
        flash("Evento guardado." if event_id else "Evento criado.", "success")
        return redirect(url_for("calendar.index"))
    return _edit_page(event), 400


@bp.route("/evento/<int:event_id>/apagar", methods=["POST"])
@login_required
def delete_event(event_id):
    ev = db.get_or_404(Event, event_id)
    if ev.created_by_id != current_user.id and not current_user.is_admin:
        abort(403)
    db.session.delete(ev)
    db.session.commit()
    flash("Evento apagado.", "success")
    return redirect(url_for("calendar.index"))
