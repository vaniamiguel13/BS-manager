from collections import OrderedDict
from datetime import datetime, timedelta

from flask import Blueprint, Response, abort, redirect, render_template, request, url_for
from ..i18n import flash, gettext as _
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm.exc import StaleDataError

from .. import db, history as changes
from ..csv_files import csv_response, csv_text
from ..models import AttendanceAudit, AttendanceRequest, MonthClosure, RecordChange, User, WorkSession
from ..attendance_time import (AmbiguousLocalTime, NonexistentLocalTime, local_to_utc, period_bounds,
                               split_sessions, to_local, utc_now)
from ..services import attendance as operations, attendance_requests as proposals, hours, people
from ..services.attendance import sessions_between, slices_between
from ..utils import admin_required, parse_month, today

bp = Blueprint('attendance', __name__, url_prefix='/picagens')


def _selected_user():
    return people.viewed(current_user, request.values.get('user', type=int))


def _failed(error):
    db.session.rollback()
    if isinstance(error, operations.AttendanceError):
        flash(str(error), 'error')
        return error.status_code
    flash('Conflito nas picagens. Verifique sobreposições e recarregue a página.', 'error')
    return 503 if isinstance(error, OperationalError) else 409


@bp.route('/entrada', methods=['POST'])
@login_required
def clock_in():
    try:
        record, created = operations.clock_in(current_user.id, request.form.get('note', '').strip())
        db.session.commit()
        flash('Entrada registada.' if created else 'Já tem uma entrada em aberto.', 'success' if created else 'error')
    except (IntegrityError, OperationalError, StaleDataError, operations.AttendanceError) as error:
        status = _failed(error)
        return render_template('error.html', code=status, message='Não foi possível registar a entrada. Recarregue a página.'), status
    return redirect(url_for('dashboard.index'))


@bp.route('/saida', methods=['POST'])
@login_required
def clock_out():
    pause = bool(request.form.get('break'))
    try:
        record = operations.clock_out(current_user.id, request.form.get('note', '').strip(), pause)
        db.session.commit()
        if record and record.break_after:
            flash('Pausa iniciada. Registe a entrada quando voltar.', 'success')
            return redirect(url_for('dashboard.index'))
        if record and record.looks_forgotten:
            flash('Saída registada agora. Se saiu mais cedo, indique aqui a hora certa.', 'success')
            return redirect(url_for('attendance.propose', session_id=record.id))
        flash('Saída registada.' if record else 'Não existe nenhuma entrada em aberto.', 'success' if record else 'error')
    except (IntegrityError, OperationalError, StaleDataError, operations.AttendanceError) as error:
        status = _failed(error)
        return render_template('error.html', code=status, message='Não foi possível registar a saída. Recarregue a página.'), status
    return redirect(url_for('dashboard.index'))


def page(status=200, user=None):
    user = user or _selected_user()
    first, following = parse_month(request.args.get('mes'))
    month_start, month_end = period_bounds(first, following)
    rows = slices_between(user.id, first, following)
    # People also see what they are still waiting for from other months; whoever decides has that in the review list.
    is_pending = AttendanceRequest.status == AttendanceRequest.PENDING
    in_month = db.and_(AttendanceRequest.start < month_end, AttendanceRequest.end > month_start)
    listed = db.or_(in_month, is_pending) if user.id == current_user.id and not current_user.is_admin else db.and_(in_month, ~is_pending)
    days = OrderedDict()
    for row in rows:
        days.setdefault(row.day, []).append(row)
    return render_template('attendance/index.html', user=user,
        users=people.reviewable(current_user), first=first,
        prev_month=(first-timedelta(days=1)).strftime('%Y-%m'), next_month=following.strftime('%Y-%m'),
        breaks=hours.break_time, days=days, total=sum((row.duration for row in rows), timedelta()),
        voided=sessions_between(user.id, first, following, voided=True) if current_user.is_admin else [],
        requests=AttendanceRequest.query.options(db.joinedload(AttendanceRequest.reviewer)).filter(AttendanceRequest.user_id == user.id, listed).order_by(AttendanceRequest.id.desc()).all(),
        to_review=proposals.waiting(current_user)), status


@bp.route('/')
@login_required
def index():
    return page()


@bp.route('/exportar')
@login_required
def export():
    first, following = parse_month(request.args.get('mes'))
    users = User.query.order_by(User.name).all() if current_user.is_admin and request.args.get('todos') else [_selected_user()]
    at = utc_now()
    start, end = period_bounds(first, following)
    ids = [user.id for user in users]
    sessions = WorkSession.query.filter(
        WorkSession.user_id.in_(ids), WorkSession.start < end,
        db.or_(WorkSession.end.is_(None), WorkSession.end > start), WorkSession.voided_at.is_(None),
    ).order_by(WorkSession.start).all() if ids else []
    by_user = {}
    for row in split_sessions(sessions, first, following, at=at):
        by_user.setdefault(row.session.user_id, []).append(row)
    header = [_(label) for label in ['Colaborador', 'Data', 'Entrada', 'Saída', 'Horas', 'Nota']]
    return csv_response(f'picagens-{first:%Y-%m}', header, (
        [csv_text(user.name), row.day.isoformat(), to_local(row.start).isoformat(), to_local(row.end).isoformat(),
         f'{row.hours:.6f}'.replace('.', ','), csv_text(row.session.note)]
        for user in users for row in by_user.get(user.id, ())))


# ── Hours of a month ──

def _may_see_team():
    return people.reviewable(current_user) or abort(403)


@bp.route('/folha')
@login_required
def sheet():
    """The month of one person day by day, to confirm, close, print and sign."""
    return _sheet(_selected_user(), parse_month(request.args.get('mes'))[0])


def _sheet(user, first, status=200):
    following = hours.next_month(first)
    days = hours.between(user, first, following)
    closure = hours.closure(user, first)
    trail = RecordChange.query.options(db.joinedload(RecordChange.actor)).filter_by(kind='month_closure', record_id=closure.id).order_by(RecordChange.id.desc()) if closure else []
    return render_template('attendance/sheet.html', user=user, users=people.reviewable(current_user), first=first, following=following,
        prev_month=(first-timedelta(days=1)).strftime('%Y-%m'), next_month=following.strftime('%Y-%m'), weeks=hours.weeks(days), breaks=hours.break_time, totals=hours.total(days),
        closure=closure, points=[] if closure and closure.is_closed else hours.open_points(user, first), history=[changes.describe(item) for item in trail]), status


def _month():
    """The month a form is about. Unlike a page, it never falls back to the current one."""
    try:
        first = datetime.strptime(request.form.get('mes', ''), '%Y-%m').date()
    except ValueError:
        abort(400)
    if not 1900 <= first.year <= 9998:
        abort(400)
    return first


def _settle(user, operation, message):
    """Confirm, close or reopen a month and show it again."""
    first = _month()
    try:
        result = operation(first, request.form.get('version', type=int))
        db.session.commit()
    except (IntegrityError, OperationalError, StaleDataError, operations.AttendanceError) as error:
        return _sheet(user, first, _failed(error))
    if result is False:
        flash('Este mês foi alterado entretanto. Veja de novo as horas antes de continuar.', 'error')
        return _sheet(user, first, 409)
    flash(message, 'success')
    return redirect(url_for('attendance.sheet', user=user.id if user.id != current_user.id else None, mes=first.strftime('%Y-%m')))


@bp.route('/folha/confirmar', methods=['POST'])
@login_required
def confirm_month():
    user = current_user._get_current_object()
    return _settle(user, lambda first, version: hours.confirm(user, first, version), 'Mês confirmado.')


@bp.route('/folha/fechar', methods=['POST'])
@login_required
@admin_required
def close_month():
    user = db.get_or_404(User, request.form.get('user', type=int) or 0)
    return _settle(user, lambda first, version: hours.close(user, first, current_user, version), 'Mês fechado. Já não se altera sem ser reaberto.')


@bp.route('/folha/reabrir', methods=['POST'])
@login_required
@admin_required
def reopen_month():
    user = db.get_or_404(User, request.form.get('user', type=int) or 0)
    return _settle(user, lambda first, version: hours.reopen(user, first, version), 'Mês reaberto. A pessoa tem de o confirmar de novo.')


@bp.route('/saldo')
@login_required
def balance():
    """Every month of a year and the hours accumulated since January."""
    number = request.args.get('ano', type=int) or today().year
    if not 1900 <= number <= 9998:
        abort(400)
    user = _selected_user()
    months = hours.year(user, number)
    return render_template('attendance/balance.html', user=user, users=people.reviewable(current_user), year=number, months=months, zero=hours.NONE, since=months[0].since if months else None)


@bp.route('/equipa')
@login_required
def team():
    """Hours, extra hours and state of the month for everyone this person decides about."""
    members = _may_see_team()
    first, following = parse_month(request.args.get('mes'))
    rows = hours.team(members, first)
    return render_template('attendance/team.html', rows=rows, first=first, following=following, prev_month=(first-timedelta(days=1)).strftime('%Y-%m'), next_month=following.strftime('%Y-%m'),
                           confirmed=sum(1 for row in rows if row.closure and row.closure.status == MonthClosure.CONFIRMED
                                         and not row.points and not row.person.anonymised_at), over=following <= today())


@bp.route('/equipa/exportar')
@login_required
def export_team():
    members = _may_see_team()
    first, _following = parse_month(request.args.get('mes'))
    header = [_(label) for label in ('Colaborador', 'Horas trabalhadas', 'Horas previstas', 'Saldo', 'Extra em dias de trabalho', 'Extra em dias de descanso', 'Estado')]
    return csv_response(f'horas-{first:%Y-%m}', header, (
        [csv_text(row.person.name), *(f'{value.total_seconds() / 3600:.2f}'.replace('.', ',') for value in (row.worked, row.expected, row.balance, row.extra, row.rest)),
         _(row.closure.STATES[row.closure.status]) if row.closure else _(MonthClosure.STATES[MonthClosure.OPEN])] for row in hours.team(members, first)))


@bp.route('/equipa/fechar', methods=['POST'])
@login_required
@admin_required
def close_confirmed():
    """Close every month already confirmed. One that cannot be closed does not stop the others."""
    first, closed = _month(), 0
    confirmed = db.session.query(User, MonthClosure.version).join(MonthClosure, MonthClosure.user_id == User.id).filter(
        MonthClosure.month == first, MonthClosure.status == MonthClosure.CONFIRMED, User.anonymised_at.is_(None))
    for user, version in confirmed.order_by(User.id).all():
        try:
            settled = hours.close(user, first, current_user, version)
            db.session.commit()
            if settled:
                closed += 1
            else:
                flash(f"{user.name}: " + _('Este mês foi alterado entretanto. Veja de novo as horas antes de continuar.'), 'error')
        except (IntegrityError, OperationalError, StaleDataError, operations.AttendanceError) as error:
            db.session.rollback()
            flash(f'{user.name}: {error}' if isinstance(error, operations.AttendanceError) else _('Conflito nas picagens. Verifique sobreposições e recarregue a página.'), 'error')
    flash(_('1 mês fechado.') if closed == 1 else _('{n} meses fechados.', n=closed), 'success' if closed else 'info')
    return redirect(url_for('attendance.team', mes=first.strftime('%Y-%m')))


class ClockChangeChoice(ValueError):
    """A repeated local hour needs the administrator to pick an occurrence."""


def _input_instant(field, record):
    value = request.form.get(field, '')
    if field == 'end' and not value:
        return None
    fold = request.form.get(field+'_fold', '')
    if fold not in ('', '0', '1'):
        raise ValueError('Escolha uma ocorrência válida para a hora repetida.')
    try:
        wall_time = datetime.fromisoformat(value)
    except ValueError as error:
        raise ValueError(_('Indique uma data e hora válidas.')) from error
    if not 1900 <= wall_time.year <= 9998:
        raise ValueError(_('Escolha uma data entre 1900 e 9998.'))
    original = getattr(record, field) if record else None
    if original and not fold and wall_time == to_local(original).replace(tzinfo=None, microsecond=0):
        return original  # An unchanged wall time keeps its original DST occurrence and precision.
    label, shown = (_('Entrada') if field == 'start' else _('Saída')), wall_time.strftime('%d/%m/%Y %H:%M')
    try:
        instant = local_to_utc(value, fold=int(fold) if fold else None)
    except NonexistentLocalTime as error:
        raise ValueError(_('{label}: {time} não existe por causa da mudança de hora. Escolha outra hora.',
                           label=label, time=shown)) from error
    except AmbiguousLocalTime as error:
        raise ClockChangeChoice(_('{label}: {time} ocorre duas vezes por causa da mudança de hora. '
                                  'Escolha a primeira ou a segunda ocorrência.', label=label, time=shown)) from error
    if not 1900 <= to_local(instant).year <= 9998:
        raise ValueError(_('Escolha uma data entre 1900 e 9998.'))
    if original and instant == original.replace(microsecond=0):
        return original  # Editing only a note must not silently round clock timestamps.
    return instant


def _submit(record, operation):
    """Pass the submitted times to operation; return (result, status, whether to show the clock-change choice)."""
    clock_change = bool(request.form.get('start_fold') or request.form.get('end_fold'))
    try:
        result = operation(start=_input_instant('start', record), end=_input_instant('end', record),
                           note=request.form.get('note', '').strip(), reason=request.form.get('reason', ''),
                           session_id=record.id if record else None, version=request.form.get('version', type=int))
        db.session.commit()
        return result, 200, clock_change
    except (IntegrityError, OperationalError, StaleDataError, operations.AttendanceError) as error:
        return None, _failed(error), clock_change
    except ValueError as error:
        db.session.rollback()
        flash(str(error), 'error')
        return None, 400, clock_change or isinstance(error, ClockChangeChoice)


@bp.route('/nova', methods=['GET', 'POST'])
@bp.route('/<int:session_id>/editar', methods=['GET', 'POST'])
@login_required
@admin_required
def edit(session_id=None):
    record = db.get_or_404(WorkSession, session_id) if session_id else None
    if record and record.user.anonymised_at:
        abort(404)
    if record and record.voided_at:
        abort(409)
    status, clock_change = 200, False
    if request.method == 'POST':
        saved, status, clock_change = _submit(record, lambda **values: operations.correct(
            current_user.id, request.form.get('user_id', type=int) or 0, **values))
        if saved:
            flash('Picagem guardada com histórico.', 'success')
            return redirect(url_for('attendance.index', user=saved.user_id, mes=to_local(saved.start).strftime('%Y-%m')))
    return render_template('attendance/edit.html', session=record, users=User.query.filter(User.anonymised_at.is_(None)).order_by(User.name).all(),
                           clock_change=clock_change,
                           preselected=(request.form.get('user_id', type=int) if request.method == 'POST' else request.args.get('user', type=int))), status


@bp.route('/pedir', methods=['GET', 'POST'])
@bp.route('/<int:session_id>/pedir', methods=['GET', 'POST'])
@login_required
def propose(session_id=None):
    """An employee's request to correct a record or add a missing one; their team lead or an administrator decides."""
    record = db.get_or_404(WorkSession, session_id) if session_id else None
    if record and record.user_id != current_user.id:
        abort(403)
    if current_user.is_admin:  # Administrators correct records directly.
        return redirect(url_for('attendance.edit', session_id=session_id, user=current_user.id))
    if record and record.voided_at:
        abort(409)
    status, clock_change = 200, False
    if request.method == 'POST':
        saved, status, clock_change = _submit(record, lambda **values: proposals.propose(current_user.id, **values))
        if saved:
            flash('Pedido enviado. A picagem só muda depois de aprovada.', 'success')
            return redirect(url_for('attendance.index', mes=to_local(saved.start).strftime('%Y-%m')))
    return render_template('attendance/request.html', session=record, clock_change=clock_change), status


@bp.route('/pedidos/<int:request_id>/cancelar', methods=['POST'])
@login_required
def withdraw(request_id):
    proposal = db.get_or_404(AttendanceRequest, request_id)
    if proposal.user_id != current_user.id:
        abort(403)
    try:
        proposals.withdraw(proposal, request.form.get('version', type=int))
        db.session.commit()
    except (IntegrityError, OperationalError, StaleDataError, operations.AttendanceError) as error:
        return page(_failed(error))
    flash('Pedido cancelado.', 'success')
    return redirect(url_for('attendance.index', mes=to_local(proposal.start).strftime('%Y-%m')))


@bp.route('/pedidos/<int:request_id>/rever', methods=['POST'])
@login_required
def review(request_id):
    proposal = db.get_or_404(AttendanceRequest, request_id)
    if not proposals.may_decide(current_user, proposal):
        abort(403)
    try:
        proposals.review(current_user.id, proposal, request.form.get('decision'),
                         request.form.get('review_note', '').strip(), request.form.get('version', type=int))
        db.session.commit()
    except (IntegrityError, OperationalError, StaleDataError, operations.AttendanceError) as error:
        status = _failed(error)
        if status == 403:
            abort(403)
        return page(status, people.viewed(current_user, proposal.user_id))
    flash('Pedido aprovado e picagem atualizada.' if proposal.status == AttendanceRequest.APPROVED else 'Pedido rejeitado.', 'success')
    return redirect(url_for('attendance.index', user=proposal.user_id, mes=to_local(proposal.start).strftime('%Y-%m')))


@bp.route('/<int:session_id>/apagar', methods=['GET', 'POST'])
@login_required
@admin_required
def delete(session_id):
    record = db.get_or_404(WorkSession, session_id)
    if record.user.anonymised_at:
        abort(404)
    status = 200
    if request.method == 'POST':
        try:
            operations.void(current_user.id, record, request.form.get('version', type=int), request.form.get('reason', ''))
            db.session.commit()
            flash('Picagem anulada. O registo e o histórico foram preservados.', 'success')
            return redirect(url_for('attendance.index', user=record.user_id, mes=to_local(record.start).strftime('%Y-%m')))
        except (IntegrityError, OperationalError, StaleDataError, operations.AttendanceError) as error:
            status = _failed(error)
    return render_template('attendance/void.html', session=record), status


@bp.route('/<int:session_id>/historico')
@login_required
@admin_required
def history(session_id):
    record = db.get_or_404(WorkSession, session_id)
    events = AttendanceAudit.query.options(db.joinedload(AttendanceAudit.actor)).filter_by(session_id=record.id).order_by(AttendanceAudit.id).all()
    ids = {snapshot.get('user_id') for event in events for snapshot in (event.before or {}, event.after or {})}
    names = {user.id: user.name for user in User.query.filter(User.id.in_(ids - {None}))} if ids - {None} else {}
    response = Response(render_template('attendance/history.html', session=record, events=events, names=names))
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.app_template_filter('attendance_local')
def attendance_local(value):
    return to_local(value) if value else None


@bp.app_template_filter('attendance_input')
def attendance_input(value):
    return to_local(value).strftime('%Y-%m-%dT%H:%M:%S') if value else ''


@bp.after_app_request
def attendance_no_store(response):
    if request.blueprint in {'attendance', 'dashboard'}:
        response.headers['Cache-Control'] = 'no-store'
    return response
