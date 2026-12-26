import re

from flask import Blueprint, abort, redirect, render_template, request, url_for
from ..i18n import flash, gettext as _
from flask_login import current_user, login_required, login_user
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError

from .. import db, files, history
from ..csv_files import csv_response, csv_text
from ..forms import EMAIL
from ..models import AreaAccess, LeaveAllowance, LeaveRequest, Training, User, WorkSession
from ..services import accounts, authentication, hours, leave, notices, people, personal, settings, two_step
from ..utils import admin_required, full_url, parse_date, parse_hours, today
from .customers import IMPORT_BYTES, read_import

bp = Blueprint('admin', __name__, url_prefix='/admin')


@bp.route('/utilizadores')
@login_required
@admin_required
def users():
    year = today().year
    working = {record.user_id: record for record in WorkSession.query.join(User, WorkSession.user_id == User.id)
               .filter(WorkSession.end.is_(None), WorkSession.voided_at.is_(None), User.anonymised_at.is_(None))}
    found = User.query.order_by(User.active.desc(), User.name).all()
    return render_template('admin/users.html', working=working, users=found, year=year, balances=leave.balances(found, year),
                           waiting=sum(user.active and not user.has_password for user in found))


def _account(user):
    """What the history keeps about an account. Of the name, email and password it only says that they changed."""
    return {**{name: getattr(user, name) for name in ('is_admin', 'active', 'left_on', 'vacation_days', 'working_weekdays', 'daily_minutes', 'color')},
            **{f'area_{area}': next((access.level for access in user.areas if access.area == area), None) for area in AreaAccess.AREAS},
            'allowances': ', '.join(f'{item.year}: {item.days}' for item in LeaveAllowance.query.filter_by(user_id=user.id).order_by(LeaveAllowance.year))}


@bp.route('/utilizadores/novo', methods=['GET', 'POST'])
@bp.route('/utilizadores/<int:user_id>', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_user(user_id=None):
    user = db.get_or_404(User, user_id) if user_id else None
    if user and user.anonymised_at:
        abort(404)
    status = 200
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        is_admin, active = bool(request.form.get('is_admin')), bool(request.form.get('active'))
        color = request.form.get('color', user.color if user else '#3b82f6')
        weekdays = request.form.getlist('working_weekdays') if 'schedule_present' in request.form else (user.working_weekdays if user else '0,1,2,3,4').split(',')
        left_on = parse_date(request.form.get('left_on'))
        errors = []
        try:
            vacation_days = int(request.form.get('vacation_days', ''))
            if not 0 <= vacation_days <= 366:
                raise ValueError
        except ValueError:
            vacation_days = 0
            errors.append('Indique um direito anual entre 0 e 366 dias.')
        allowance_year = request.form.get('allowance_year', '').strip()
        allowance_days = request.form.get('allowance_days', '').strip()
        override = None
        if allowance_days:
            try:
                override = (int(allowance_year), int(allowance_days))
                if not 1900 <= override[0] <= 9998 or not 0 <= override[1] <= 366:
                    raise ValueError
            except ValueError:
                errors.append('Indique um ano e saldo anual válidos.')
        removed_years = set(request.form.getlist('remove_allowance', type=int))
        if override and override[0] in removed_years:
            errors.append('Escolha entre alterar e remover o direito do mesmo ano.')
        if not name or len(name) > 120 or len(email) > 255 or not EMAIL.fullmatch(email):
            errors.append('Indique um nome e email válidos.')
        if request.form.get('left_on') and (left_on is None or not 1900 <= left_on.year <= 9998):
            errors.append('Indique uma data válida.')
        if password and not 12 <= len(password) <= 1024:
            errors.append('A palavra-passe deve ter entre 12 e 1024 caracteres.')
        if not weekdays or any(day not in tuple(str(i) for i in range(7)) for day in weekdays):
            errors.append('Selecione pelo menos um dia de trabalho válido.')
        try:
            daily_minutes = round(60 * parse_hours(request.form['daily_hours'])) if 'daily_hours' in request.form else user.daily_minutes if user else settings.get(settings.DAILY_MINUTES)
        except ValueError:
            daily_minutes = 0
        if not 1 <= daily_minutes <= 1440:
            errors.append('Indique as horas por dia como 8 ou 7:30.')
        if not re.fullmatch(r'#[0-9a-fA-F]{6}', color):
            errors.append('Escolha uma cor válida.')
        if user and user.id == current_user.id and (not is_admin or not active):
            errors.append('Não pode remover o seu próprio acesso de administrador.')
        levels = {area: request.form.get('area_' + area, '') for area in AreaAccess.AREAS} if 'areas_present' in request.form else None
        if levels and any(level not in ('', AreaAccess.VIEW, AreaAccess.EDIT) for level in levels.values()):
            errors.append('Escolha um acesso válido para cada área.')
        if errors:
            for error in errors: flash(error, 'error')
            status = 400
        else:
            try:
                # One common lock in ascending id order serializes account administration
                # and protects the final administrator even during competing edits.
                scope = db.or_(User.is_admin.is_(True), User.id == user.id) if user else User.is_admin.is_(True)
                db.session.execute(select(User).where(scope).order_by(User.id).with_for_update(key_share=True).execution_options(populate_existing=True)).all()
                if user and user.anonymised_at:
                    db.session.rollback()
                    abort(404)
                clash = User.query.filter(User.email == email, User.id != (user.id if user else 0)).first()
                if clash:
                    raise ValueError('Já existe um utilizador com esse email.')
                if user and user.active and user.is_admin and not (active and is_admin) and User.query.filter_by(active=True, is_admin=True).count() <= 1:
                    raise ValueError('Tem de manter pelo menos um administrador ativo.')
                if user and override and override[1] < user.vacation_needed(override[0]):
                    raise ValueError('O direito anual não pode ser inferior aos dias já reservados.')
                if user:
                    requests_ = LeaveRequest.query.filter(LeaveRequest.user_id == user.id,
                        LeaveRequest.kind == 'ferias', LeaveRequest.status.in_(('pendente','aprovado'))).all()
                    years = {year for record in requests_ for year in range(record.start_date.year, record.end_date.year+1)}
                    for year in years:
                        if (override and override[0] == year) or (year not in removed_years and db.session.get(LeaveAllowance, (user.id, year))):
                            continue
                        if vacation_days < user.vacation_needed(year):
                            raise ValueError(_('O direito anual não cobre os dias reservados em {year}.', year=year))
                before = _account(user) if user else None
                private = [name for name, value in (('name', name), ('email', email)) if user and getattr(user, name) != value] + ['password'] * bool(user and password)
                stamp = user.session_token if user else None
                if user is None:
                    user = User(password_hash='')
                    db.session.add(user)
                elif (user.email, user.active, user.is_admin) != (email, active, is_admin):
                    user.end_sessions()
                user.name, user.email, user.is_admin, user.active = name, email, is_admin, active
                user.vacation_days, user.working_weekdays, user.color = vacation_days, ','.join(sorted(set(weekdays))), color
                user.daily_minutes = daily_minutes
                # Personal data is kept for some years after this day.
                user.left_on = None if active else left_on or user.left_on or today()
                if password:
                    user.set_password(password)
                db.session.flush()
                if password:
                    authentication.allow_again(user)
                if override:
                    allowance = db.session.get(LeaveAllowance, (user.id, override[0]))
                    if allowance is None:
                        allowance = LeaveAllowance(user_id=user.id, year=override[0])
                        db.session.add(allowance)
                    allowance.days = override[1]
                for year in removed_years:
                    allowance = db.session.get(LeaveAllowance, (user.id, year))
                    if allowance:
                        db.session.delete(allowance)
                if levels is not None:
                    user.areas = [AreaAccess(user_id=user.id, area=area, level=level) for area, level in levels.items() if level]
                db.session.flush()
                after = _account(user)
                changed = {name: [history.plain(before[name]) if before else None, history.plain(value)] for name, value in after.items() if (value != before[name] if before else value)}
                if before is None:
                    history.record('criou', user, {name: value for name, value in changed.items() if name.startswith(('is_admin', 'area_'))})
                elif changed or private:
                    history.record('alterou', user, dict.fromkeys(private) | changed)
                if before and any(name in changed for name in after if name.startswith(('is_admin', 'active', 'area_'))):
                    notices.start_over(user, reset_reviews='active' in changed or 'is_admin' in changed)
                    if 'active' in changed:
                        notices.reassign_reviews(user)
                        reports = people.team(user)
                        for member in reports:
                            notices.reassign_reviews(member)
                        if user.active:
                            loans = [f'loan:{loan.id}' for loan in people.holding(user)]
                            notices.settle(*loans, *(f'lead:{member.id}' for member in reports))
                        else:
                            certs = [f'certificate:{item.id}' for item in Training.query.filter_by(user_id=user.id)]
                            notices.settle(f'contract:{user.id}', f'probation:{user.id}', f'lead:{user.id}', *certs)
                if before and ('active' in changed or 'left_on' in changed):
                    until = personal.kept_until(user)
                    if until is None or until >= today():
                        notices.settle(f'retention:{user.id}')
                if before and changed.keys() & {'daily_minutes', 'working_weekdays', 'left_on'}:
                    hours.recheck_confirmed(user)
                still_open = None if active else user.open_session()
                db.session.commit()
                if user.id == current_user.id and user.session_token != stamp:
                    login_user(authentication.start(user.id, user.session_token), fresh=True)
                flash('Utilizador guardado. Alterações de acesso/palavra-passe revogam sessões anteriores.', 'success')
                if still_open:
                    flash(_('{name} ainda tem uma picagem em aberto. Edite-a em Picagens para indicar a hora de saída.', name=user.name), 'info')
                return redirect(url_for('admin.users') if user.has_password or not user.active else url_for('admin.links'))
            except (ValueError, IntegrityError, OperationalError) as error:
                db.session.rollback()
                if user_id is None:
                    user = None  # The new account was not created; show the creation form again.
                flash(str(error) if isinstance(error, ValueError) else 'Conflito ao guardar. Recarregue a página.', 'error')
                status = 400 if isinstance(error, ValueError) else 409
    return render_template('admin/user_edit.html', user=user,
        areas=AreaAccess.AREAS, levels={access.area: access.level for access in user.areas} if user else {},
        default_vacation_days=settings.get(settings.VACATION_DAYS), default_minutes=settings.get(settings.DAILY_MINUTES), years=settings.get(settings.RETENTION_YEARS),
        allowances=LeaveAllowance.query.filter_by(user_id=user.id).order_by(LeaveAllowance.year).all() if user else []), status


# ── First sign-in, forgotten passwords and lost phones ──

@bp.route('/utilizadores/ligacoes')
@login_required
@admin_required
def links():
    """One link for each person who has not chosen a password yet. Making them again changes nothing."""
    return _links(User.query.filter(User.active, User.password_hash == '').order_by(User.name).all())


def _links(users):
    found = [(user, full_url('auth.choose_password', token=authentication.link_token(user))) for user in users]
    return render_template('admin/links.html', links=found, days=authentication.LINK_DAYS)


def _other_account(user_id):
    user = db.session.get(User, user_id, with_for_update={'key_share': True}, populate_existing=True) or abort(404)
    if not user.active or user.id == current_user.id:
        abort(409)
    return user


@bp.route('/utilizadores/<int:user_id>/ligacao', methods=['POST'])
@login_required
@admin_required
def new_link(user_id):
    """For someone who forgot the password. The present one keeps working until another is chosen."""
    user = _other_account(user_id)
    history.record('convidou', user)
    db.session.commit()
    return _links([user])


@bp.route('/utilizadores/<int:user_id>/dois-passos', methods=['POST'])
@login_required
@admin_required
def reset_two_step(user_id):
    """For someone who lost the phone and the recovery codes."""
    user = _other_account(user_id)
    if user.two_step_since or user.two_step_salt:
        was_on = user.two_step_since is not None
        two_step.turn_off(user)
        user.end_sessions()
        if was_on:
            history.record('alterou', user, {'two_step': [True, False]})
        db.session.commit()
    flash('Entrada em dois passos desativada. A pessoa volta a entrar só com a palavra-passe.', 'success')
    return redirect(url_for('admin.edit_user', user_id=user.id))


# ── Import ──

@bp.route('/utilizadores/importar', methods=['GET', 'POST'])
@login_required
@admin_required
@files.accepts_upload(2 * IMPORT_BYTES)
def import_file():
    form, items, text, confirmed = read_import(accounts.read_import, people.lock_team)
    if confirmed:
        created = accounts.save_import(items)
        db.session.commit()
        flash(_('Contas criadas: {n}. Envie a cada pessoa a sua ligação para escolher a palavra-passe.', n=created), 'success')
        return redirect(url_for('admin.links'))
    return render_template('admin/import.html', form=form, items=items, text=text), 200 if items is not None else form.status


@bp.route('/utilizadores/importar/modelo')
@login_required
@admin_required
def import_template():
    example = ['Ana Exemplo', 'ana@example.com', _('Investigadora'), _('Investigação'), '+351 912 345 678', current_user.email, '2026-03-01', '22', '8']
    return csv_response('modelo-equipa', [_(name) for name in accounts.COLUMNS], [[csv_text(cell) for cell in example]])
