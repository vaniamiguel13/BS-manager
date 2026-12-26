"""Transactional leave requests, reserved balances and retained decisions."""
from datetime import date
from types import SimpleNamespace

from .. import db
from ..holidays import holidays
from ..i18n import gettext as _
from ..attendance_time import utc_now
from ..models import LeaveAllowance, LeaveAudit, LeaveCarryover, LeaveRequest, Notification, StaffRecord, User
from ..utils import today, now
from . import notices, settings
from .attendance import keep_closed, lock_users

ACTIVE = (LeaveRequest.PENDING, LeaveRequest.APPROVED)
# What the person is told after somebody else decides.
ANSWERS = {'aprovar': 'A sua ausência foi aprovada: {period}', 'rejeitar': 'A sua ausência foi rejeitada: {period}', 'cancelar': 'A sua ausência foi cancelada: {period}'}


class LeaveError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(_(message))
        self.status = status


def snapshot(record):
    return {key: value.isoformat() if isinstance(value, date) else value for key in
            ('user_id', 'kind', 'start_date', 'end_date', 'half', 'reason', 'status', 'reviewer_id',
             'reviewed_at', 'review_note', 'working_weekdays', 'version')
            for value in (getattr(record, key),)}


def audit(record, actor_id, action, before):
    db.session.flush()
    db.session.add(LeaveAudit(leave_id=record.id, actor_id=actor_id, action=action,
                             before=before, after=snapshot(record), recorded_at=utc_now()))
    db.session.flush()


def validate_active(record, user=None):
    user = user if user is not None else record.user
    others = [other for other in LeaveRequest.query.filter(LeaveRequest.user_id == record.user_id,
        LeaveRequest.status.in_(ACTIVE), LeaveRequest.id != (record.id or 0))
        if other.is_remote == record.is_remote]  # Someone working remotely can still be absent.
    if any(other.overlaps(record.start_date, record.end_date, record.half) for other in others):
        raise LeaveError('Já existe um pedido ativo que se sobrepõe a estas datas.', 409)
    if record.kind == 'ferias':
        taken = [record, *(other for other in others if other.kind == 'ferias')]
        for year in range(record.start_date.year, record.end_date.year + 1):
            used, limit, carried = sum(item.working_days(year) for item in taken), user.entitlement(year), user.carryover(year)
            if carried:
                # Only days taken until its date can use what was carried over.
                limit += min(carried.days, sum(item.working_days(year, carried.until) for item in taken))
                if used > limit and used <= user.entitlement(year) + carried.days:
                    raise LeaveError(_('O saldo de férias de {year} não chega para este pedido: os dias transitados só podem ser gozados até {date}.', year=year,
                                       date=carried.until.strftime('%d/%m/%Y')), 409)
            if used > limit:
                raise LeaveError(_('O saldo de férias de {year} não chega para este pedido.', year=year), 409)


def draft(user, kind, start, end, reason='', half=None):
    """Validate an unsaved request for preview or transactional submission."""
    if kind not in LeaveRequest.KINDS or start is None or end is None or end < start:
        raise LeaveError('Indique um tipo e um período válidos.')
    if start.year < 1900:  # A year typed as "26" arrives as 0026.
        raise LeaveError('Indique o ano com quatro algarismos.')
    if end.year > 9998 or (end - start).days > 730:
        raise LeaveError('O período não pode ultrapassar dois anos.')
    if len(reason) > 500:
        raise LeaveError('O motivo não pode ultrapassar 500 caracteres.')
    if half and (half not in LeaveRequest.HALVES or start != end):
        raise LeaveError('Meio dia só pode ser pedido para um único dia.')
    record = LeaveRequest(user_id=user.id, kind=kind, start_date=start, end_date=end, half=half or None,
                          reason=reason, status=LeaveRequest.PENDING,
                          working_weekdays=user.working_weekdays)
    # Avoid autoflush of an incomplete/new request during balance queries.
    with db.session.no_autoflush:
        if not record.working_days():
            raise LeaveError('O período escolhido não inclui dias de trabalho configurados.')
        validate_active(record, user)
    return record


def create(user_id, kind, start, end, reason, actor=None, half=None):
    """Submit a request; one filed by an administrator for someone else is approved straight away."""
    on_behalf = actor is not None and actor.id != user_id
    if on_behalf and not actor.is_admin:
        raise LeaveError('Não tem permissão para registar ausências de outra pessoa.', 403)
    actor_id = actor.id if on_behalf else user_id
    lock_users(user_id, reviewer_id=actor_id if on_behalf else None)
    user = db.session.get(User, user_id, populate_existing=True)
    if user is None or user.anonymised_at:
        raise LeaveError('Colaborador inválido.', 404)
    record = draft(user, kind, start, end, reason, half)
    record.user = user
    db.session.add(record)
    audit(record, actor_id, 'request', None)
    if on_behalf:
        transition(actor, record, 'aprovar')
        _answer(record, 'Foi registada uma ausência sua: {period}')
    else:
        notices.leave_requested(user, record)
    return record


def _answer(record, text):
    notices.tell([record.user], Notification.DECISION, f'leave-answer:{record.id}', text, 'leave.index', {'ano': record.start_date.year}, period=notices.period(record.start_date, record.end_date))


def may_decide(actor, record):
    """Administrators decide everything. A team lead decides for their own team, except medical leave."""
    return actor.is_admin or (record.kind != LeaveRequest.MEDICAL and actor.leads(record.user))


def waiting(actor):
    """Pending requests this person decides or, for the medical leave of their team, only needs to know about."""
    found = LeaveRequest.query.filter_by(status=LeaveRequest.PENDING).filter(LeaveRequest.user.has(anonymised_at=None)).options(db.joinedload(LeaveRequest.user).joinedload(User.record)).order_by(LeaveRequest.start_date, LeaveRequest.id)
    if not actor.is_admin:
        found = found.join(StaffRecord, StaffRecord.user_id == LeaveRequest.user_id).filter(StaffRecord.manager_id == actor.id, LeaveRequest.user.has(active=True))
    return found.all()


def balances(people, year):
    """{user_id: (entitlement, used, balance)} for several people at once, using a fixed number of queries."""
    if not people:
        return {}
    ids, day = [person.id for person in people], today()
    allowances = {item.user_id: item.days for item in LeaveAllowance.query.filter(LeaveAllowance.user_id.in_(ids), LeaveAllowance.year == year)}
    carryovers = {item.user_id: item for item in LeaveCarryover.query.filter(LeaveCarryover.user_id.in_(ids), LeaveCarryover.year == year)}
    taken = {}
    for item in LeaveRequest.query.filter(LeaveRequest.user_id.in_(ids), LeaveRequest.kind == 'ferias', LeaveRequest.status.in_(ACTIVE),
                                          LeaveRequest.start_date <= date(year, 12, 31), LeaveRequest.end_date >= date(year, 1, 1)):
        taken.setdefault(item.user_id, []).append(item)
    result = {}
    for person in people:
        entitlement = allowances.get(person.id, person.vacation_days)
        items = taken.get(person.id, ())
        used = sum(item.working_days(year) for item in items)
        carried = carryovers.get(person.id)
        extra = 0 if carried is None else carried.days if day <= carried.until else min(carried.days, sum(item.working_days(year, carried.until) for item in items))
        result[person.id] = SimpleNamespace(entitlement=entitlement, used=used, balance=entitlement + extra - used)
    return result


def _approved(first, last):
    return LeaveRequest.query.filter(LeaveRequest.status == LeaveRequest.APPROVED, LeaveRequest.kind != LeaveRequest.REMOTE,
                                     LeaveRequest.user.has(active=True), LeaveRequest.start_date <= last,
                                     LeaveRequest.end_date >= first).options(db.joinedload(LeaveRequest.user)).all()


def reviews(actor):
    """Review cards share one list of absences and one balance calculation per requested year."""
    pending = [(item, may_decide(actor, item)) for item in waiting(actor)]
    decisions = [item for item, decides in pending if decides and not item.is_remote]
    approved = _approved(min(item.start_date for item in decisions), max(item.end_date for item in decisions)) if decisions else []
    people = {}
    for item in decisions:
        if item.kind == 'ferias':
            people.setdefault(item.start_date.year, {})[item.user_id] = item.user
    totals = {year: balances(list(users.values()), year) for year, users in people.items()}
    return [(item, decides, away(item, approved) if decides and not item.is_remote else None,
             totals[item.start_date.year][item.user_id].balance if decides and item.kind == 'ferias' else None)
            for item, decides in pending]


def away(record, approved=None):
    """Who else is away, and when accepting this request would exceed the simultaneous absence limit."""
    if approved is None:
        approved = _approved(record.start_date, record.end_date)
    others = [other for other in approved if other.user_id != record.user_id and other.overlaps(record.start_date, record.end_date, record.half)]
    limit, crowded, names = settings.get(settings.AWAY_LIMIT), [], set()
    # A part-time colleague's leave may span days they would not work.
    by_weekday = {int(day): [other for other in others if day in other.working_weekdays.split(',')]
                  for day in record.working_weekdays.split(',')}
    halves = [record.half] if record.half else LeaveRequest.HALVES
    for day in record.dates():
        working = by_weekday.get(day.weekday())
        if not working or day in holidays(day.year):
            continue
        peak = 0
        for half in halves:
            absent = {other.user_id: other.user.name for other in working if other.overlaps(day, day, half)}
            names.update(absent.values())
            peak = max(peak, len(absent))
        if limit is not None and peak >= limit:
            crowded.append(day)
    return SimpleNamespace(names=sorted(names), limit=limit, crowded=crowded)


def transition(actor, record, action, note='', version=None):
    if action not in ('aprovar', 'rejeitar', 'cancelar') or len(note) > 500:
        raise LeaveError('Decisão ou nota inválida.')
    lock_users(record.user_id, reviewer_id=actor.id)
    if db.session.get(User, record.user_id, populate_existing=True).anonymised_at:
        raise LeaveError('Colaborador inválido.', 404)
    db.session.refresh(record, with_for_update=True)
    if not actor.active or (action != 'cancelar' and not may_decide(actor, record)):
        raise LeaveError('Não tem permissão para rever pedidos.', 403)
    if action == 'cancelar' and record.user_id != actor.id and not actor.is_admin:
        raise LeaveError('Não tem permissão para cancelar este pedido.', 403)
    if version is not None and version != record.version:
        raise LeaveError('O pedido foi alterado. Recarregue a página.', 409)
    if record.status not in ACTIVE or (action != 'cancelar' and record.status != LeaveRequest.PENDING):
        raise LeaveError('Este pedido já não aceita esta decisão.', 409)
    if action == 'cancelar' and record.status == LeaveRequest.APPROVED and record.start_date <= today() and not actor.is_admin:
        raise LeaveError('Ausências já iniciadas só podem ser canceladas por um administrador.', 409)
    if action == 'aprovar':
        validate_active(record)  # Entitlements may have changed since submission.
    if not record.is_remote and (action == 'aprovar' or record.status == LeaveRequest.APPROVED):
        keep_closed(record.user_id, record.start_date, record.end_date, LeaveError)
    before = snapshot(record)
    record.status = {'aprovar': LeaveRequest.APPROVED, 'rejeitar': LeaveRequest.REJECTED,
                     'cancelar': LeaveRequest.CANCELLED}[action]
    record.reviewer_id, record.reviewed_at, record.review_note = actor.id, now(), note
    audit(record, actor.id, action, before)
    notices.settle(f'leave:{record.id}')
    if actor.id != record.user_id:
        _answer(record, ANSWERS[action])
    return record
