"""Dates worth telling people about. Looked for once a day, when each person first opens a page, so nothing has to run on its own."""
from datetime import timedelta

from .. import db
from ..models import Charge, Expense, Milestone, Project, Task
from . import backups, customers, expenses, finance, hours, invoices, notices, people, personal, subscriptions, todo
from .attendance import lock_users

# How long before the date.
BILL_DAYS, MILESTONE_DAYS = 7, 7


def look(user, day):
    """Tell this person about today's dates, unless it was already done today."""
    if user.notified_on == day:
        return
    if user.can("financas"):
        # Catch-up can commit. Finish it before locking the reader and wait for concurrent
        # fills so today's only scan includes charges and bills created after a gap.
        subscriptions.bring_up_to_date(day, wait=True)
        expenses.bring_up_to_date(day, wait=True)
    lock_users(user.id)
    db.session.refresh(user)
    if user.notified_on != day:
        user.notified_on = day
        notices.forget_old(user)
        found = list(_found(user, day))
        notices.settle_dates(user, [key for key, *_rest in found])
        notices.tell_dates(user, found)
    db.session.commit()


def _found(user, day):
    """(key, text, page, its values, values of the text). The key holds the date, so a new date is told again."""
    date = notices.on_day
    for task in todo.query(user, person_id=user.id).filter(Task.due_on <= day):
        yield f"task-due:{task.id}:{task.due_on}", "Tarefa para {date}: {title}", "todo.show", {"task_id": task.id}, {"date": date(task.due_on), "title": task.title}
    if first := hours.to_confirm(user):
        yield f"month:{first:%Y-%m}", "Confirme as suas horas de {month}.", "attendance.sheet", {"mes": f"{first:%Y-%m}"}, {"month": f"{first:%m/%Y}"}
    for item in people.unread(user):
        yield f"document:{item.id}:{item.read_from}", "Para ler e confirmar: {title}", "documents.show", {"document_id": item.id}, {"title": item.title}
    for item in people.expiring_training(day, user):
        yield f"training:{item.id}:{item.expires_on}", "{title} é válido até {date}", "people.show", {"user_id": user.id, "_anchor": "formacao"}, {"title": item.title, "date": date(item.expires_on)}
    for item in Milestone.query.join(Milestone.project).options(db.contains_eager(Milestone.project)).filter(Project.lead_id == user.id, Project.status.in_(Project.OPEN_STATES), Milestone.done_on.is_(None), Milestone.due_on <= day + timedelta(MILESTONE_DAYS)):
        yield f"milestone:{item.id}:{item.due_on}", "Marco de {project} em {date}: {title}", "projects.show", {"project_id": item.project_id}, {"project": item.project.name, "date": date(item.due_on), "title": item.title}
    if user.is_admin:
        monday = day - timedelta(days=day.weekday() + 7)
        yield f"week:{monday}", "O relatório da semana de {date} está pronto.", "reports.week", {"semana": f"{monday}"}, {"date": date(monday)}
        if (backup := backups.state()) and backup.wrong:
            yield f"backup:{backup.last.id}", "A cópia de segurança precisa de atenção.", "settings.index", {"_anchor": "copias"}, {}
        for person in personal.due(day):
            yield f"retention:{person.id}", "Os dados pessoais de {name} já podem ser apagados.", "settings.personal_data", {}, {"name": person.name}
    if user.can("comercial"):
        yield from _sales(user, day)
    if user.can("financas"):
        yield from _money(day)
    if user.can("pessoas"):
        for item in people.alerts(day):
            yield item.key, item.template, item.endpoint, item.place, {**item.values, "_about": item.person.name, **({"_on": notices.on_day(item.on)} if item.on else {})}


def _sales(user, day):
    date = notices.on_day
    for step in customers.due_follow_ups(user, days=0):
        yield f"step:{step.id}:{step.due_on}", "Próximo passo com {organisation}: {title}", "customers.show", {"organisation_id": step.organisation_id}, {"organisation": step.organisation.name, "title": step.title}
    for item in customers.expiring_files(user):
        yield f"file:{item.id}:{item.expires_on}", "{title}, de {organisation}, é válido até {date}", "customers.show", {"organisation_id": item.organisation_id, "_anchor": "ficheiros"}, \
            {"title": item.file.name, "organisation": item.organisation.name, "date": date(item.expires_on)}
    for item in subscriptions.renewals_of(user, day):
        # Told again when 30 and 7 days are left.
        stage = min(limit for limit in subscriptions.RENEWAL_ALERTS if item.days <= limit)
        yield f"renewal:{item.subscription.id}:{item.on}:{stage}", "O teste de {organisation} acaba em {date}" if item.trial else "O contrato de {organisation} renova em {date}", \
            "subscriptions.show", {"subscription_id": item.subscription.id}, {"organisation": item.subscription.organisation.name, "date": date(item.on)}


def _money(day):
    date = notices.on_day
    for item in invoices.query("atraso", day):
        yield f"invoice-late:{item.id}:{item.due_on}", "Por receber desde {date}: fatura {number} de {organisation}", "invoices.show", {"invoice_id": item.id}, \
            {"date": date(item.due_on), "number": item.number, "organisation": item.organisation.name}
    for item in subscriptions.expected_payments(day, "atraso").filter(Charge.invoice_id.is_(None)):
        yield f"charge-late:{item.id}:{item.due_on}", "Por receber desde {date}: subscrição de {organisation}", "subscriptions.show", {"subscription_id": item.subscription_id}, \
            {"date": date(item.due_on), "organisation": item.subscription.organisation.name}
    for item in expenses.query("porpagar", day).filter(Expense.kind == Expense.COMPANY, Expense.due_on <= day + timedelta(BILL_DAYS)):
        yield f"bill:{item.id}:{item.due_on}", "Conta a pagar até {date}: {title}", "expenses.show", {"expense_id": item.id}, {"date": date(item.due_on), "title": item.description}
    for item in finance.next_deadlines(day):
        yield f"deadline:{item.id}:{item.due_on}", "Prazo de {grant} em {date}: {title}", "finance.grant", {"grant_id": item.grant_id}, \
            {"grant": item.grant.name, "date": date(item.due_on), "title": item.title}
