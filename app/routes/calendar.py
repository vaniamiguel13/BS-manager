from datetime import timedelta

from flask import Blueprint, Response, abort, jsonify, redirect, render_template, request, url_for
from ..i18n import flash, gettext as _, local_target
from flask_login import current_user, login_required

from .. import db, history
from ..attendance_time import utc_now
from ..holidays import holidays
from ..models import CalendarFeed, Event, EventGuest, EventSkip, LeaveRequest, Milestone, Organisation, Project, User
from ..services import events as team_events, notices, people, projects
from ..services.attendance import lock_users
from ..utils import full_url, parse_date, parse_datetime, today

bp = Blueprint("calendar", __name__, url_prefix="/calendario")


@bp.route("/")
@login_required
def index():
    """The team calendar, on the month of a date when coming back from one of its events."""
    return render_template("calendar/index.html", shown=parse_date(request.args.get("data")), organisations=_organisations(), people=_invitable(), guests=set(), repeats=Event.REPEATS)


def _organisations(event=None):
    """Organisations a meeting can be linked to, or None for people without access to them."""
    if not current_user.can("comercial"):
        return None
    linked = event.organisation_id if event else None
    return Organisation.query.filter(db.or_(Organisation.archived_at.is_(None), Organisation.id == linked)) \
        .order_by(Organisation.name_key).with_entities(Organisation.id, Organisation.name).all()


def _invitable(event=None):
    """Active people, and anyone already invited, except whoever organises the event."""
    invited, author = {guest.user_id for guest in event.guests} if event else set(), event.created_by_id if event else current_user.id
    return User.query.filter(db.or_(User.active, User.id.in_(invited)), User.id != author).order_by(User.name).all()


def _edit_page(event):
    guests = set(request.form.getlist("guests", type=int)) if request.method == "POST" else {guest.user_id for guest in event.guests} if event else set()
    return render_template("calendar/edit.html", event=event, organisations=_organisations(event), people=_invitable(event), guests=guests, repeats=Event.REPEATS,
                           chosen_organisation=event.organisation_id if event else request.args.get("organizacao", type=int))


def _event(event_id, manage=False):
    """An event, locked while the request changes it. Only its author and administrators change more than their own reply."""
    event = db.session.get(Event, event_id, with_for_update=True if request.method == "POST" else None, populate_existing=True) or abort(404)
    if manage and event.created_by_id != current_user.id and not current_user.is_admin:
        abort(403)
    return event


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
            "title": f"{leave.user.name} – {label}" + (f" · {_(LeaveRequest.HALVES[leave.half])}" if leave.half else "") + (_(" (pendente)") if pending else ""),
            "start": leave.start_date.isoformat(),
            "end": (leave.end_date + timedelta(days=1)).isoformat(),
            "allDay": True,
            "color": leave.user.color,
            "textColor": _event_ink(leave.user.color),
            "classNames": ["pending"] if pending else [],
            "kind": "ausencia",
        })

    sells = current_user.can("comercial")
    for turn in team_events.between(start, end, Event.query.options(db.joinedload(Event.organisation), db.joinedload(Event.created_by))):
        ev = turn.event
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
            "repeats": bool(ev.repeats),
            "pageUrl": url_for("calendar.show_event", event_id=ev.id, dia=turn.day.isoformat() if ev.repeats else None),
        }
        if item["canEdit"]:
            item["version"] = ev.version
        if ev.organisation and sells:
            item["link"] = ev.organisation.name
            item["linkUrl"] = url_for("customers.show", organisation_id=ev.organisation_id)
        if ev.all_day:
            item["start"] = turn.start.date().isoformat()
            item["end"] = ((turn.end or turn.start).date() + timedelta(days=1)).isoformat()
        else:
            item["start"] = turn.start.isoformat()
            if turn.end:
                item["end"] = turn.end.isoformat()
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
    event = _event(event_id, manage=True) if event_id else None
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

    if event and request.form.get("version", type=int) != event.version:
        flash("Alguém alterou este evento depois de o ter aberto. O que escreveu está abaixo; confirme e guarde de novo.", "error")
        return _edit_page(event), 409
    if len(title) > 200 or len(request.form.get("description", "")) > 10000:
        flash("Título ou descrição demasiado longos.", "error")
        return _edit_page(event), 400
    organisations = _organisations(event)
    organisation_id = request.form.get("organisation_id", type=int)
    if request.form.get("organisation_id") and organisation_id not in [item.id for item in organisations or []]:
        flash("Escolha uma organização da lista.", "error")
        return _edit_page(event), 400
    repeats, repeats_until = request.form.get("repeats", ""), parse_date(request.form.get("repeats_until"))
    people_ = _invitable(event)
    guests = [person for person in people_ if person.id in request.form.getlist("guests", type=int)]
    if repeats not in Event.REPEATS or (repeats and request.form.get("repeats_until") and repeats_until is None) or len(guests) != len(set(request.form.getlist("guests"))):
        flash("Escolha uma repetição e convidados da lista.", "error")
        return _edit_page(event), 400
    if repeats and start and (repeats_until and repeats_until < start.date() or end and end - start >= timedelta(days={"diaria": 1, "semanal": 7, "quinzenal": 14, "mensal": 28}[repeats])):
        flash("A repetição tem de acabar depois do início, e cada vez tem de terminar antes da seguinte.", "error")
        return _edit_page(event), 400
    if not title or not start or (not all_day and request.form.get("end") and end is None) or (all_day and request.form.get("end_date") and end_d is None):
        flash("Indique o título e o início do evento.", "error")
    elif end and (end < start or (not all_day and end == start)):
        flash("O fim tem de ser posterior ao início." if not all_day else "O fim não pode ser anterior ao início.", "error")
    elif not 1900 <= start.year <= 9998 or (end and ((end-start).days > 730 or not 1900 <= end.year <= 9998)) or (repeats and repeats_until and not 1900 <= repeats_until.year <= 9998):
        flash("Escolha um período até dois anos, entre 1900 e 9998.", "error")
    else:
        if event is None:
            event = Event(created_by_id=current_user.id)
            db.session.add(event)
        moved = event.id is not None and (event.start, event.end, event.all_day, event.repeats) != (start, end, all_day, repeats)
        with db.session.no_autoflush:  # One save is one new version.
            event.title = title
            event.description = request.form.get("description", "").strip()
            event.start, event.end, event.all_day = start, end, all_day
            event.repeats, event.repeats_until = repeats, repeats_until if repeats else None
            if not repeats:
                event.skips = []
            asked = team_events.invite(event, guests, moved)
            if current_user.can("comercial") and "organisation_id" in request.form:  # Someone without access to customers keeps the existing link.
                event.organisation_id = organisation_id
        db.session.flush()
        team_events.ask(event, asked, current_user, moved)
        db.session.commit()
        flash("Evento guardado." if event_id else "Evento criado.", "success")
        if moved and guests:
            flash("A data mudou, por isso os convidados têm de responder de novo.", "info")
        return redirect(url_for("calendar.show_event", event_id=event.id) if event_id or guests else url_for("calendar.index", data=start.date().isoformat()))
    return _edit_page(event), 400


def _stale_event(event):
    return render_template("error.html", code=409, back=url_for("calendar.show_event", event_id=event.id),
                           message="Esta página ficou desatualizada e o pedido não foi guardado. Abra-a de novo e repita-o."), 409


@bp.route("/evento/<int:event_id>/apagar", methods=["POST"])
@login_required
def delete_event(event_id):
    event = _event(event_id, manage=True)
    if request.form.get("version", type=int) != event.version:
        return _stale_event(event)
    day = event.start.date()
    notices.forget(f"event:{event.id}")
    db.session.delete(event)
    db.session.commit()
    flash("Evento apagado.", "success")
    return redirect(url_for("calendar.index", data=day.isoformat()))


# ── One event: its next times, guests and replies ──

@bp.route("/evento/<int:event_id>")
@login_required
def show_event(event_id):
    event = db.session.get(Event, event_id, options=(
        db.joinedload(Event.created_by), db.joinedload(Event.organisation),
        db.selectinload(Event.guests).joinedload(EventGuest.user), db.selectinload(Event.skips),
    ), populate_existing=True) or abort(404)
    current = today()
    day = parse_date(request.args.get("dia"), current)
    if not 1900 <= day.year <= 9998:
        abort(400)
    coming = team_events.upcoming(event, current)[:6] if event.repeats else []
    skipped = [item for item in event.skips if item.day >= current and team_events.scheduled_on(event, item.day)]
    shown = next(iter(coming), None)
    if event.repeats and "dia" in request.args:
        # A previous occurrence can still be in progress at midnight.
        turns = team_events.occurrences(event, day, day + timedelta(days=1))
        shown = next((item for item in turns if item.day == day), shown)
    first = event.start.date()
    return render_template("calendar/show.html", event=event, when=shown or next(iter(team_events.occurrences(event, first, first + timedelta(days=1))), None), coming=coming, skipped=skipped, repeats=Event.REPEATS,
                           replies=EventGuest.REPLIES, mine=next((guest for guest in event.guests if guest.user_id == current_user.id), None), can_edit=current_user.is_admin or event.created_by_id == current_user.id,
                           organisation=event.organisation if current_user.can("comercial") else None)


def _done(message, event):
    db.session.commit()
    flash(message, "success")
    return redirect(local_target(request.form.get("next"), url_for("calendar.show_event", event_id=event.id)))


@bp.route("/evento/<int:event_id>/resposta", methods=["POST"])
@login_required
def reply(event_id):
    """What a guest answers. An event changed meanwhile has to be read again first."""
    event = _event(event_id)
    guest = next((guest for guest in event.guests if guest.user_id == current_user.id), None) or abort(403)
    if request.form.get("version", type=int) != event.version:
        flash("O evento foi alterado entretanto. Veja a data antes de responder.", "error")
        return redirect(url_for("calendar.show_event", event_id=event.id))
    if request.form.get("reply") not in EventGuest.REPLIES:
        abort(400)
    guest.reply, guest.replied_at = request.form["reply"], utc_now()
    notices.settle(f"event:{event.id}", user_ids=[current_user.id])
    return _done("Resposta guardada.", event)


@bp.route("/evento/<int:event_id>/dia", methods=["POST"])
@login_required
def skip_day(event_id):
    """Cancel one time of a repeating event, or put it back."""
    event = _event(event_id, manage=True)
    if request.form.get("version", type=int) != event.version:
        return _stale_event(event)
    day = parse_date(request.form.get("day"))
    if not team_events.scheduled_on(event, day):
        abort(400)
    found = next((item for item in event.skips if item.day == day), None)
    if found:
        event.skips.remove(found)
        history.touch(event, "title")
        return _done("Este dia voltou ao calendário.", event)
    event.skips.append(EventSkip(day=day))
    history.touch(event, "title")
    return _done("Este dia foi cancelado. Os outros mantêm-se.", event)


# ── The calendar in another program ──

@bp.route("/subscrever", methods=["GET", "POST"])
@login_required
def subscribe():
    """The private address is shown once, right after it is created. Only its hash is stored."""
    link = None
    if request.method == "POST":
        link = full_url("calendar.feed", token=team_events.new_feed(current_user))
        db.session.commit()
    return render_template("calendar/subscribe.html", link=link, feed=db.session.get(CalendarFeed, current_user.id))


@bp.route("/subscrever/terminar", methods=["POST"])
@login_required
def unsubscribe():
    lock_users(current_user.id)
    found = db.session.get(CalendarFeed, current_user.id, populate_existing=True)
    if found:
        db.session.delete(found)
        db.session.commit()
    flash("O endereço deixou de funcionar.", "success")
    return redirect(url_for("calendar.subscribe"))


@bp.route("/ics/<token>.ics")
def feed(token):
    """Read by calendar programs, which cannot sign in: whoever has the address sees this person's calendar."""
    request.environ["RAW_URI"] = url_for("calendar.feed", token="oculto")  # What the server's access log writes. The address is a password.
    user = team_events.feed_owner(token) or abort(404)
    return Response(team_events.calendar_file(user), mimetype="text/calendar", headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})
