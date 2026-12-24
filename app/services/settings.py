"""Choices administrators make inside the app. Without one, the default applies."""
from types import SimpleNamespace

from flask import current_app, g

from .. import db, history
from ..models import Setting
from ..models.security import hashed

# The most people away on the same day before approving another shows a warning. Without it, there is none.
AWAY_LIMIT = "leave.away_limit"
COMPANY = "company.name"
VACATION_DAYS, DAILY_MINUTES = "accounts.vacation_days", "accounts.daily_minutes"
VAT_RATE, INVOICE_DAYS = "finance.vat_rate", "finance.invoice_days"
TERM_MONTHS, NOTICE_DAYS, PAYMENT_DAYS = "subscriptions.term_months", "subscriptions.notice_days", "subscriptions.payment_days"
# Who has to use a second step when signing in.
TWO_STEP = "security.two_step"
NOBODY, ADMINISTRATORS, EVERYONE = "", "administradores", "todos"
# How many years after someone leaves their personal data is kept.
RETENTION_YEARS = "people.retention_years"

DEFAULTS = {
    AWAY_LIMIT: None, COMPANY: lambda: current_app.config["COMPANY_NAME"], VACATION_DAYS: lambda: current_app.config["DEFAULT_VACATION_DAYS"], DAILY_MINUTES: 480,
    VAT_RATE: "23", INVOICE_DAYS: 30, TERM_MONTHS: 12, NOTICE_DAYS: 30, PAYMENT_DAYS: 30, TWO_STEP: NOBODY, RETENTION_YEARS: 5,
}
TEXTS = (COMPANY, VAT_RATE, TWO_STEP)


def _stored():
    """Every choice, read once per request."""
    if "settings" not in g:
        g.settings = {item.name: item.value for item in Setting.query.populate_existing()}
    return g.settings


def get(name):
    if name in _stored():
        value = _stored()[name]
        return value if name in TEXTS else int(value)
    default = DEFAULTS[name]
    return default() if callable(default) else default


def version():
    """Changes whenever any choice does, so a form that was open meanwhile does not overwrite it."""
    return hashed(repr(sorted(_stored().items())))[:16]


def lock():
    """Changes to the settings wait for one another, and each starts from what the one before saved."""
    if db.engine.dialect.name == "postgresql":
        db.session.execute(db.text("LOCK TABLE setting IN SHARE ROW EXCLUSIVE MODE"))
    g.pop("settings", None)


def put(name, value):
    """Store a choice, or go back to the default with None."""
    before, found = get(name), db.session.get(Setting, name, populate_existing=True)
    if value is None:
        if found:
            db.session.delete(found)
    elif found:
        found.value = str(value)
    elif value != before:
        db.session.add(Setting(name=name, value=str(value)))
    db.session.flush()
    g.pop("settings", None)
    if get(name) != before:
        history.record("alterou", SimpleNamespace(__tablename__="setting", id=0), {name: [before, get(name)]})
