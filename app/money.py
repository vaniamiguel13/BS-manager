"""Amounts are whole cents; people read and type them in their own notation."""
import re

from .i18n import get_language

MAXIMUM = 99_999_999_999  # €999,999,999.99
# Thousands may be separated by a dot, a comma or spaces, and decimals by the other sign.
AMOUNT = re.compile(r"(\d{1,3}(?:([.,])\d{3})(?:\2\d{3})*|\d+)(?:([.,])(\d{1,2}))?", re.ASCII)


def parse_money(text):
    match = AMOUNT.fullmatch(re.sub(r"[\s€]", "", text))
    if not match or (match[2] and match[2] == match[3]):
        raise ValueError("Not an amount")
    return int(re.sub(r"\D", "", match[1])) * 100 + int((match[4] or "0").ljust(2, "0"))


def format_money(cents, decimals=2):
    """1 250,50 € in Portuguese and €1,250.50 in English."""
    if cents is None:
        return ""
    english = get_language() == "en"
    if not decimals:
        cents = round(cents / 100) * 100
    whole, rest = divmod(abs(cents), 100)
    text = f"{whole:,}" if english else f"{whole:,}".replace(",", "\N{NO-BREAK SPACE}")
    if decimals:
        text += ("." if english else ",") + f"{rest:02d}"
    sign = "-" if cents < 0 else ""
    return f"{sign}€{text}" if english else f"{sign}{text}\N{NO-BREAK SPACE}€"


def monthly_cents(yearly):
    """Round a twelfth of annual revenue to the nearest cent, ties away from zero."""
    amount = (abs(yearly) + 6) // 12
    return -amount if yearly < 0 else amount


def vat_within(total, rate):
    """The VAT included in a total, to the cent."""
    return (2 * total * rate + 100 + rate) // (2 * (100 + rate))


def vat_added(net, rate):
    """The VAT to add to an amount, to the cent."""
    return (2 * net * rate + 100) // 200


def format_units(hundredths):
    """1250 as 12,5 in Portuguese and 12.5 in English."""
    text = f"{hundredths / 100:.2f}".rstrip("0").rstrip(".")
    return text if get_language() == "en" else text.replace(".", ",")


def format_percent(points):
    """750 hundredths of a percent as 7,5% in Portuguese and 7.5% in English."""
    return format_units(points) + "%"


def edit_money(cents):
    """The amount as shown inside a form field, without a symbol or separators."""
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    whole, rest = divmod(abs(cents), 100)
    return f"{sign}{whole}{'.' if get_language() == 'en' else ','}{rest:02d}"
