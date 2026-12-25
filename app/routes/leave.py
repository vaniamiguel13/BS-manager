from datetime import date
from types import SimpleNamespace

from flask import Blueprint, abort, jsonify, redirect, render_template, request, url_for
from ..i18n import flash, gettext as _
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm.exc import StaleDataError

from .. import db, files, history as changes, holidays as calendar
from ..forms import Form
from ..models import CompanyHoliday, LeaveAudit, LeaveCarryover, LeaveDocument, LeaveRequest, RecordChange, User
from ..services import hours, leave as operations, people, settings
from ..services.attendance import lock_users
from ..utils import admin_required, format_days, parse_date, today
from .customers import submitted
from .subscriptions import same_version

bp = Blueprint('leave', __name__, url_prefix='/ferias')


def _employee(user_id):
    """Administrators may act for the employee they chose; everyone else only for themselves."""
    return db.get_or_404(User, user_id) if current_user.is_admin and user_id else current_user


def _year():
    year = request.values.get('ano', type=int) or today().year
    return year if 1900 <= year <= 9998 else abort(400)


def page(status=200, user=None):
    year = _year()
    user = user or people.viewed(current_user, request.args.get('user', type=int))
    requests_ = LeaveRequest.query.filter(LeaveRequest.user_id == user.id,
        LeaveRequest.start_date <= parse_date(f'{year}-12-31'), LeaveRequest.end_date >= parse_date(f'{year}-01-01')).order_by(LeaveRequest.start_date.desc()).all()
    chosen = people.reviewable(current_user)
    pending = operations.reviews(current_user) if chosen else []
    may_see_history = current_user.is_admin or user.id == current_user.id
    return render_template('leave/index.html', year=year, user=user,
        users=chosen, may_register=may_see_history and not user.anonymised_at, may_see_history=may_see_history,
        requests=requests_, pending=pending, used_approved=user.vacation_used(year, False), carried=user.carryover(year), available=user.vacation_balance(year),
        used_total=user.vacation_used(year), kinds=LeaveRequest.KINDS, halves=LeaveRequest.HALVES), status


def failure(error, user=None):
    db.session.rollback()
    status = error.status if isinstance(error, operations.LeaveError) else (503 if isinstance(error, OperationalError) else 409)
    flash(str(error) if isinstance(error, operations.LeaveError) else 'Conflito no pedido. Recarregue a página.', 'error')
    return page(status, user)


@bp.route('/')
@login_required
def index():
    return page()


@bp.route('/pedir', methods=['POST'])
@login_required
def create():
    user = _employee(request.form.get('user_id', type=int))
    try:
        start = parse_date(request.form.get('start_date'))
        raw_end = request.form.get('end_date', '')
        end = parse_date(raw_end) if raw_end else start
        record = operations.create(user.id, request.form.get('kind', ''), start, end,
                                   request.form.get('reason', '').strip(), actor=current_user, half=request.form.get('half'))
        db.session.commit()
        days = record.working_days()
        if record.status == LeaveRequest.APPROVED:
            flash(_('Ausência registada e aprovada para {name} ({days} dia de trabalho).' if days == 1 else
                    'Ausência registada e aprovada para {name} ({days} dias de trabalho).', name=user.name, days=format_days(days)), 'success')
        else:
            flash(_('Pedido submetido ({days} dia de trabalho). Aguarda aprovação.' if days == 1 else
                    'Pedido submetido ({days} dias de trabalho). Aguarda aprovação.', days=format_days(days)), 'success')
    except (operations.LeaveError, IntegrityError, OperationalError, StaleDataError) as error:
        return failure(error, user)
    return redirect(url_for('leave.index', ano=start.year, user=user.id if user.id != current_user.id else None))


@bp.route('/prever', methods=['POST'])
@login_required
def preview():
    """An informational snapshot for the employee the request is for; never reserves days."""
    user = _employee(request.form.get('user_id', type=int))
    if user.anonymised_at:
        return jsonify(error=_('Colaborador inválido.')), 404
    start = parse_date(request.form.get('start_date'))
    raw_end = request.form.get('end_date', '')
    end = parse_date(raw_end) if raw_end else start
    try:
        record = operations.draft(user, request.form.get('kind', ''), start, end, half=request.form.get('half'))
        years = []
        for year in range(start.year, end.year + 1):
            days = record.working_days(year)
            available, remaining = user.vacation_estimate(year, record)
            years.append({'year': year, 'days': days, 'available': available, 'remaining': remaining})
        return jsonify(working_days=record.working_days(), years=years, vacation=record.kind == 'ferias')
    except operations.LeaveError as error:
        return jsonify(error=str(error)), error.status


@bp.route('/<int:leave_id>/cancelar', methods=['POST'])
@login_required
def cancel(leave_id):
    record = db.get_or_404(LeaveRequest, leave_id)
    if record.user_id != current_user.id and not current_user.is_admin:
        abort(403)
    try:
        operations.transition(current_user, record, 'cancelar', request.form.get('review_note', '').strip(),
                              request.form.get('version', type=int))
        db.session.commit()
        flash('Pedido cancelado; histórico preservado.', 'success')
    except (operations.LeaveError, IntegrityError, OperationalError, StaleDataError) as error:
        return failure(error)
    return redirect(url_for('leave.index', ano=record.start_date.year, user=record.user_id))


@bp.route('/<int:leave_id>/rever', methods=['POST'])
@login_required
def review(leave_id):
    record = db.get_or_404(LeaveRequest, leave_id)
    if not operations.may_decide(current_user, record):
        abort(403)
    try:
        operations.transition(current_user, record, request.form.get('decision'), request.form.get('review_note', '').strip(),
                              request.form.get('version', type=int))
        db.session.commit()
        flash('Decisão guardada com histórico.', 'success')
    except (operations.LeaveError, IntegrityError, OperationalError, StaleDataError) as error:
        return failure(error)
    return redirect(url_for('leave.index', ano=record.start_date.year, user=record.user_id))


def _own_record(leave_id):
    """A request opened by the person or an administrator, never by a team lead."""
    record = db.get_or_404(LeaveRequest, leave_id)
    if record.user_id != current_user.id and not current_user.is_admin:
        abort(403)
    return record


@bp.route('/<int:leave_id>/historico')
@login_required
def history(leave_id):
    return _history(_own_record(leave_id))


def _history(record, form=None):
    return render_template('leave/history.html', record=record, kinds=LeaveRequest.KINDS, form=form or Form(), limit=files.LIMIT,
        events=LeaveAudit.query.options(db.joinedload(LeaveAudit.actor)).filter_by(leave_id=record.id).order_by(LeaveAudit.id).all()), form.status if form else 200


# ── Proof of a medical leave ──

@bp.route('/<int:leave_id>/comprovativos', methods=['POST'])
@login_required
@files.accepts_upload()
def add_document(leave_id):
    record = _own_record(leave_id)
    if record.kind != LeaveRequest.MEDICAL:
        abort(404)
    lock_users(record.user_id)
    if db.session.get(User, record.user_id, populate_existing=True).anonymised_at:
        abort(404)
    form = Form(submitted=submitted())
    stored = files.read_upload(form, 'file')
    if not form.accepted():
        return _history(record, form)
    db.session.add(LeaveDocument(leave_id=record.id, file=stored))
    db.session.commit()
    flash('Comprovativo guardado.', 'success')
    return redirect(url_for('leave.history', leave_id=record.id))


@bp.route('/comprovativos/<int:document_id>')
@login_required
def document(document_id):
    """For the person, administrators and People. Being the team lead gives no access."""
    item = db.get_or_404(LeaveDocument, document_id)
    if item.leave.user_id != current_user.id and not current_user.can('pessoas'):
        abort(403)
    return files.send(item.file)


@bp.route('/comprovativos/<int:document_id>/apagar', methods=['POST'])
@login_required
def delete_document(document_id):
    item = db.get_or_404(LeaveDocument, document_id)
    record = _own_record(item.leave_id)
    lock_users(record.user_id)
    item = db.session.get(LeaveDocument, document_id, populate_existing=True) or abort(404)
    stored = item.file
    db.session.delete(item)
    db.session.flush()
    db.session.delete(stored)
    db.session.commit()
    flash('Comprovativo apagado.', 'success')
    return redirect(url_for('leave.history', leave_id=record.id))


# ── The whole team in a year ──

@bp.route('/mapa')
@login_required
def team_map():
    """Who is away when. The reason stays private; requests still waiting only appear to whoever may see them."""
    year, department = _year(), request.args.get('departamento', '')
    first, following = date(year, 1, 1), date(year + 1, 1, 1)
    length = (following - first).days
    members = people.directory(department=department)
    found = LeaveRequest.query.options(db.joinedload(LeaveRequest.user).joinedload(User.record)).filter(
        LeaveRequest.user_id.in_([person.id for person in members]), LeaveRequest.status.in_(operations.ACTIVE), LeaveRequest.kind != LeaveRequest.REMOTE,
        LeaveRequest.start_date < following, LeaveRequest.end_date >= first).order_by(LeaveRequest.start_date).all()
    rows = []
    for person in members:
        bars = []
        for item in found:
            pending = item.status == LeaveRequest.PENDING
            if item.user_id != person.id or (pending and person.id != current_user.id and not current_user.is_admin and not current_user.leads(person)):
                continue
            begins, ends = max(item.start_date, first), min(item.end_date, date(year, 12, 31))
            bars.append(SimpleNamespace(item=item, pending=pending, left=100 * (begins - first).days / length, width=100 * ((ends - begins).days + 1) / length))
        rows.append(SimpleNamespace(person=person, bars=bars))
    day = today()
    return render_template('leave/map.html', year=year, rows=rows, department=department, departments=people.departments(), months=[(date(year, month, 1), 100 * (date(year, month, 1) - first).days / length) for month in range(1, 13)],
                           now=100 * (day - first).days / length if day.year == year else None, holidays=[(on, name, 100 * (on - first).days / length) for on, name in sorted(calendar.holidays(year).items())])


# ── Holidays and the limit of people away ──

@bp.route('/feriados')
@login_required
def holidays():
    return _holidays()


def _holidays(limit_form=None):
    year = _year()
    own = {}
    for item in CompanyHoliday.query.order_by(CompanyHoliday.day, CompanyHoliday.id):
        on = calendar.in_year(item, year)
        if on:
            own.setdefault(on, item)
    names = calendar.holidays(year)
    form = limit_form or Form({'limit': settings.get(settings.AWAY_LIMIT)})
    return render_template('leave/holidays.html', year=year, days=[(on, names[on], own.get(on)) for on in sorted(names)], form=form), form.status


@bp.route('/feriados/novo', methods=['GET', 'POST'])
@bp.route('/feriados/<int:holiday_id>', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_holiday(holiday_id=None):
    if request.method == 'POST':
        people.lock_team()
    item = (db.session.get(CompanyHoliday, holiday_id, with_for_update=True if request.method == 'POST' else None, populate_existing=True) or abort(404)) if holiday_id else None
    form = Form({'name': item.name, 'day': item.day, 'yearly': item.yearly} if item else {'yearly': True}, submitted(), item and item.version)
    if form.submitted is not None:
        values = {'name': form.text('name', 120, required=True), 'day': form.date('day', required=True), 'yearly': form.checked('yearly')}
        clash = values['day'] and calendar.holidays(values['day'].year).get(values['day'])
        if clash and not (item and calendar.in_year(item, values['day'].year) == values['day']):
            form.fail('day', 'Este dia já é feriado: {name}.', name=_(clash))
        if form.accepted(item and item.version):
            previous = [(item.day, item.yearly)] if item else []
            changes.save(item or CompanyHoliday(), **values)
            db.session.flush()
            calendar.forget()
            hours.recheck_holidays(*previous, (values['day'], values['yearly']))
            db.session.commit()
            flash('Feriado guardado.', 'success')
            return redirect(url_for('leave.holidays', ano=values['day'].year))
    return render_template('form.html', form=form, part='leave/_holiday.html', heading=_('Editar feriado') if item else _('Novo feriado'), back=url_for('leave.holidays')), form.status


@bp.route('/feriados/<int:holiday_id>/apagar', methods=['POST'])
@login_required
@admin_required
def delete_holiday(holiday_id):
    people.lock_team()
    item = db.session.get(CompanyHoliday, holiday_id, with_for_update=True, populate_existing=True) or abort(404)
    same_version(item)
    changes.record('apagou', item)
    db.session.delete(item)
    db.session.flush()
    calendar.forget()
    hours.recheck_holidays((item.day, item.yearly))
    db.session.commit()
    flash('Feriado apagado.', 'success')
    return redirect(url_for('leave.holidays', ano=request.form.get('ano', type=int)))


@bp.route('/feriados/limite', methods=['POST'])
@login_required
@admin_required
def set_limit():
    settings.lock()
    form = Form(submitted=submitted())
    limit = form.integer('limit', 1, 500) if form.raw('limit') else None
    if not form.accepted():
        return _holidays(form)
    settings.put(settings.AWAY_LIMIT, limit)
    db.session.commit()
    flash('Limite guardado.' if limit else 'Limite retirado.', 'success')
    return redirect(url_for('leave.holidays'))


# ── Days carried over ──

@bp.route('/transitar', methods=['GET', 'POST'])
@login_required
@admin_required
def carryover():
    """What each person still had last year, and how much of it they may use this year and until when."""
    year = _year()
    if year < 1901:
        abort(400)
    members = User.query.filter(User.active).order_by(User.name).all()
    if request.method == 'POST':
        lock_users(*(person.id for person in members))
    stored = {item.user_id: item for item in LeaveCarryover.query.filter_by(year=year).populate_existing()}
    until = next((item.until for item in stored.values()), date(year, 4, 30))
    # Without versions of its own, the page sends back what it showed.
    seen = 'v ' + ' '.join(f'{item.user_id}:{item.half_days}:{item.until}' for item in sorted(stored.values(), key=lambda item: item.user_id))
    initial = {f'days_{person.id}': format_days(stored[person.id].days) if person.id in stored else '' for person in members}
    form = Form({'until': until, **initial}, submitted(), seen)
    if form.submitted is not None:
        until, values = form.day('until', date(year, 1, 1), date(year, 12, 31)), {}
        for person in members:
            values[person.id] = _half_days(form, f'days_{person.id}')
        if form.accepted(seen) and _carry(form, year, until, members, stored, values):
            db.session.commit()
            flash('Dias transitados guardados.', 'success')
            return redirect(url_for('leave.carryover', ano=year))
    previous = operations.balances(members, year - 1)
    rows = [(person, previous[person.id].entitlement, previous[person.id].used, previous[person.id].balance) for person in members]
    trail = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter_by(kind='leave_carryover').order_by(RecordChange.id.desc()).limit(50)
    return render_template('leave/carryover.html', year=year, rows=rows, form=form, history=[changes.describe(item) for item in trail]), form.status


def _half_days(form, name):
    """Days with halves, counted in half days. Empty is none."""
    raw = form.raw(name).replace(',', '.') or '0'
    try:
        value = float(raw) * 2
    except ValueError:
        value = -1
    if not 0 <= value <= 732 or value != int(value):
        form.fail(name, 'Indique os dias, com meios dias, como 2,5.')
        return 0
    return int(value)


def _carry(form, year, until, members, stored, values):
    """Store what changed, unless leave already approved needs the days taken away."""
    for person in members:
        item, half_days = stored.get(person.id), values[person.id]
        if not half_days and item is None:
            continue
        if not half_days:
            changes.record('apagou', item)
            db.session.delete(item)
        elif item is None:
            item = LeaveCarryover(user_id=person.id, year=year, half_days=half_days, until=until)
            db.session.add(item)
            db.session.flush()
            changes.record('criou', item, {'half_days': [None, half_days], 'until': [None, until.isoformat()]})
        elif changed := changes.change(item, half_days=half_days, until=until):
            changes.record('alterou', item, changed)
        db.session.flush()
        if person.vacation_needed(year) > person.entitlement(year):
            form.fail(f'days_{person.id}', '{name} já reservou estes dias.', name=person.name)
    if form.errors:
        db.session.rollback()
        flash('Reveja os campos assinalados.', 'error')
    return not form.errors
