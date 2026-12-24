"""The history of changes to business records: written by the services, shown on their pages."""
from datetime import date, datetime

from flask_login import current_user
from sqlalchemy.orm.attributes import flag_modified

from . import db
from .countries import COUNTRIES
from .i18n import gettext as _
from .models import AreaAccess, Equipment, Opportunity, Organisation, OrganisationFile, Pilot, RecordChange, StaffRecord
from .models.finance import VAT_RATES, Expense, ExpenseCategory, TravelRate
from .models.projects import Project, Task
from .models.subscriptions import INTERVALS
from .money import format_money, format_percent, format_units
from .utils import WEEKDAYS, format_days, format_hours, format_recorded

KINDS = {
    "organisation": "Organização", "contact": "Contacto", "opportunity": "Oportunidade", "pilot": "Piloto",
    "follow_up": "Próximo passo", "organisation_file": "Ficheiro", "activity": "Registo de contacto",
    "plan": "Plano", "subscription": "Subscrição", "charge": "Pagamento",
    "expense": "Despesa", "invoice": "Fatura", "budget": "Orçamento", "expense_category": "Categoria de despesa", "setting": "Definições", "recurring_cost": "Despesa recorrente", "travel_rate": "Valor de deslocação",
    "funding_grant": "Financiamento", "grant_line": "Rubrica", "grant_deadline": "Prazo",
    "project": "Projeto", "milestone": "Marco", "task": "Tarefa",
    "staff_record": "Ficha", "equipment": "Equipamento", "document": "Documento", "training": "Formação", "announcement": "Aviso",
    "user": "Utilizador", "month_closure": "Mês", "leave_carryover": "Dias transitados", "company_holiday": "Feriado",
}
ACTIONS = {
    "criou": "{person} criou", "alterou": "{person} alterou", "apagou": "{person} apagou",
    "arquivou": "{person} arquivou", "reativou": "{person} reativou", "juntou": "{person} juntou outra organização",
    "importou": "{person} importou", "corrigiu": "{person} corrigiu", "desfez": "{person} desfez uma alteração",
    "aprovou": "{person} aprovou", "rejeitou": "{person} rejeitou", "recebeu": "{person} registou um pagamento",
    "creditou": "{person} registou uma nota de crédito", "retirou": "{person} apagou um pagamento",
    "uniu": "{person} juntou outro projeto", "entregou": "{person} entregou", "recolheu": "{person} recebeu de volta",
    "confirmou": "{person} confirmou", "fechou": "{person} fechou", "reabriu": "{person} reabriu",
    "convidou": "{person} criou uma ligação para escolher a palavra-passe", "anonimizou": "{person} anonimizou",
}
FIELDS = {
    "name": "Nome", "kind": "Tipo", "tax_number": "NIF", "country": "País", "address": "Morada", "owner": "Responsável",
    "tags": "Etiquetas", "role": "Função", "email": "Email", "phone": "Telefone", "do_not_contact": "Não contactar",
    "title": "Título", "stage": "Fase", "value_cents": "Valor", "expected_on": "Data prevista",
    "lost_reason": "Motivo", "lost_note": "Detalhe do motivo", "sites": "Locais", "starts_on": "Início", "ends_on": "Fim",
    "criteria": "Critérios de sucesso", "status": "Estado", "outcome": "Resultado", "due_on": "Data",
    "assignee": "Pessoa", "done_at": "Concluído em", "expires_on": "Válido até", "merged": "Organização junta",
    "description": "Descrição", "monthly_cents": "Preço mensal", "quarterly_cents": "Preço trimestral", "yearly_cents": "Preço anual",
    "plan": "Plano", "interval": "Periodicidade", "quantity": "Quantidade", "unit_cents": "Preço por unidade", "discount_points": "Desconto",
    "amount_cents": "Valor por período", "effective_on": "A partir de", "reason": "Motivo", "trial_ends_on": "Fim do teste",
    "term_months": "Duração do contrato (meses)", "notice_days": "Aviso prévio (dias)", "payment_days": "Prazo de pagamento (dias)",
    "charges_from": "Acompanhar pagamentos desde", "note": "Notas", "renewal_confirmed_on": "Renovação confirmada", "paid_on": "Recebido em",
    "voided_on": "Anulado em", "supplier": "Fornecedor", "category": "Categoria", "project": "Projeto", "spent_on": "Data", "total_cents": "Total",
    "vat_rate": "IVA", "vat_cents": "Valor do IVA", "net_cents": "Valor sem IVA", "travel_rate": "Tipo", "travel_units": "Quilómetros ou dias",
    "travel_cents": "Valor por unidade", "decision_note": "Nota da decisão", "grant_line": "Financiamento", "eligible_cents": "Valor elegível", "file": "Documento",
    "number": "Número da fatura", "organisation": "Organização", "issued_on": "Data", "unit": "Pago por", "cents": "Valor", "first_on": "De", "last_on": "Até",
    "funder": "Entidade financiadora", "reference": "Referência", "done_on": "Cumprido em",
    "lead": "Responsável", "members": "Pessoas", "budget_hours": "Horas previstas", "milestone": "Marco", "priority": "Prioridade", "repeats": "Repetição",
    "estimate_hours": "Horas previstas",
    "job_title": "Função", "department": "Departamento", "manager": "Responde a", "contract": "Contrato", "contract_ends_on": "Fim do contrato", "probation_ends_on": "Fim do período experimental",
    "emergency_name": "Contacto de emergência", "emergency_relation": "Relação do contacto de emergência", "emergency_phone": "Telefone de emergência", "birthday": "Aniversário",
    "shares_anniversary": "Mostrar os anos de trabalho", "holder": "Com quem", "serial": "Número de série", "bought_on": "Comprado em", "warranty_until": "Garantia até", "retired_on": "Abatido em",
    "half_days": "Dias", "until": "Gozar até", "day": "Data", "yearly": "Todos os anos",
    "edition": "Edição", "needs_reading": "Pede confirmação de leitura", "user": "Para quem", "provider": "Entidade", "body": "Texto",
    "password": "Palavra-passe", "two_step": "Entrada em dois passos", "left_on": "Último dia na empresa", "is_admin": "Administrador", "active": "Conta ativa", "color": "Cor", "vacation_days": "Direito anual (dias)", "working_weekdays": "Dias de trabalho", "daily_minutes": "Horas por dia",
    "allowances": "Direito próprio de cada ano", **{f"area_{area}": label for area, label in AreaAccess.AREAS.items()},
    # The same field may have another name on one kind of record.
    ("expense", "paid_on"): "Pago em", ("expense", "due_on"): "Pagar até", ("invoice", "due_on"): "Vencimento", ("invoice", "amount_cents"): "Valor",
    ("budget", "amount_cents"): "Limite", ("grant_line", "amount_cents"): "Valor aprovado", ("grant_deadline", "title"): "O que entregar", ("project", "merged"): "Projeto junto", ("project", "value_cents"): "Valor acordado",
    ("training", "done_on"): "Data",
}
# Choices of the settings page, by the name under which they are stored.
SETTINGS = {
    "company.name": "Nome da empresa", "accounts.vacation_days": "Dias de férias por ano", "accounts.daily_minutes": "Horas por dia de trabalho", "leave.away_limit": "Limite de pessoas ausentes no mesmo dia",
    "finance.vat_rate": "Taxa de IVA habitual", "finance.invoice_days": "Prazo de pagamento das faturas (dias)", "subscriptions.term_months": "Duração dos contratos (meses)",
    "subscriptions.notice_days": "Aviso prévio dos contratos (dias)", "subscriptions.payment_days": "Prazo de pagamento das subscrições (dias)", "security.two_step": "Quem tem de usar dois passos para entrar",
    "people.retention_years": "Anos a guardar os dados de quem saiu",
}
FIELDS |= SETTINGS
TWO_STEP = {"": "Ninguém", "administradores": "Administradores", "todos": "Todas as pessoas"}
# Fields whose stored code stands for a label.
CHOICES = {
    ("organisation", "kind"): Organisation.KINDS, ("organisation", "country"): COUNTRIES,
    ("opportunity", "stage"): Opportunity.STAGES, ("opportunity", "lost_reason"): Opportunity.LOST_REASONS,
    ("pilot", "status"): Pilot.STATUSES, ("organisation_file", "kind"): OrganisationFile.KINDS,
    ("subscription", "interval"): INTERVALS, ("recurring_cost", "interval"): INTERVALS, ("expense", "status"): Expense.STATES | {Expense.APPROVED: "Aprovada"},
    ("travel_rate", "unit"): TravelRate.UNITS,
    **{(kind, "vat_rate"): VAT_RATES for kind in ("expense", "recurring_cost", "invoice")},
    ("project", "status"): Project.STATES, ("task", "status"): Task.STATES, ("task", "priority"): Task.PRIORITIES, ("task", "repeats"): Task.REPEATS,
    **{("user", f"area_{area}"): {AreaAccess.VIEW: "Ver", AreaAccess.EDIT: "Editar"} for area in AreaAccess.AREAS},
    ("staff_record", "contract"): StaffRecord.CONTRACTS, ("equipment", "kind"): Equipment.KINDS,
}


EMPTY = (None, "")


def plain(value):
    """A JSON value that still makes sense when the related record is gone."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, list):
        return ", ".join(value)
    if isinstance(value, db.Model):
        return getattr(value, "name", None) or value.title
    return value


def change(record, **values):
    """Set the values that differ and return them as {field: [before, after]}."""
    private = getattr(record, "PRIVATE", ())
    changes = {}
    for name, value in values.items():
        before = getattr(record, name)
        if before == value or (before in EMPTY and value in EMPTY):
            continue
        setattr(record, name, value)
        changes[name] = None if name in private else [plain(before), plain(value)]
    return changes


def touch(item, column="name"):
    """Count a change of related rows, such as tags, as a new version of the record. Otherwise a colleague saving
    at the same moment would replace it without being told. The column can be any that the record has."""
    if item.id is not None:
        flag_modified(item, column)


def record(action, item, changes=None, actor_id=None):
    """Add one line to the history of a record that already has an id. Without a person, it was a command."""
    kind = item.__tablename__
    title = "" if getattr(item, "PRIVATE", None) else getattr(item, "title", None) or getattr(item, "name", "")
    db.session.add(RecordChange(
        kind=kind, record_id=item.id, title=title, action=action, changes=changes or {}, actor_id=actor_id or getattr(current_user, "id", None),
        organisation_id=item.id if kind == "organisation" else getattr(item, "organisation_id", None)))


def save(item, extra=None, **values):
    """Store new values on a new or existing record, with its history. extra holds changes made elsewhere."""
    changes = change(item, **values) | (extra or {})
    if item.id is None:
        db.session.add(item)
        db.session.flush()
        record("criou", item)
    elif changes:
        record("alterou", item, changes)


def _setting(name, value):
    if name == "accounts.daily_minutes":
        return format_hours(value / 60)
    if name == "finance.vat_rate":
        return _(VAT_RATES.get(value, value))
    return _(TWO_STEP.get(value, value)) if name == "security.two_step" else str(value)


def _shown(kind, name, value):
    if value is None or value == "" or value is False:
        return "—"
    if value is True:
        return _("Sim")
    if (kind, name) in CHOICES:
        return _(CHOICES[kind, name].get(value, value))
    if kind == "setting":
        return _setting(name, value)
    if name == "category":
        return _(ExpenseCategory.names().get(value, value))
    if name.endswith("cents"):
        return format_money(value)
    if name == "estimate_hours":
        return format_hours(value)
    if name == "daily_minutes":
        return format_hours(value / 60)
    if name == "working_weekdays":
        return ", ".join(_(WEEKDAYS[int(day)]) for day in value.split(","))
    if name == "half_days":
        return format_days(value / 2)
    if name.endswith("_units"):
        return format_units(value)
    if name.endswith("_points"):
        return format_percent(value)
    return format_recorded(value)


def describe(entry, hidden=()):
    """What the page shows for one entry: a sentence and the values before and after, without fields the reader may not see."""
    person = entry.actor.name if entry.actor else _("Sistema")
    fields = []
    for name, values in entry.changes.items():
        if name in hidden:
            continue
        label = _(FIELDS.get((entry.kind, name)) or FIELDS.get(name, name))
        # Personal details are never copied into the history, only the fact that they changed.
        fields.append((label, None) if values is None else (label, [_shown(entry.kind, name, value) for value in values]))
    return {"sentence": _(ACTIONS[entry.action], person=person), "kind": _(KINDS.get(entry.kind, entry.kind)),
            "title": entry.title, "at": entry.recorded_at, "fields": fields}
