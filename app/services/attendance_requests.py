"""Attendance corrections proposed by employees and applied when their team lead or an administrator approves."""
from .. import db
from ..attendance_time import to_local, utc_now
from ..models import AttendanceRequest, Notification, StaffRecord, User, WorkSession
from . import notices
from .attendance import AttendanceError, correct, lock_users


def may_decide(actor, proposal):
    return actor.is_admin or actor.leads(proposal.user)


def waiting(actor):
    """Requests this person decides."""
    found = AttendanceRequest.query.filter_by(status=AttendanceRequest.PENDING).filter(AttendanceRequest.user.has(anonymised_at=None)).options(
        db.joinedload(AttendanceRequest.user).joinedload(User.record), db.joinedload(AttendanceRequest.session)).order_by(AttendanceRequest.id)
    if not actor.is_admin:
        found = found.join(StaffRecord, StaffRecord.user_id == AttendanceRequest.user_id).filter(StaffRecord.manager_id == actor.id, AttendanceRequest.user.has(active=True))
    return found.all()


def _check_free(user_id, start, end, session_id):
    if WorkSession.query.filter(WorkSession.user_id == user_id, WorkSession.voided_at.is_(None),
                                WorkSession.id != (session_id or 0), WorkSession.start < end,
                                db.or_(WorkSession.end.is_(None), WorkSession.end > start)).first():
        raise AttendanceError('O período indicado sobrepõe-se a outra picagem.')


def propose(user_id, start, end, note, reason, session_id=None, version=None):
    reason = reason.strip()
    if not reason or len(reason) > 400:
        raise AttendanceError('Indique o motivo do pedido (até 400 caracteres).', 400)
    if end is None:
        raise AttendanceError('Indique a hora de saída.', 400)
    if end <= start:
        raise AttendanceError('A saída tem de ser posterior à entrada.', 400)
    if end > utc_now():
        raise AttendanceError('A picagem não pode ser no futuro.', 400)
    note = note[:255]
    lock_users(user_id)
    if session_id:
        record = WorkSession.query.filter_by(id=session_id, user_id=user_id).populate_existing().with_for_update().first()
        if record is None or record.voided_at or version != record.version:
            raise AttendanceError('A picagem foi alterada. Recarregue a página antes de guardar.')
        if record.end is None:
            raise AttendanceError('Registe a saída antes de pedir a correção.')
        if (start, end, note) == (record.start, record.end, record.note or ''):
            raise AttendanceError('Altere a entrada, a saída ou a nota antes de enviar o pedido.', 400)
    _check_free(user_id, start, end, session_id)
    pending = AttendanceRequest.query.filter_by(user_id=user_id, status=AttendanceRequest.PENDING)
    if session_id and pending.filter_by(session_id=session_id).first():
        raise AttendanceError('Já existe um pedido pendente para esta picagem.')
    if pending.filter(AttendanceRequest.start < end, AttendanceRequest.end > start).first():
        raise AttendanceError('Já existe um pedido pendente para este período.')
    proposal = AttendanceRequest(user_id=user_id, session_id=session_id, session_version=version if session_id else None,
                                 start=start, end=end, note=note, reason=reason)
    db.session.add(proposal)
    db.session.flush()
    notices.correction_requested(db.session.get(User, user_id), proposal)
    return proposal


def _lock_pending(proposal, version, reviewer_id=None):
    lock_users(proposal.user_id, reviewer_id=reviewer_id)
    db.session.refresh(proposal, with_for_update=True)
    if proposal.status != AttendanceRequest.PENDING or version != proposal.version:
        raise AttendanceError('Este pedido já foi tratado. Recarregue a página.')


def withdraw(proposal, version):
    _lock_pending(proposal, version)
    proposal.status = AttendanceRequest.CANCELLED
    notices.settle(f'correction:{proposal.id}')


def review(actor_id, proposal, decision, note, version):
    if decision not in ('aprovar', 'rejeitar') or len(note) > 500:
        raise AttendanceError('Decisão ou nota inválida.', 400)
    _lock_pending(proposal, version, actor_id)
    if db.session.get(User, proposal.user_id, populate_existing=True).anonymised_at:
        raise AttendanceError('Colaborador inválido.', 404)
    actor = db.session.get(User, actor_id)
    if not actor.active or not may_decide(actor, proposal):
        raise AttendanceError('Não tem permissão para rever pedidos.', 403)
    if decision == 'aprovar':
        if proposal.is_stale:
            raise AttendanceError('A picagem foi alterada depois deste pedido, por isso já não pode ser aprovado.')
        _check_free(proposal.user_id, proposal.start, proposal.end, proposal.session_id)
        # Same path, checks and immutable history as a correction made directly.
        record = correct(actor_id, proposal.user_id, proposal.start, proposal.end, proposal.note,
                         'Pedido do colaborador: ' + proposal.reason,
                         session_id=proposal.session_id, version=proposal.session_version)
        proposal.session_id = record.id
    proposal.status = AttendanceRequest.APPROVED if decision == 'aprovar' else AttendanceRequest.REJECTED
    proposal.reviewer_id, proposal.reviewed_at, proposal.review_note = actor_id, utc_now(), note
    notices.settle(f'correction:{proposal.id}')
    if actor_id != proposal.user_id:
        day = to_local(proposal.start)
        # Approvals share the correction key so one decision is told once; rejections keep their own key.
        key = f'attendance:{proposal.session_id}' if decision == 'aprovar' else f'correction-decision:{proposal.id}'
        notices.tell([proposal.user], Notification.DECISION, key, 'A correção da picagem foi aprovada: {date}' if decision == 'aprovar' else 'A correção da picagem foi rejeitada: {date}',
                     'attendance.index', {'mes': f'{day:%Y-%m}'}, date=notices.on_day(day))
