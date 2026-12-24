"""Invented people and records for a demo. Running it again adds only what is missing up to today."""
from datetime import datetime, time, timedelta
import random
import secrets

from . import db
from .attendance_time import local_to_utc, to_local
from .holidays import holidays
from .models import AreaAccess, AttendanceRequest, Event, Feedback, LeaveRequest, TaskEntry, User, WorkSession
from .services import attendance, attendance_requests, leave
from .utils import today

DOMAIN = "@sample.invalid"
HISTORY = timedelta(days=45)

# Address, name, calendar colour, projects, access by area.
PEOPLE = (
    ("ines", "Inês Falcão", "#0f766e", ("Website", "Comunicação"), {"comercial": "editar"}),
    ("rui", "Rui Tavares", "#b45309", ("Plataforma", "Testes"), {}),
    ("marta", "Marta Quintela", "#7c3aed", ("Plataforma", "Interface"), {}),
    ("tiago", "Tiago Bessa", "#be123c", ("Dados", "Plataforma"), {"financas": "ver"}),
    ("sofia", "Sofia Abrantes", "#1d4ed8", ("Investigação", "Dados"), {"pessoas": "editar"}),
    ("andre", "André Vilaça", "#4d7c0f", ("Infraestrutura", "Testes"), {}),
)
TASKS = ("Rever o plano da semana", "Corrigir erros reportados", "Preparar a apresentação", "Escrever documentação",
         "Testar a nova versão", "Reunião de acompanhamento", "Atualizar as páginas", "Analisar resultados")
# Person, type, first day counted from today, last day, reason, approved.
ABSENCES = (
    ("ines", "teletrabalho", -2, 12, "", True),
    ("rui", "ferias", 5, 9, "Viagem em família", True),
    ("marta", "baixa", 0, 1, "Consulta", True),
    ("tiago", "ferias", 16, 20, "", False),
    ("sofia", "teletrabalho", -1, 6, "", True),
    ("andre", "formacao", 8, 9, "Curso de segurança", False),
)
# Title, days from today, start hour, length in hours.
EVENTS = (("Reunião de equipa", 1, 10, 1), ("Demonstração interna", 3, 15, 1), ("Planeamento do mês", 7, 9, 2))
FEEDBACK = (
    ("marta", "problema", "/picagens/", "No telemóvel demorei a encontrar o botão para pedir uma correção."),
    ("tiago", "ideia", "/tarefas/", "Gostava de repetir as tarefas da semana passada com um só clique."),
)


class SampleDataError(RuntimeError):
    pass


def _people():
    people, created = {}, 0
    for key, name, color, _projects, areas in PEOPLE:
        user = User.query.filter_by(email=key + DOMAIN).first()
        if user is None:
            user = User(name=name, email=key + DOMAIN, color=color,
                        areas=[AreaAccess(area=area, level=level) for area, level in areas.items()])
            # Nobody knows this password. To sign in as this person, an administrator sets a new one.
            user.set_password(secrets.token_urlsafe(32))
            db.session.add(user)
            created += 1
        people[key] = user
    db.session.flush()
    return people, created


def _absences(admin, people, day):
    created = 0
    for key, kind, first, last, reason, approved in ABSENCES:
        user = people[key]
        if LeaveRequest.query.filter(LeaveRequest.user_id == user.id, LeaveRequest.kind == kind,
                                     LeaveRequest.end_date >= day).first():
            continue
        try:
            with db.session.begin_nested():
                record = leave.create(user.id, kind, day + timedelta(first), day + timedelta(last), reason)
                if approved:
                    leave.transition(admin, record, "aprovar")
            created += 1
        except leave.LeaveError:
            continue  # For example a holiday period, or a balance already used by earlier samples.
    return created


def _workdays(user, day):
    """Working days without a record since the last one, up to yesterday."""
    latest = WorkSession.query.filter_by(user_id=user.id).order_by(WorkSession.start.desc()).first()
    current = max(day - HISTORY, to_local(latest.start).date() + timedelta(1) if latest else day - HISTORY)
    weekdays = {int(value) for value in user.working_weekdays.split(",")}
    absences = [record for record in LeaveRequest.query.filter_by(user_id=user.id, status=LeaveRequest.APPROVED)
                if not record.is_remote]
    while current < day:
        if current.weekday() in weekdays and current not in holidays(current.year) and not any(a.overlaps(current, current) for a in absences):
            yield current
        current += timedelta(1)


def _work(user, projects, day):
    sessions = tasks = 0
    for current in _workdays(user, day):
        chance = random.Random(f"{user.email}:{current}")  # The same day always produces the same records.
        start = datetime.combine(current, time(8, 30)) + timedelta(minutes=chance.randrange(0, 60))
        lunch = datetime.combine(current, time(12, 30)) + timedelta(minutes=chance.randrange(0, 45))
        back = lunch + timedelta(minutes=chance.randrange(45, 75))
        end = datetime.combine(current, time(17, 15)) + timedelta(minutes=chance.randrange(0, 75))
        for begin, finish in ((start, lunch), (back, end)):
            record = WorkSession(user_id=user.id, start=local_to_utc(begin, fold=0), end=local_to_utc(finish, fold=0), note="")
            db.session.add(record)
            attendance.record_audit(record, user.id, "manual", "Dados de exemplo.", None)
            sessions += 1
        for title in chance.sample(TASKS, 2):
            db.session.add(TaskEntry(user_id=user.id, date=current, project=chance.choice(projects), title=title,
                                     hours=chance.choice((1.5, 2, 2.5, 3, 3.5))))
            tasks += 1
    return sessions, tasks


def _correction(user):
    """One request waiting for a decision: the employee stayed longer than recorded."""
    if AttendanceRequest.query.filter_by(user_id=user.id, status=AttendanceRequest.PENDING).first():
        return 0
    record = WorkSession.query.filter(WorkSession.user_id == user.id, WorkSession.end.is_not(None),
                                      WorkSession.voided_at.is_(None)).order_by(WorkSession.start.desc()).first()
    if record is None:
        return 0
    attendance_requests.propose(user.id, record.start, record.end + timedelta(minutes=30), record.note or "",
                                "Fiquei mais meia hora a terminar um teste.", record.id, record.version)
    return 1


def fill():
    admin = User.query.filter_by(is_admin=True, active=True).order_by(User.id).first()
    if admin is None:
        raise SampleDataError("Create an administrator first: flask --app wsgi create-admin")
    day = today()
    people, accounts = _people()
    counts = {"new people": accounts, "absences": _absences(admin, people, day), "attendance records": 0, "work logs": 0}
    for key, _name, _color, projects, _areas in PEOPLE:
        sessions, tasks = _work(people[key], projects, day)
        counts["attendance records"] += sessions
        counts["work logs"] += tasks
    counts["correction requests"] = _correction(people["rui"])

    ids = [user.id for user in people.values()]
    counts["events"] = counts["feedback"] = 0
    if not Event.query.filter(Event.created_by_id.in_(ids), Event.start >= datetime.combine(day, time.min)).first():
        for title, offset, hour, length in EVENTS:
            start = datetime.combine(day + timedelta(offset), time(hour))
            db.session.add(Event(title=title, start=start, end=start + timedelta(hours=length), created_by_id=people["ines"].id))
            counts["events"] += 1
    if not Feedback.query.filter(Feedback.user_id.in_(ids)).first():
        for key, kind, page, body in FEEDBACK:
            db.session.add(Feedback(user_id=people[key].id, kind=kind, page=page, body=body))
            counts["feedback"] += 1
    db.session.flush()
    return counts
