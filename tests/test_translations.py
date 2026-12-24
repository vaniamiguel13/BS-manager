"""Every Portuguese text in the interface has an English translation."""
import ast
import inspect
import re
from pathlib import Path

from app import history, models, navigation
from app.countries import COUNTRIES
from app.i18n import CATALOG
from app.models.finance import VAT_RATES
from app.models.subscriptions import INTERVALS
from app.routes import dashboard, equipment, expenses, invoices, opportunities, projects, subscriptions
from app.routes.releases import RELEASES
from app.services import accounts, finance, leave, people, personal, todo, trail
from app.services.customers import COLUMNS

APP = Path(__file__).parent.parent / "app"
QUOTED = r"""(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")"""
CALLS = (re.compile(r"\b_\(\s*" + QUOTED), re.compile(r"\bflash\(\s*" + QUOTED), re.compile(r"\.fail\(\s*[^,()]+,\s*" + QUOTED),
         re.compile(r"\b_?done\(\s*" + QUOTED), re.compile(r"\b(?:done|flash)\([^\n]* else " + QUOTED), re.compile(r"\b_paid\(\s*" + QUOTED), re.compile(r"raise (?:Subscription|Invoice|Statement|Timer|Attendance|Leave)Error\(\s*" + QUOTED), re.compile(r"\b_settle\([^\n]*, " + QUOTED + r"\)"), re.compile(r"\bmessage = " + QUOTED), re.compile(r"\berror = " + QUOTED), re.compile(r"\berrors\.append\(" + QUOTED), re.compile(r'\breturn ()"([A-Z][^"]+\.)"$', re.M), re.compile(r"\bmessage = [^\n]* else " + QUOTED),
         re.compile(r"\bdone\([^\n]* else " + QUOTED + r"(?=, )"), re.compile(r'\badd\(()"((?:[^"\\]|\\.)*)"'))
IGNORED = {
    "aprovar",  # A decision compared beside two texts.
    "todo", "log", "info", " ",  # Names of the tabs, beside their texts.
    "—", "error", "Cookie",  # A sign, the category of a message and a header.
    "{label}: {time} ocorre duas vezes por causa da mudança de hora. ",  # The rest of this text is on the next line.
    "{value} does not exist in {zone}", "{value} is ambiguous in {zone}; specify fold=0 or fold=1",  # Never shown to people.
}


def written_in_code():
    for path in (*APP.rglob("*.html"), *APP.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for call in CALLS:
            for match in call.finditer(source):
                yield match[1] or match[2], path.name


def told_or_reported():
    """Notifications and the numbers of the weekly report are written away from the page that translates them."""
    texts = lambda node: (item.value for item in ast.walk(node) if isinstance(item, ast.Constant) and isinstance(item.value, str))
    for path in (*APP.glob("services/*.py"), *APP.glob("routes/*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            name = isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", ""))
            place = {"tell": 3, "_tell": 2, "_answer": 1}.get(name)
            if place and len(node.args) > place:
                yield from ((text, path.name) for text in texts(node.args[place]))
            if path.name == "coming.py" and isinstance(node, ast.Yield) and isinstance(node.value, ast.Tuple):
                yield from ((text, path.name) for text in texts(node.value.elts[1]))
    yield from ((text, "weekly.py") for text in texts(ast.parse((APP / "services" / "weekly.py").read_text(encoding="utf-8"))) if text[:1].isupper() and not text.endswith((".", ".\n")))


def listed_in_data():
    for _name, model in inspect.getmembers(models, inspect.isclass):
        for name, value in vars(model).items():
            if name.isupper() and isinstance(value, dict):
                yield from ((label, model.__name__) for label in value.values())
    for source in (COUNTRIES, history.KINDS, history.ACTIONS, history.FIELDS, opportunities.STATES, subscriptions.STATES, subscriptions.CHARGES, subscriptions.OUTCOMES,
                   subscriptions.PER, subscriptions.STEP_DONE, INTERVALS, VAT_RATES, history.TWO_STEP, personal.NAMES, expenses.STATES, invoices.STATES, projects.STATES, equipment.STATES, people.EXPECTED, leave.ANSWERS,
                   trail.ATTENDANCE_ACTIONS, trail.LEAVE_ACTIONS, trail.ATTENDANCE_FIELDS, trail.LEAVE_FIELDS, trail.LEAVE_CHOICES["status"]):
        yield from ((label, "list") for label in source.values())
    yield from ((name, "CSV column") for name in (
        *COLUMNS, *accounts.COLUMNS, *subscriptions.CHARGE_COLUMNS, *expenses.EXPORT_COLUMNS, *invoices.EXPORT_COLUMNS, *finance.INVOICE_COLUMNS, *finance.EXPENSE_COLUMNS, *finance.VAT_COLUMNS))
    for _action, heading, _states, button in subscriptions.STEPS.values():
        yield from ((heading, "subscriptions.py"), (button, "subscriptions.py"))
    yield from ((area[1], "menu") for area in navigation.AREAS)
    for pages in ((*navigation.DAILY, navigation.CALENDAR, *navigation.ADMINISTRATION), *((*area[2], *area[3]) for area in navigation.AREAS)):
        yield from ((page[2], "menu") for page in pages)
    yield from ((name, "groups") for name in (*todo.GROUPS, *(label for label, _kinds in trail.GROUPS.values()), "Picagem", "Ausência"))
    # The names of the first expense categories are in the database.
    migration = next((APP.parent / "migrations" / "versions").glob("0013_*.py")).read_text(encoding="utf-8")
    names = next(node.value for node in ast.parse(migration).body if isinstance(node, ast.Assign) and node.targets[0].id == "CATEGORIES")
    yield from ((name, "expense categories") for name in ast.literal_eval(names).values())
    yield from ((name, "personal.py") for name in (*(name for name, _model, _column in personal.OWN), "ficheiros", "passos-das-listas", "historico-das-picagens", "historico-das-ausencias",
                                                   "historico-da-conta-e-da-ficha"))
    yield from ((label, "home cards") for label, _area in dashboard.CARDS.values())
    yield from ((step, "people.py") for steps in people.STEPS.values() for step in steps)
    for release in RELEASES:
        for title, text, *_ in release["items"]:
            yield title, "release"
            yield text, "release"


def test_every_text_has_an_english_translation():
    found = {text: place for text, place in (*written_in_code(), *told_or_reported(), *listed_in_data()) if text and text not in IGNORED}
    missing = {text: place for text, place in found.items() if text not in CATALOG}
    assert len(found) > 400, "The patterns no longer find the texts."
    assert not missing, "\n".join(f"{place}: {text}" for text, place in sorted(missing.items(), key=lambda item: item[1]))


def test_translations_keep_the_same_placeholders():
    fields = re.compile(r"\{(\w+)\}")
    different = [text for text, english in CATALOG.items() if set(fields.findall(text)) != set(fields.findall(english))]
    assert not different


def test_client_side_messages_are_unique_and_cover_js_translations():
    from app.i18n import CLIENT_MESSAGES
    assert len(CLIENT_MESSAGES) == len(set(CLIENT_MESSAGES))
    assert not [text for text in CLIENT_MESSAGES if text not in CATALOG]
    source = (APP / "static" / "leave-preview.js").read_text(encoding="utf-8")
    js_texts = set(re.findall(r"translate\('([^']+)'", source))
    js_texts.update(re.findall(r"'(\{[^']+\})'", source))
    js_texts.update(re.findall(r"'(\{year\}:[^']+)'", source))
    missing = js_texts - set(CLIENT_MESSAGES)
    assert not missing, missing
