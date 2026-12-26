"""Bank statements: read the file, avoid repeated lines and suggest what each movement was."""
import csv
from collections import Counter
from datetime import datetime, timedelta
import hashlib
import io
import re

from .. import db, history
from ..csv_files import plain_text
from ..models import BankLine, Expense, Invoice, Organisation, Payment
from ..models.customers import search_key
from ..money import MAXIMUM, parse_money
from . import expenses, invoices

ROWS = 5000
# How the columns are called in the files of Portuguese banks, without accents. Earlier names are preferred.
NAMES = {
    "date": ("data mov", "data oper", "data lanc", "data do mov", "data", "date", "booking"),
    "description": ("descri", "movimento", "details", "narrative"),
    "amount": ("montante", "valor", "importancia", "amount", "quantia"),
    "debit": ("debito", "debit"), "credit": ("credito", "credit"), "balance": ("saldo", "balance"),
}
DATES = ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d.%m.%Y", "%Y/%m/%d")
SUMMARY_LABELS = {"total", "totais", "totals", "saldo inicial", "saldo final", "opening balance", "closing balance"}
NEARBY = timedelta(days=10)


class StatementError(ValueError):
    """A file without the columns needed."""


def _columns(row):
    """Which cell holds each value, or None when this row is not the header."""
    keys = [search_key(cell) for cell in row]
    found = {}
    for field, names in NAMES.items():
        for name in names:
            position = next((index for index, key in enumerate(keys) if key.startswith(name) and index not in found.values()
                             and not (field == "amount" and key.startswith("data"))), None)
            if position is not None:
                found[field] = position
                break
    complete = "date" in found and "description" in found and ("amount" in found or "debit" in found or "credit" in found)
    return found if complete else None


def _date(text):
    # Some statements include the booking time after the date.
    day = re.split(r"[T\s](?=\d{1,2}:)", text.strip(), maxsplit=1)[0]
    for pattern in DATES:
        try:
            return datetime.strptime(day, pattern).date()
        except ValueError:
            continue
    return None


def _amount(text):
    """Signed cents, or None when the cell is empty. The sign may come before, after or as parentheses."""
    text = re.sub(r"\s", "", text).replace("\N{MINUS SIGN}", "-")
    text = re.sub(r"(?i)eur", "€", text)
    if re.search(r"[\d.,]€+[\d.,]", text):
        raise ValueError("Invalid currency placement")
    text = text.replace("€", "")
    if not text or text in ("-", "\N{EM DASH}", "\N{EN DASH}"):
        return None
    enclosed = text.startswith("(") and text.endswith(")")
    negative = enclosed or text.startswith("-") or text.endswith("-")
    if enclosed:
        text = text[1:-1]
    elif text.startswith(("+", "-")):
        text = text[1:]
    elif text.endswith(("+", "-")):
        text = text[:-1]
    cents = parse_money(text)
    if cents > MAXIMUM:
        raise ValueError("Too high")
    return -cents if negative else cents


def _statement_rows(text):
    """Choose the separator from the header and keep the first physical line of each record."""
    for delimiter in ";\t,":
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
        try:
            for record in reader:
                header = [plain_text(cell) for cell in record]
                columns = _columns(header)
                if columns:
                    break
            else:
                continue
        except csv.Error:
            # Quoted fields can look malformed with the wrong separator.
            continue
        width = len(header)
        named = max(index for index, cell in enumerate(header) if cell) + 1
        number = reader.line_num + 1
        try:
            for record in reader:
                row = [plain_text(cell) for cell in record]
                cells = {field: row[index] if index < len(row) else "" for field, index in columns.items()}
                yield number, cells, len(row) != width or any(row[named:])
                number = reader.line_num + 1
        except csv.Error as error:
            raise StatementError("Não foi possível ler o ficheiro. Guarde-o como CSV e tente de novo.") from error
        return
    raise StatementError("Não foram encontradas as colunas de data, descrição e valor.")


def read_statement(text):
    """Movements of a statement, oldest first, as dictionaries. Raises StatementError with what is wrong."""
    lines, bad, bad_dates, shifted, conflicting = [], [], [], [], []
    for number, cells, wrong_width in _statement_rows(text.lstrip("\ufeff")):
        booked_on = _date(cells["date"])
        if booked_on is None:
            # Distinguish invalid movement dates from statement headings and totals.
            has_amount = any(re.search(r"\d", cells.get(field, "")) for field in ("amount", "debit", "credit"))
            label = search_key(cells["date"] or cells["description"]).rstrip(":")
            if re.match(r"\d+[./-]\d", cells["date"]) or (has_amount and label not in SUMMARY_LABELS):
                bad_dates.append(number)
            continue
        # A stray separator can move cents into the balance even when the last cell is empty.
        if wrong_width:
            shifted.append(number)
            continue
        if not 1900 <= booked_on.year <= 9998:
            bad_dates.append(number)
            continue
        try:
            amount = _amount(cells.get("amount", ""))
            if amount is None:
                debit = _amount(cells.get("debit", "")) or 0
                credit = _amount(cells.get("credit", "")) or 0
                if debit and credit:
                    conflicting.append(number)
                    continue
                amount = abs(credit) - abs(debit)
            balance = _amount(cells.get("balance", ""))
        except ValueError:
            bad.append(number)
            continue
        if amount:
            lines.append({"booked_on": booked_on, "description": " ".join(cells["description"].split())[:300] or "—", "amount_cents": amount, "balance_cents": balance})
    if shifted:
        raise StatementError("Verifique as colunas nas linhas {rows}.", ", ".join(map(str, shifted[:10])))
    if bad_dates:
        raise StatementError("Verifique as datas nas linhas {rows}.", ", ".join(map(str, bad_dates[:10])))
    if conflicting:
        raise StatementError("Indique apenas um débito ou um crédito nas linhas {rows}.", ", ".join(map(str, conflicting[:10])))
    if bad:
        raise StatementError("Há valores que não se conseguem ler nas linhas {rows}.", ", ".join(map(str, bad[:10])))
    if not lines:
        raise StatementError("O ficheiro não tem movimentos.")
    if len(lines) > ROWS:
        raise StatementError("O ficheiro tem demasiados movimentos. Exporte um período mais curto.")
    if lines[0]["booked_on"] > lines[-1]["booked_on"] or (lines[0]["booked_on"] == lines[-1]["booked_on"] and _newest_first(lines)):
        lines.reverse()
    repeated = Counter()
    for line in lines:
        key = f"{line['booked_on']}|{line['amount_cents']}|{search_key(line['description'])}"
        line["fingerprint"] = hashlib.sha256(f"{key}|{repeated[key]}".encode()).hexdigest()
        repeated[key] += 1
    known = _known([line["fingerprint"] for line in lines])
    for line in lines:
        line["known"] = line["fingerprint"] in known
    return lines


def _newest_first(lines):
    """For a single day, the balances show the order: each one includes the movement on its line."""
    return len(lines) > 1 and None not in (lines[0]["balance_cents"], lines[1]["balance_cents"]) and \
        lines[0]["balance_cents"] - lines[0]["amount_cents"] == lines[1]["balance_cents"]


def _known(fingerprints):
    found = set()
    for start in range(0, len(fingerprints), 500):
        found.update(db.session.scalars(db.select(BankLine.fingerprint).where(BankLine.fingerprint.in_(fingerprints[start:start + 500]))))
    return found


def lock_import():
    """One import at a time, so two people sending the same statement do not both add its movements."""
    if db.session.get_bind().dialect.name == "postgresql":
        db.session.execute(db.text("LOCK TABLE bank_line IN SHARE ROW EXCLUSIVE MODE"))


def save(lines, person):
    new = [line for line in lines if not line["known"]]
    db.session.add_all(BankLine(imported_by_id=person.id, **{name: value for name, value in line.items() if name != "known"}) for line in new)
    db.session.flush()
    return len(new)


def last_balance():
    """The newest movement that came with a balance."""
    return BankLine.query.filter(BankLine.balance_cents.is_not(None)).order_by(BankLine.booked_on.desc(), BankLine.id.desc()).first()


# ── What a movement was ──

def suggestions_for(lines):
    """Likely records for every unmatched movement on the page, using at most three queries."""
    lines = list(lines)
    result = {line.id: [] for line in lines}
    neg = [line for line in lines if line.amount_cents < 0]
    pos = [line for line in lines if line.amount_cents > 0]
    if neg:
        amounts = {-line.amount_cents for line in neg}
        earliest, latest = min(line.booked_on for line in neg) - NEARBY, max(line.booked_on for line in neg) + NEARBY
        by_amount = {}
        for item in Expense.query.filter(Expense.status == Expense.APPROVED, Expense.total_cents.in_(amounts), ~Expense.bank_line.has(),
                                         db.or_(Expense.paid_on.is_(None), Expense.paid_on.between(earliest, latest))).order_by(Expense.id):
            by_amount.setdefault(item.total_cents, []).append(item)
        for line in neg:
            near = (line.booked_on - NEARBY, line.booked_on + NEARBY)
            found = [item for item in by_amount.get(-line.amount_cents, ()) if item.paid_on is None or near[0] <= item.paid_on <= near[1]][:50]
            result[line.id] = [("expense", item) for item in sorted(found, key=lambda item: abs((item.paid_on or item.due_on or item.spent_on) - line.booked_on))[:5]]
    if pos:
        amounts = {line.amount_cents for line in pos}
        earliest, latest = min(line.booked_on for line in pos) - NEARBY, max(line.booked_on for line in pos) + NEARBY
        paid_by_amount = {}
        for item in Payment.query.options(db.joinedload(Payment.invoice).joinedload(Invoice.organisation)).filter(
                Payment.kind == Payment.RECEIVED, Payment.amount_cents.in_(amounts), ~Payment.bank_line.has(),
                Payment.paid_on.between(earliest, latest)).order_by(Payment.id):
            paid_by_amount.setdefault(item.amount_cents, []).append(item)
        waiting = Invoice.query.join(Organisation).options(db.contains_eager(Invoice.organisation)).filter(
            Invoice.voided_on.is_(None), Invoice.total_cents - Invoice.paid_cents >= min(amounts)).order_by(Invoice.due_on).limit(500).all()
        for line in pos:
            near = (line.booked_on - NEARBY, line.booked_on + NEARBY)
            paid = [("payment", item) for item in paid_by_amount.get(line.amount_cents, ()) if near[0] <= item.paid_on <= near[1]][:5]
            text = search_key(line.description)

            def score(invoice):
                return ((search_key(invoice.number) in text) * 4 + (invoice.balance_cents == line.amount_cents) * 2 + (invoice.organisation.name_key in text))

            best = sorted((item for item in waiting if item.balance_cents >= line.amount_cents and score(item)), key=lambda item: (-score(item), item.due_on))
            result[line.id] = (paid + [("invoice", item) for item in best])[:5]
    return result


def suggestions(line):
    """Likely records for a movement: (kind, record), best first."""
    return suggestions_for([line])[line.id]


def match(line, kind, item, person, day):
    """Say what a movement was. Records the payment when it did not exist yet."""
    if line.state != "porconferir":
        raise StatementError("Este movimento já está tratado.")
    if kind == "invoice" and line.amount_cents > 0:
        line.payment = invoices.add_payment(item, Payment.RECEIVED, line.booked_on, line.amount_cents, "", person, day)
    elif kind == "payment" and line.amount_cents == item.amount_cents and item.kind == Payment.RECEIVED and not item.bank_line:
        line.payment = item
    elif kind == "expense" and -line.amount_cents == item.total_cents and item.status == Expense.APPROVED and not item.bank_line:
        if item.paid_on is None:
            history.save(item, paid_on=line.booked_on)
            expenses.repaid(item)
        line.expense = item
    else:
        raise StatementError("O valor deste registo não corresponde ao movimento.")
    db.session.flush()
