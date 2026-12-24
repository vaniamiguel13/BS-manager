"""The workspace menu: daily pages stay one tap away, everything else belongs to a group."""
from flask import request
from flask_login import current_user

from .services import todo

# Blueprint, icon, label, endpoint.
DAILY = (
    ("dashboard", "home", "Início", "dashboard.index"),
    ("attendance", "clock", "Picagens", "attendance.index"),
    ("tasks", "tasks", "Tarefas", "tasks.index"),
    ("leave", "leave", "Férias", "leave.index"),
)
# Beside the daily pages on a computer, inside "Mais" on a phone.
CALENDAR = ("calendar", "calendar", "Calendário", "calendar.index")
# Pages of each business area: those for everyone, then those for people given that area.
AREAS = (
    ("comercial", "Comercial", (), (
        ("customers", "building", "Organizações", "customers.index"),
        ("opportunities", "target", "Oportunidades", "opportunities.index"),
        ("subscriptions", "repeat", "Subscrições", "subscriptions.index"),
        ("sales_report", "chart", "Relatório comercial", "opportunities.report"),
    )),
    ("financas", "Finanças", (
        ("expenses", "receipt", "As minhas despesas", "expenses.index"),
    ), (
        ("finance", "chart", "Visão mensal", "finance.index"),
        ("invoices", "file", "Faturas emitidas", "invoices.index"),
        ("company_expenses", "receipt", "Despesas e contas", "expenses.company"),
        ("bank", "bank", "Extrato bancário", "finance.bank_lines"),
        ("budgets", "target", "Orçamentos", "finance.budgets"),
        ("grants", "spark", "Financiamentos", "finance.grants"),
        ("charges", "euro", "Pagamentos previstos", "subscriptions.charges"),
        ("revenue", "chart", "Receita recorrente", "subscriptions.revenue"),
    )),
    # Everyone works on projects; what they cost belongs to Finance.
    ("financas", "Projetos", (
        ("projects", "briefcase", "Projetos", "projects.index"),
        ("workload", "users", "Carga de trabalho", "projects.workload"),
    ), (
        ("project_results", "chart", "Resultado dos projetos", "projects.results"),
    )),
    ("pessoas", "Pessoas", (
        ("people", "users", "Equipa", "people.index"),
        ("office", "building", "Dias no escritório", "office.index"),
        ("documents", "file", "Documentos", "documents.index"),
        ("announcements", "bell", "Avisos", "people.announcements"),
    ), (
        ("records", "calendar", "Fichas e prazos", "people.overview"),
        ("equipment", "laptop", "Equipamento", "equipment.index"),
    )),
)
ADMINISTRATION = (
    ("week", "chart", "Relatório semanal", "reports.week"),
    ("admin", "users", "Utilizadores", "admin.users"),
    ("changes", "clock", "Histórico de alterações", "reports.changes"),
    ("feedback", "message", "Comentários", "feedback.index"),
    ("personal_data", "shield", "Dados pessoais", "settings.personal_data"),
    ("settings", "settings", "Definições", "settings.index"),
)
# Pages reached from an entry of the menu whose name is not that of their blueprint.
BELOW = {
    "company_expenses": ("expenses.edit_company", "expenses.classify", "finance.recurring", "finance.edit_recurring", "finance.rates", "finance.edit_rate",
                         "finance.categories", "finance.edit_category"),
    "budgets": ("finance.edit_budget",),
    "grants": ("finance.grant", "finance.edit_grant", "finance.edit_grant_line", "finance.edit_deadline"),
    "bank": ("finance.import_statement",),
    "announcements": ("people.edit_announcement",),
    "personal_data": ("settings.anonymise",),
}
# Blueprints whose pages are reached from the entry of another one.
WITHIN = {"todo": "tasks"}


def groups():
    """Named groups of pages this person may open."""
    shown = [(title, everyone + (pages if current_user.can(area) else ())) for area, title, everyone, pages in AREAS]
    if current_user.is_admin:
        shown.append(("Gestão", ADMINISTRATION))
    return [group for group in shown if group[1]]


def pages():
    """Every page of the menu this person may open, for the search."""
    return [*DAILY, CALENDAR, *(page for _title, found in groups() for page in found), ("notices", "bell", "Notificações", "notices.index"),
            ("profile", "user", "O meu perfil", "auth.profile"), ("releases", "spark", "Novidades", "releases.index")]


def current():
    """The menu entry of this page: its own endpoint when listed, otherwise the page it belongs to or its blueprint."""
    own = {page[3]: page[0] for _area, _title, everyone, pages in (*AREAS, (None, None, (), ADMINISTRATION)) for page in everyone + pages}
    own |= {endpoint: name for name, endpoints in BELOW.items() for endpoint in endpoints}
    return own.get(request.endpoint, WITHIN.get(request.blueprint, request.blueprint))


def init_app(app):
    @app.context_processor
    def navigation():
        if not current_user.is_authenticated:
            return {}
        return {"nav_daily": DAILY, "nav_calendar": CALENDAR, "nav_groups": groups(), "nav_current": current(), "timer": todo.running(current_user)}
