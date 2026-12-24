"""Choices administrators make inside the app. Without one, the default applies."""
from .. import db
from ..models import Setting

# The most people away on the same day before approving another shows a warning. Without it, there is none.
AWAY_LIMIT = "leave.away_limit"


def number(name):
    found = db.session.get(Setting, name)
    return int(found.value) if found else None


def put(name, value):
    """Store a choice, or go back to the default with None."""
    found = db.session.get(Setting, name)
    if value is None:
        if found:
            db.session.delete(found)
    elif found:
        found.value = str(value)
    else:
        db.session.add(Setting(name=name, value=str(value)))
