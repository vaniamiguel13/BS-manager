from datetime import timedelta

from sqlalchemy import select
from .. import db, history
from ..i18n import gettext as _
from ..models import AttendanceAudit, MonthClosure, Notification, User, WorkSession
from ..attendance_time import period_bounds, split_sessions, to_local, utc_now
from ..utils import MONTHS
from . import notices


class AttendanceError(ValueError):
    def __init__(self, message, status_code=409):
        super().__init__(_(message))
        self.status_code = status_code


def snapshot(record):
    return {key: (value.isoformat() if value is not None and key in {'start', 'end', 'voided_at'} else value)
            for key in ('user_id', 'start', 'end', 'note', 'voided_at', 'version', 'edited_by_id', 'break_after')
            for value in [getattr(record, key)]}


def lock_users(*ids, reviewer_id=None):
    # Accounts are never deleted or rekeyed. FOR NO KEY UPDATE serialises competing account/user
    # mutations while allowing foreign-key checks (FOR KEY SHARE) from audit, closure and history
    # rows referencing another locked account to proceed without deadlocking on PostgreSQL.
    if reviewer_id is not None:
        ids = (*ids, reviewer_id)
    users = db.session.execute(select(User).where(User.id.in_(sorted(set(ids))))
                               .order_by(User.id).with_for_update(key_share=True)
                               .execution_options(populate_existing=True)).scalars().all()
    if len(users) != len(set(ids)):
        raise AttendanceError('Colaborador inválido.', 400)


def sessions_between(user_id, first, following, voided=False):
    start, end = period_bounds(first, following)
    query = WorkSession.query.options(db.joinedload(WorkSession.edited_by)).filter(WorkSession.user_id == user_id, WorkSession.start < end,
                                     db.or_(WorkSession.end.is_(None), WorkSession.end > start))
    if voided:
        query = query.filter(db.or_(WorkSession.end > start, db.and_(WorkSession.end.is_(None), WorkSession.voided_at > start)))
    query = query.filter(WorkSession.voided_at.is_not(None) if voided else WorkSession.voided_at.is_(None))
    return query.order_by(WorkSession.start).all()


def slices_between(user_id, first, following, at=None):
    return split_sessions(sessions_between(user_id, first, following), first, following, at=at)


def keep_closed(user_id, first, last, error=AttendanceError):
    """Refuse a change to a closed month. A month that was only confirmed loses its confirmation instead, because
    its hours are no longer the ones confirmed. The person must be locked."""
    for item in MonthClosure.query.filter(MonthClosure.user_id == user_id, MonthClosure.month >= first.replace(day=1), MonthClosure.month <= last).order_by(MonthClosure.month):
        if item.is_closed:
            raise error(_('{month} de {year} está fechado. Um administrador tem de o reabrir primeiro.', month=_(MONTHS[item.month.month - 1]), year=item.month.year), 409)
        reopen(item)


def reopen(item):
    """The hours of this month may change again, so whoever confirmed them has to do it once more."""
    if item.is_open:
        return
    item.status, item.confirmed_at, item.closed_at, item.closed_by_id = MonthClosure.OPEN, None, None, None
    history.record('reabriu', item)
    notices.settle(f'confirmed:{item.user_id}:{item.month:%Y-%m}')
    notices.tell([db.session.get(User, item.user_id)], Notification.DECISION, f'reopened:{item.month:%Y-%m}', 'As horas de {month} mudaram ou foram reabertas. Confirme-as de novo.', 'attendance.sheet',
                 {'mes': f'{item.month:%Y-%m}'}, month=f'{item.month:%m/%Y}')


def _days(record):
    """The first and last local day of an interval."""
    last = record.end - timedelta(microseconds=1) if record.end else utc_now()
    return to_local(record.start).date(), to_local(last).date()


def record_audit(record, actor_id, action, reason, before):
    db.session.flush()
    db.session.add(AttendanceAudit(session_id=record.id, actor_id=actor_id, action=action,
                                   reason=reason, before=before, after=snapshot(record)))
    db.session.flush()


def clock_in(user_id, note=''):
    lock_users(user_id)
    record = WorkSession.query.filter_by(user_id=user_id, end=None, voided_at=None).first()
    if record:
        return record, False
    record = WorkSession(user_id=user_id, start=utc_now(), note=note[:255])
    db.session.add(record)
    record_audit(record, user_id, 'clock-in', 'Entrada registada pelo colaborador.', None)
    return record, True


def on_break(user):
    """The interval that ended for a break today, when the person did not come back yet."""
    if user.open_session():
        return None
    latest = WorkSession.query.filter(WorkSession.user_id == user.id, WorkSession.voided_at.is_(None)).order_by(WorkSession.start.desc()).first()
    return latest if latest and latest.break_after and to_local(latest.end).date() == to_local(utc_now()).date() else None


def clock_out(user_id, note='', pause=False):
    """End the open interval, for the day or only for a break. During a break it ends the day."""
    lock_users(user_id)
    record = WorkSession.query.filter_by(user_id=user_id, end=None, voided_at=None).first()
    if not record:
        record = None if pause else on_break(db.session.get(User, user_id))
        if record:
            before = snapshot(record)
            record.break_after = False
            record_audit(record, user_id, 'clock-out', 'Dia terminado durante uma pausa.', before)
        return record
    before = snapshot(record)
    end = utc_now()
    if end <= record.start:
        raise AttendanceError('A saída tem de ser posterior à entrada.', 400)
    record.end = end
    record.break_after = pause
    if note:
        record.note = (' | '.join(filter(None, [record.note, note])))[:255]
    record_audit(record, user_id, 'break' if pause else 'clock-out', 'Pausa iniciada pelo colaborador.' if pause else 'Saída registada pelo colaborador.', before)
    return record


def correct(actor_id, user_id, start, end, note, reason, session_id=None, version=None):
    reason = reason.strip()
    if not reason or len(reason) > 500:
        raise AttendanceError('Indique um motivo de correção (até 500 caracteres).', 400)
    if end is not None and end <= start:
        raise AttendanceError('A saída tem de ser posterior à entrada.', 400)
    if max(start, end or start) > utc_now():
        # A future entry would also stop the employee from clocking in or out until that date.
        raise AttendanceError('A picagem não pode ser no futuro. Se o colaborador ainda estiver a trabalhar, deixe a saída vazia.', 400)
    record = db.session.get(WorkSession, session_id) if session_id else None
    if session_id and record is None:
        raise AttendanceError('Picagem inexistente.')
    lock_users(user_id, *([record.user_id] if record else []))
    if db.session.get(User, user_id, populate_existing=True).anonymised_at or (record and db.session.get(User, record.user_id, populate_existing=True).anonymised_at):
        raise AttendanceError('Colaborador inválido.', 404)
    if record:
        db.session.refresh(record, with_for_update=True)
        if record.voided_at or version != record.version:
            raise AttendanceError('A picagem foi alterada. Recarregue a página antes de guardar.')
    before = snapshot(record) if record else None
    if record is None:
        record = WorkSession()
        db.session.add(record)
    if before:
        keep_closed(record.user_id, *_days(record))
    record.user_id, record.start, record.end = user_id, start, end
    with db.session.no_autoflush:  # The new interval is complete only after the lines below.
        keep_closed(user_id, *_days(record))
    record.note, record.edited_by_id = note[:255], actor_id
    if before:
        record.version += 1
    record_audit(record, actor_id, 'correct' if before else 'manual', reason, before)
    _tell(record, actor_id, 'A sua picagem foi corrigida: {date}' if before else 'Foi registada uma picagem sua: {date}')
    return record


def _tell(record, actor_id, text):
    """Nobody's hours change without that person knowing."""
    if actor_id != record.user_id:
        day = to_local(record.start)
        notices.tell([db.session.get(User, record.user_id)], Notification.DECISION, f'attendance:{record.id}', text, 'attendance.index', {'mes': f'{day:%Y-%m}'}, date=notices.on_day(day))


def void(actor_id, record, version, reason):
    reason = reason.strip()
    if not reason or len(reason) > 500:
        raise AttendanceError('Indique um motivo de anulação (até 500 caracteres).', 400)
    lock_users(record.user_id)
    if db.session.get(User, record.user_id, populate_existing=True).anonymised_at:
        raise AttendanceError('Colaborador inválido.', 404)
    db.session.refresh(record, with_for_update=True)
    if record.voided_at or version != record.version:
        raise AttendanceError('A picagem foi alterada. Recarregue a página.')
    keep_closed(record.user_id, *_days(record))
    before = snapshot(record)
    record.voided_at = utc_now()
    record.edited_by_id = actor_id
    record_audit(record, actor_id, 'void', reason, before)
    _tell(record, actor_id, 'A sua picagem foi anulada: {date}')
