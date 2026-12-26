"""Find anything by its name, only among what this person may open."""
from types import SimpleNamespace

from flask import url_for

from ..i18n import gettext as _
from ..models import (Contact, Document, Equipment, Event, Expense, Grant, Invoice, Opportunity, Organisation, Project, StaffRecord, Task, TaskEntry, User)
from ..models.customers import search_key
from ..money import format_money
from . import people, projects, todo

# Shortest text worth looking for, and how many results of each kind are shown.
SHORTEST, SHOWN = 2, 8


def find(user, text, pages=()):
    """[(heading, results, how many more there are)]. Every word written has to appear, with or without accents."""
    words = search_key(text).split()
    if len("".join(words)) < SHORTEST:
        return []
    found = []

    def add(heading, items):
        """items: (what is searched, title, note, address)"""
        first, rest, total = [], [], 0
        for fields, title, note, address in items:
            key = search_key(" ".join(filter(None, fields)))
            if not all(word in key for word in words):
                continue
            total += 1
            # A prefix match may arrive last. Keep only enough of each group to fill the page.
            if len(first) == SHOWN:
                continue
            name = key if fields == (title,) else search_key(title)
            group = first if name.startswith(words[0]) else rest
            if len(group) < SHOWN:
                group.append((title, note, address))
        if total:
            shown = [SimpleNamespace(title=title, note=note, url=address()) for title, note, address in (first + rest)[:SHOWN]]
            found.append((heading, shown, total - len(shown)))

    add(_("Páginas"), (((_(label),), _(label), "", lambda endpoint=endpoint: url_for(endpoint)) for _name, _icon, label, endpoint in pages))
    everyone = User.query.filter(User.active).outerjoin(StaffRecord, StaffRecord.user_id == User.id).order_by(User.name).with_entities(User.id, User.name, User.email, StaffRecord.job_title, StaffRecord.department)
    add(_("Pessoas"), (((item.name, item.email, item.job_title, item.department), item.name, item.job_title or "", lambda key=item.id: url_for("people.show", user_id=key)) for item in everyone))
    if user.can("comercial"):
        _sales(add)
    add(_("Projetos"), (((item.name,), item.name, _(Project.STATES[item.status]), lambda key=item.id: url_for("projects.show", project_id=key))
                        for item in projects.visible(user).order_by(Project.name_key).with_entities(Project.id, Project.name, Project.status)))
    add(_("Tarefas"), (((item.title,), item.title, _(Task.STATES[item.status]), lambda key=item.id: url_for("todo.show", task_id=key))
                       for item in todo.visible(user).order_by(Task.done_at.is_not(None), Task.id.desc()).with_entities(Task.id, Task.title, Task.status)))
    add(_("Eventos"), (((item.title,), item.title, f"{item.start:%d/%m/%Y}", lambda key=item.id: url_for("calendar.show_event", event_id=key))
                       for item in Event.query.order_by(Event.start.desc()).with_entities(Event.id, Event.title, Event.start)))
    documents = Document.query.filter(Document.archived_at.is_(None)) if user.can("pessoas") else people.documents_for(user)
    add(_("Documentos"), (((item.title, item.name), item.title, item.name, lambda key=item.id: url_for("documents.show", document_id=key))
                          for item in documents.outerjoin(User, User.id == Document.user_id).order_by(Document.title).with_entities(Document.id, Document.title, User.name)))
    _money(user, add)
    if user.can("pessoas"):
        add(_("Equipamento"), (((item.name, item.serial), item.name, item.serial, lambda key=item.id: url_for("equipment.show", equipment_id=key))
                               for item in Equipment.query.order_by(Equipment.name).with_entities(Equipment.id, Equipment.name, Equipment.serial)))
    add(_("O meu registo de trabalho"), (((item.title,), item.title, f"{item.date:%d/%m/%Y}", lambda key=item.id: url_for("tasks.edit", task_id=key))
                                         for item in TaskEntry.query.filter_by(user_id=user.id).order_by(TaskEntry.date.desc(), TaskEntry.id.desc()).with_entities(TaskEntry.id, TaskEntry.title, TaskEntry.date)))
    return found


def _sales(add):
    kept = Organisation.archived_at.is_(None)
    add(_("Organizações"), (((item.name, item.tax_number), item.name, _(Organisation.KINDS[item.kind]), lambda key=item.id: url_for("customers.show", organisation_id=key))
                            for item in Organisation.query.filter(kept).order_by(Organisation.name_key).with_entities(Organisation.id, Organisation.name, Organisation.tax_number, Organisation.kind)))
    add(_("Contactos"), (((item.name, item.email, item.phone), item.name, item.organisation, lambda key=item.organisation_id: url_for("customers.show", organisation_id=key, _anchor="contactos"))
                         for item in Contact.query.join(Organisation).filter(kept).order_by(Contact.name_key).with_entities(Contact.name, Contact.email, Contact.phone, Contact.organisation_id, Organisation.name.label("organisation"))))
    add(_("Oportunidades"), (((item.title, item.organisation), item.title, item.organisation, lambda key=item.organisation_id: url_for("customers.show", organisation_id=key, _anchor="oportunidades"))
                             for item in Opportunity.query.join(Organisation).filter(kept).order_by(Opportunity.id.desc()).with_entities(Opportunity.title, Opportunity.organisation_id, Organisation.name.label("organisation"))))


def _money(user, add):
    if user.can("financas"):
        add(_("Faturas"), (((item.number, item.organisation), item.number, f"{item.organisation} · {format_money(item.total_cents)}", lambda key=item.id: url_for("invoices.show", invoice_id=key))
                           for item in Invoice.query.join(Organisation).order_by(Invoice.issued_on.desc()).with_entities(Invoice.id, Invoice.number, Invoice.total_cents, Organisation.name.label("organisation"))))
        add(_("Financiamentos"), (((item.name, item.funder, item.reference), item.name, item.funder, lambda key=item.id: url_for("finance.grant", grant_id=key))
                                  for item in Grant.query.filter(Grant.archived_at.is_(None)).order_by(Grant.name).with_entities(Grant.id, Grant.name, Grant.funder, Grant.reference)))
    costs = Expense.query if user.can("financas") else Expense.query.filter(Expense.person_id == user.id, Expense.kind != Expense.COMPANY)
    add(_("Despesas"), (((item.description, item.supplier), item.description, f"{item.spent_on:%d/%m/%Y} · {format_money(item.total_cents)}", lambda key=item.id: url_for("expenses.show", expense_id=key))
                        for item in costs.order_by(Expense.spent_on.desc(), Expense.id.desc()).with_entities(Expense.id, Expense.description, Expense.supplier, Expense.spent_on, Expense.total_cents)))
