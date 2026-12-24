"""Every Portuguese text in the interface has an English translation."""
import inspect
import re
from pathlib import Path

from app import history, models, navigation
from app.countries import COUNTRIES
from app.i18n import CATALOG
from app.models.subscriptions import INTERVALS
from app.routes import opportunities, subscriptions
from app.routes.releases import RELEASES
from app.services.customers import COLUMNS

APP = Path(__file__).parent.parent / "app"
QUOTED = r"""(?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")"""
CALLS = (re.compile(r"\b_\(\s*" + QUOTED), re.compile(r"\bflash\(\s*" + QUOTED), re.compile(r"\.fail\(\s*[^,()]+,\s*" + QUOTED),
         re.compile(r"\bdone\(\s*" + QUOTED), re.compile(r"\b(?:done|flash)\([^\n]* else " + QUOTED), re.compile(r"\b_paid\(\s*" + QUOTED), re.compile(r"raise SubscriptionError\(\s*" + QUOTED), re.compile(r"\bmessage = " + QUOTED))
IGNORED = {
    "—", "error",  # A sign, and the category of a message.
    "{label}: {time} ocorre duas vezes por causa da mudança de hora. ",  # The rest of this text is on the next line.
    "{value} does not exist in {zone}", "{value} is ambiguous in {zone}; specify fold=0 or fold=1",  # Never shown to people.
}


def written_in_code():
    for path in (*APP.rglob("*.html"), *APP.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        for call in CALLS:
            for match in call.finditer(source):
                yield match[1] or match[2], path.name


def listed_in_data():
    for _name, model in inspect.getmembers(models, inspect.isclass):
        for name, value in vars(model).items():
            if name.isupper() and isinstance(value, dict):
                yield from ((label, model.__name__) for label in value.values())
    for source in (COUNTRIES, history.KINDS, history.ACTIONS, history.FIELDS, opportunities.STATES, subscriptions.STATES, subscriptions.CHARGES, subscriptions.OUTCOMES,
                   subscriptions.PER, subscriptions.STEP_DONE, INTERVALS):
        yield from ((label, "list") for label in source.values())
    yield from ((name, "CSV column") for name in (*COLUMNS, *subscriptions.CHARGE_COLUMNS))
    for _action, heading, _states, button in subscriptions.STEPS.values():
        yield from ((heading, "subscriptions.py"), (button, "subscriptions.py"))
    for pages in ((*navigation.DAILY, navigation.CALENDAR, *navigation.ADMINISTRATION), *(area[3] for area in navigation.AREAS)):
        yield from ((page[2], "menu") for page in pages)
    for release in RELEASES:
        for title, text, *_ in release["items"]:
            yield title, "release"
            yield text, "release"


def test_every_text_has_an_english_translation():
    found = {text: place for text, place in (*written_in_code(), *listed_in_data()) if text and text not in IGNORED}
    missing = {text: place for text, place in found.items() if text not in CATALOG}
    assert len(found) > 400, "The patterns no longer find the texts."
    assert not missing, "\n".join(f"{place}: {text}" for text, place in sorted(missing.items(), key=lambda item: item[1]))


def test_translations_keep_the_same_placeholders():
    fields = re.compile(r"\{(\w+)\}")
    different = [text for text, english in CATALOG.items() if set(fields.findall(text)) != set(fields.findall(english))]
    assert not different
