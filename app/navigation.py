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
ADMINISTRATION = (
    ("admin", "users", "Utilizadores", "admin.users"),
    ("feedback", "message", "Comentários", "feedback.index"),
)


def groups():
    """Named groups of pages this person may open. A new module adds its group here."""
    return [("Gestão", "users", ADMINISTRATION)] if current_user.is_admin else []


def init_app(app):
    @app.context_processor
    def navigation():
        if not current_user.is_authenticated:
            return {}
        return {"nav_daily": DAILY, "nav_calendar": CALENDAR, "nav_groups": groups(), "nav_current": request.blueprint}
