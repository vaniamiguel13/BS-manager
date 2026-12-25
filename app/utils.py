from datetime import date, datetime, timedelta
from functools import wraps
import re
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from flask import abort, current_app, has_app_context, request, url_for
from flask_login import current_user
from .i18n import gettext as _
from .money import format_money, format_percent, format_units, monthly_cents

MONTHS = [
    "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
]


WEEKDAYS = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]


def now():
    """Hora local (sem tzinfo) no fuso horário da empresa, independente do fuso do servidor."""
    tz = current_app.config["APP_TIMEZONE"] if has_app_context() else "Europe/Lisbon"
    return datetime.now(ZoneInfo(tz)).replace(tzinfo=None, microsecond=0)


def today():
    return now().date()


def full_url(endpoint, **values):
    """An address to use outside the app. Behind the HTTPS tunnel the app itself only sees HTTP."""
    return url_for(endpoint, **values, _external=True, _scheme="https" if current_app.config["SESSION_COOKIE_SECURE"] else None)


def query_url(endpoint, **extra):
    """Build an address for endpoint carrying current query values without passing untrusted keys to url_for."""
    params = request.args.to_dict(flat=False)
    for key, value in extra.items():
        if value is None:
            params.pop(key, None)
        else:
            params[key] = [str(value)]
    query = urlencode(params, doseq=True)
    base = url_for(endpoint, **(request.view_args or {})) if endpoint == request.endpoint else url_for(endpoint)
    return f"{base}?{query}" if query else base


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)

    return wrapper


def area_required(*areas, edit=False):
    """Limit a view to administrators and people given one of these business areas."""
    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated or not any(current_user.can(area, edit) for area in areas):
                abort(403)
            return view(*args, **kwargs)

        return wrapper

    return decorator


def parse_month(value):
    """Converte 'AAAA-MM' em (primeiro dia, primeiro dia do mês seguinte). Por omissão: mês atual."""
    try:
        first = datetime.strptime(value, "%Y-%m").date().replace(day=1)
    except (TypeError, ValueError):
        first = today().replace(day=1)
    if not 1900 <= first.year <= 9998:
        abort(400)
    following = (first + timedelta(days=32)).replace(day=1)
    return first, following


def parse_date(value, default=None):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return default


def parse_datetime(value, default=None):
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(value, fmt)
        except (TypeError, ValueError):
            continue
    return default


def format_hours(value):
    """Formata horas (float ou timedelta) como '7h05'."""
    if isinstance(value, timedelta):
        value = value.total_seconds() / 3600
    total_minutes = int(round((value or 0) * 60))
    sign = "-" if total_minutes < 0 else ""
    h, m = divmod(abs(total_minutes), 60)
    return f"{sign}{h}h{m:02d}"


def format_balance(value):
    """A difference in hours, always with its sign: +1h20 or -0h30."""
    text = format_hours(value)
    return text if text.startswith("-") or text == "0h00" else f"+{text}"


def format_days(value):
    """Days with halves: 1,5 in Portuguese and 1.5 in English."""
    return format_units(round((value or 0) * 100))


HOURS = re.compile(r"(?=[.,]?\d)(\d{0,4})(?:[.,](\d{1,4}))?|(\d{1,4})[:h](\d{2})?|(\d{1,4}) ?m(?:in)?", re.ASCII)


def parse_hours(text):
    """Hours written as 1,5 or 1:30 or 1h30 or 90m, to the minute. Anything else raises ValueError."""
    found = HOURS.fullmatch((text or "").strip().lower())
    if not found or int(found[4] or 0) > 59:
        raise ValueError(text)
    whole, fraction, hour, minute, minutes = found.groups()
    if minutes:
        return int(minutes) / 60
    if hour:
        return int(hour) + int(minute or 0) / 60
    return round(float(f"{whole or 0}.{fraction or 0}") * 60) / 60


def edit_hours(value):
    """Hours the way a form shows them: 8 or 1:30."""
    whole, minutes = divmod(round((value or 0) * 60), 60)
    return f"{whole}:{minutes:02d}" if minutes else str(whole)


def format_recorded(value):
    """Show an audit snapshot's ISO date or instant in local time; other values unchanged."""
    if not isinstance(value, str) or len(value) < 10:
        return value
    try:
        if len(value) == 10:
            return date.fromisoformat(value).strftime("%d/%m/%Y")
        instant = datetime.fromisoformat(value)
    except ValueError:
        return value
    if instant.tzinfo is not None:  # Aware instants are UTC; legacy naive values are shown as recorded.
        instant = instant.astimezone(ZoneInfo(current_app.config["APP_TIMEZONE"]))
    return instant.strftime("%d/%m/%Y %H:%M:%S")


def time_step(value):
    """Show seconds only when the recorded time has them; new times need just HH:MM."""
    return "1" if len(value or "") > 16 and not value.endswith(":00") else "60"


def option_pairs(options):
    """(value, text) for a list of choices: codes with translated labels, or records with a name."""
    if isinstance(options, dict):
        return [(value, _(label)) for value, label in options.items()]
    return [(str(item.id), item.name) for item in options]


def register_template_helpers(app):
    from .services import settings

    app.jinja_env.globals["option_pairs"] = option_pairs
    app.jinja_env.globals["query_url"] = query_url
    app.jinja_env.filters["time_step"] = time_step
    app.jinja_env.filters["recorded"] = format_recorded
    app.jinja_env.filters["hours"] = format_hours
    app.jinja_env.filters["edit_hours"] = edit_hours
    app.jinja_env.filters["balance"] = format_balance
    app.jinja_env.filters["days"] = format_days
    app.jinja_env.filters["money"] = format_money
    app.jinja_env.filters["monthly_cents"] = monthly_cents
    app.jinja_env.filters["percent"] = format_percent
    app.jinja_env.filters["units"] = format_units
    app.jinja_env.filters["d"] = lambda v: v.strftime("%d/%m/%Y") if v else ""
    app.jinja_env.filters["dt"] = lambda v: v.strftime("%d/%m/%Y %H:%M") if v else ""
    app.jinja_env.filters["weekday"] = lambda v: _(WEEKDAYS[v.weekday()]) if v else ""
    app.jinja_env.filters["t"] = lambda v: v.strftime("%H:%M") if v else ""

    @app.context_processor
    def inject_globals():
        return {
            "company_name": lambda: settings.get(settings.COMPANY),
            "today": today(),
            "clocked_in": current_user.is_authenticated and current_user.open_session() is not None,
            "month_name": lambda m: _(MONTHS[m - 1]),
        }

    @app.template_filter("month_label")
    def month_label(d: date):
        return f"{_(MONTHS[d.month - 1])} {d.year}"
