"""The workspace menu: daily pages stay one tap away, everything else belongs to a group."""
from flask import request
from flask_login import current_user

# Blueprint, icon, label, endpoint.
DAILY = (
    ("dashboard", "home", "Início", "dashboard.index"),
    ("attendance", "clock", "Picagens", "attendance.index"),
    ("tasks", "tasks", "Tarefas", "tasks.index"),
    ("leave", "leave", "Férias", "leave.index"),
)
# Beside the daily pages on a computer, inside "Mais" on a phone.
CALENDAR = ("calendar", "calendar", "Calendário", "calendar.index")
# Pages of each business area, shown to the people given that area.
AREAS = (
    ("comercial", "Comercial", "briefcase", (
        ("customers", "building", "Organizações", "customers.index"),
        ("opportunities", "target", "Oportunidades", "opportunities.index"),
        ("subscriptions", "repeat", "Subscrições", "subscriptions.index"),
        ("sales_report", "chart", "Relatório comercial", "opportunities.report"),
    )),
    ("financas", "Finanças", "euro", (
        ("charges", "euro", "Pagamentos previstos", "subscriptions.charges"),
        ("revenue", "chart", "Receita recorrente", "subscriptions.revenue"),
    )),
)
ADMINISTRATION = (
    ("admin", "users", "Utilizadores", "admin.users"),
    ("feedback", "message", "Comentários", "feedback.index"),
)


def groups():
    """Named groups of pages this person may open."""
    shown = [(title, icon, pages) for area, title, icon, pages in AREAS if current_user.can(area)]
    return shown + [("Gestão", "users", ADMINISTRATION)] if current_user.is_admin else shown


def current():
    """The menu entry of this page: its own endpoint when listed, otherwise its blueprint."""
    own = {page[3]: page[0] for _area, _title, _icon, pages in AREAS for page in pages}
    return own.get(request.endpoint, request.blueprint)


def init_app(app):
    @app.context_processor
    def navigation():
        if not current_user.is_authenticated:
            return {}
        return {"nav_daily": DAILY, "nav_calendar": CALENDAR, "nav_groups": groups(), "nav_current": current()}
