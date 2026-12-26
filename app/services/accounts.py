"""Creating accounts for several people at once, from a CSV file."""
from datetime import datetime

from .. import db, history
from ..csv_files import read_table
from ..forms import EMAIL
from ..i18n import gettext as _
from ..models import StaffRecord, User
from ..models.customers import search_key
from ..utils import parse_date, parse_hours
from . import settings

COLUMNS = ("Nome", "Email", "Função", "Departamento", "Telefone", "Responde a", "Início", "Dias de férias por ano", "Horas por dia de trabalho")
IMPORT_ROWS = 500


def _day(text):
    """A date written as 2026-03-01 or 01/03/2026."""
    try:
        return parse_date(text) or datetime.strptime(text, "%d/%m/%Y").date()
    except ValueError:
        return None


def read_import(rows):
    """Check every line without saving. Whoever already has an account is left as they are."""
    accounts = {user.email: user for user in User.query.with_entities(User.id, User.email, User.name, User.active)}
    items, by_email = [], {}
    for number, (name, email, job_title, department, phone, manager, starts_on, days, hours) in read_table(rows, COLUMNS, IMPORT_ROWS):
        email, problems = email.lower(), []
        if not name:
            problems.append(_("Falta o nome."))
        if not EMAIL.fullmatch(email):
            problems.append(_("Email inválido."))
        elif email in by_email:
            problems.append(_("Este email aparece mais de uma vez."))
        if any(len(value) > limit for value, limit in ((name, 120), (email, 255), (job_title, 120), (department, 120), (phone, 40))):
            problems.append(_("Um dos textos é demasiado longo."))
        started = _day(starts_on) if starts_on else None
        if starts_on and (started is None or not 1900 <= started.year <= 9998):
            problems.append(_("Data de início inválida."))
        vacation = settings.get(settings.VACATION_DAYS) if not days else int(days) if days.isascii() and days.isdigit() and len(days) < 4 and int(days) <= 366 else None
        if vacation is None:
            problems.append(_("Indique um direito anual entre 0 e 366 dias."))
        try:
            minutes = round(60 * parse_hours(hours)) if hours else settings.get(settings.DAILY_MINUTES)
        except ValueError:
            minutes = 0
        if not 1 <= minutes <= 1440:
            problems.append(_("Indique as horas por dia como 8 ou 7:30."))
        item = {"row": number, "name": name or "—", "email": email, "problems": problems, "existing": accounts.get(email), "manager": manager, "manager_email": None, "manager_name": None, "vacation_days": vacation,
                "daily_minutes": minutes, "record": {"job_title": job_title, "department": department, "phone": phone, "starts_on": started}}
        items.append(item)
        by_email.setdefault(email, item)
    _find_managers(items, accounts, by_email)
    return items


def _find_managers(items, accounts, by_email):
    """Whom each new person answers to: someone with an account or another line of the file, by email or name."""
    known = {email: user.name for email, user in accounts.items() if user.active} | {email: item["name"] for email, item in by_email.items() if not item["problems"] and not item["existing"]}
    managers = {}
    for email, name in known.items():
        for key in {email, search_key(name)}:
            managers.setdefault(key, []).append(email)
    for item in items:
        if item["problems"] or item["existing"] or not item["manager"]:
            continue
        found = managers.get(search_key(item["manager"]), [])
        if len(found) != 1:
            item["problems"].append(_("Não encontrámos «{name}» em Responde a.", name=item["manager"]) if not found else _("Há mais de uma pessoa chamada «{name}». Use o email em Responde a.", name=item["manager"]))
        elif found[0] == item["email"]:
            item["problems"].append(_("Uma pessoa não pode responder a si própria."))
        else:
            item["manager_email"], item["manager_name"] = found[0], known[found[0]]
            if found[0] in accounts:
                item["manager_id"] = accounts[found[0]].id
    # Problems found above may leave others without the person they answer to, and two lines may point at each other.
    fine = {item["email"]: item for item in items if not item["problems"] and not item["existing"]}
    changed = True
    while changed:
        changed = False
        for email, item in list(fine.items()):
            seen, above = {email}, item["manager_email"]
            while above in fine and above not in seen:
                seen.add(above)
                above = fine[above]["manager_email"]
            if above in seen:
                item["problems"].append(_("Esta pessoa acabaria por responder a si própria."))
            elif item["manager_email"] in by_email and item["manager_email"] not in fine and not by_email[item["manager_email"]]["existing"]:
                item["problems"].append(_("A linha de quem esta pessoa responde tem um problema."))
            if item["problems"]:
                del fine[email]
                changed = True


def save_import(items):
    """Create the accounts without a password: each person chooses theirs with a link."""
    accepted = [item for item in items if not item["problems"] and not item["existing"]]
    created = {}
    for item in accepted:
        user = created[item["email"]] = User(name=item["name"], email=item["email"], password_hash="", vacation_days=item["vacation_days"], daily_minutes=item["daily_minutes"])
        db.session.add(user)
        db.session.flush()
        history.record("importou", user)
    for item in accepted:
        user = created[item["email"]]
        if item["manager_email"] or any(item["record"].values()):
            manager = created.get(item["manager_email"])
            history.save(StaffRecord(user_id=user.id), manager_id=manager.id if manager else item.get("manager_id"), **item["record"])
    return len(created)
