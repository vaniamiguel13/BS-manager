"""CSV that opens correctly in Excel and can be imported again."""
import csv
import io

from flask import Response

FORMULA = ("=", "+", "-", "@", "\t", "\r", "\n")


def csv_text(value):
    """Keep a spreadsheet from running text that looks like a formula."""
    value = value or ""
    return "'" + value if value.lstrip().startswith(FORMULA) else value


def plain_text(value):
    """Undo csv_text when a file exported here comes back."""
    value = (value or "").strip()
    return value[1:] if value.startswith("'") and value[1:].lstrip().startswith(FORMULA) else value


def csv_response(filename, header, rows):
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(header)
    writer.writerows(rows)
    return Response("\N{ZERO WIDTH NO-BREAK SPACE}" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={filename}.csv", "Cache-Control": "no-store"})


def decode(data):
    """Text of a CSV saved by this app, by Google Sheets or by Excel in Portugal."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def read_rows(text):
    """All rows, whichever separator the file uses. Raises csv.Error when it cannot be read."""
    first = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = max(";,\t", key=first.count)
    return [[plain_text(cell) for cell in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter, strict=True)
            if any(cell.strip() for cell in row)]
