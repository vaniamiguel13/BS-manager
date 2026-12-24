"""Read a submitted form once: clean each value and keep every problem next to its field."""
from datetime import date, timedelta
import re

from .attendance_time import NonexistentLocalTime, local_to_utc
from .i18n import flash, gettext as _
from .money import MAXIMUM, edit_money, parse_money
from .utils import now, parse_date, parse_datetime, parse_hours

EMAIL = re.compile(r"[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+")


def shown(value):
    """How a stored value looks inside a form control."""
    if value is None or value is False:
        return ""
    if value is True:
        return "1"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (list, tuple, set)):
        return ",".join(sorted(map(str, value)))
    return str(value)


class Form:
    """The values, errors and concurrent changes of one form.

    Without submitted data it shows the initial values. After a rejected request it shows
    exactly what was typed.
    """

    def __init__(self, initial=None, submitted=None, version=None):
        self.initial = {name: shown(value) for name, value in (initial or {}).items()}
        # Fields with several values, such as the people of a project.
        self.lists = {name for name, value in (initial or {}).items() if isinstance(value, (list, tuple, set))}
        self.submitted, self.version = submitted, version
        self.errors, self.current, self.stale = {}, {}, False

    # ── Shown by the templates ──

    def value(self, name):
        if self.submitted is not None and name in self.lists:
            return self.raw(name)
        source = self.initial if self.submitted is None else self.submitted
        return source.get(name, "")

    def is_first_error(self, name):
        return next(iter(self.errors), None) == name

    # ── Read by the routes. Each returns the clean value, or None after recording an error. ──

    def fail(self, name, message, /, **values):
        self.errors.setdefault(name, _(message, **values))

    def raw(self, name):
        if name in self.lists:
            return shown(self.submitted.getlist(name))
        return self.submitted.get(name, "").replace("\r\n", "\n").strip()

    def text(self, name, limit, required=False):
        value = self.raw(name)
        if required and not value:
            self.fail(name, "Preencha este campo.")
        elif len(value) > limit:
            self.fail(name, "Use no máximo {limit} caracteres.", limit=limit)
        return value

    def email(self, name):
        value = self.text(name, 255).lower()
        if value and not EMAIL.fullmatch(value):
            self.fail(name, "Indique um email válido.")
        return value

    def checked(self, name):
        return bool(self.submitted.get(name))

    def choice(self, name, options, required=True):
        value = self.raw(name)
        if value in options:
            return value
        if value or required:
            self.fail(name, "Escolha uma opção da lista.")
        return None

    def record(self, name, records, required=False):
        """The chosen record out of those offered."""
        value = self.raw(name)
        found = next((item for item in records if str(item.id) == value), None)
        if found is None and (value or required):
            self.fail(name, "Escolha uma opção da lista.")
        return found

    def many(self, name, records):
        """The chosen records out of those offered, for a field that starts as a list."""
        chosen = {value for value in self.submitted.getlist(name) if value}
        found = [item for item in records if str(item.id) in chosen]
        if len(found) != len(chosen):
            self.fail(name, "Escolha uma opção da lista.")
        return found

    def hours(self, name, limit):
        """Hours and minutes, or None when empty."""
        raw = self.raw(name)
        try:
            value = parse_hours(raw) if raw else None
        except ValueError:
            value = 0
        if value is not None and not 0 < value <= limit:
            self.fail(name, "Indique as horas como 1:30 ou 1,5, até {limit}.", limit=limit)
            return None
        return value

    def date(self, name, required=False):
        raw = self.raw(name)
        value = parse_date(raw)
        if raw and (value is None or not 1900 <= value.year <= 9998):
            self.fail(name, "Indique uma data válida.")
            return None
        if required and not raw:
            self.fail(name, "Indique a data.")
        return value

    def money(self, name, required=False):
        """An amount in cents."""
        raw = self.raw(name)
        if not raw:
            if required:
                self.fail(name, "Indique o valor.")
            return None
        try:
            value = parse_money(raw)
        except ValueError:
            self.fail(name, "Indique um valor como {example}.", example=edit_money(125050))
            return None
        if value > MAXIMUM:
            self.fail(name, "O valor é demasiado alto.")
            return None
        return value

    def integer(self, name, minimum, maximum):
        """A whole number within limits."""
        raw = self.raw(name)
        value = int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 10 else None
        if value is None or not minimum <= value <= maximum:
            self.fail(name, "Indique um número entre {minimum} e {maximum}.", minimum=minimum, maximum=maximum)
            return None
        return value

    def quantity(self, name):
        """An amount with up to two decimals, in hundredths, such as 12,5 kilometres."""
        try:
            value = parse_money(self.raw(name))
        except ValueError:
            value = 0
        if not 0 < value <= 10_000_000:
            self.fail(name, "Indique uma quantidade superior a zero.")
            return None
        return value

    def percent(self, name):
        """A percentage up to 100 in hundredths, so 7,5 is 750. Empty is zero."""
        try:
            value = parse_money(self.raw(name).replace("%", "") or "0")
        except ValueError:
            value = None
        if value is None or value > 10000:
            self.fail(name, "Indique uma percentagem entre 0 e 100.")
            return None
        return value

    def day(self, name, first, last):
        """A date within limits."""
        value = self.date(name, required=True)
        if value and not first <= value <= last:
            self.fail(name, "Indique uma data entre {first} e {last}.", first=first.strftime("%d/%m/%Y"), last=last.strftime("%d/%m/%Y"))
            return None
        return value

    def moment(self, name, required=True):
        """A local date and time that has already passed, as a UTC instant."""
        value = parse_datetime(self.raw(name))
        if value is None or not 1900 <= value.year <= 9998:
            if required or self.raw(name):
                self.fail(name, "Indique a data e a hora.")
            return None
        if value > now() + timedelta(minutes=5):
            self.fail(name, "A data não pode ser no futuro.")
            return None
        try:
            return local_to_utc(value, fold=0)
        except NonexistentLocalTime:
            self.fail(name, "Essa hora não existe por causa da mudança de hora. Escolha outra hora.")
            return None

    def accepted(self, version=None):
        """Whether the values can be saved. Pass the record's version when changing one.

        If someone else saved first, what was typed stays in the form with the saved value under
        each field that differs. The person decides, instead of losing work or overwriting it.
        """
        self.stale = version is not None and self.submitted.get("version") != str(version)
        if self.stale:
            self.current = {name: value for name, value in self.initial.items() if value != self.raw(name)}
            flash("Alguém alterou este registo depois de o ter aberto. Compare os valores guardados e guarde de novo.", "error")
        elif self.errors:
            flash("Reveja os campos assinalados.", "error")
        return not self.errors and not self.stale

    @property
    def status(self):
        """The HTTP status of the page that shows this form."""
        if self.submitted is None:
            return 200
        return 409 if self.stale else 400
