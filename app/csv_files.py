"""CSV that opens correctly in Excel and can be imported again."""
import csv
import io

from flask import Response

from .i18n import CATALOG, gettext as _

FORMULA = ("=", "+", "-", "@", "\t", "\r", "\n")


def csv_text(value):
    """Keep a spreadsheet from running text that looks like a formula."""
    value = value or ""
    return "'" + value if value.startswith(FORMULA) or value.lstrip().startswith(FORMULA) else value


def plain_text(value):
    """Undo csv_text when a file exported here comes back."""
    value = (value or "").strip()
    return value[1:].strip() if value.startswith("'") and (value[1:].startswith(FORMULA) or value[1:].lstrip().startswith(FORMULA)) else value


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


class ImportFileError(ValueError):
    """The file as a whole cannot be used."""


def read_table(rows, columns, limit):
    """The number of each line and its values in the order of columns, whose names may be in either language. The first
    column is required; any other that is missing counts as empty."""
    from .models.customers import search_key

    # A blank spreadsheet row still occupies a row number, but does not count towards the import limit.
    numbered = ((number, row) for number, row in enumerate(rows, start=1) if any(row))
    header_number, header = next(numbered, (None, None))
    if header is None:
        raise ImportFileError(_("O ficheiro está vazio."))
    names = {search_key(name): index for index, column in enumerate(columns) for name in (column, CATALOG.get(column, column))}
    found = {}
    for position, cell in enumerate(header):
        index = names.get(search_key(cell))
        if index is None:
            continue
        if index in found:
            raise ImportFileError(_("A coluna «{column}» aparece mais de uma vez.", column=_(columns[index])))
        found[index] = position
    if 0 not in found:
        raise ImportFileError(_("Falta a coluna «{column}» no cabeçalho da linha {n}.", column=_(columns[0]), n=header_number))
    items = []
    for number, row in numbered:
        if len(items) >= limit:
            raise ImportFileError(_("O ficheiro tem mais de {limit} linhas. Divida-o em partes.", limit=limit))
        if len(row) > len(header):
            raise ImportFileError(_("A linha {n} tem mais colunas do que o cabeçalho.", n=number))
        for position, cell in enumerate(row):
            if cell.strip() and not header[position].strip():
                raise ImportFileError(_("A linha {n} tem dados na coluna {column}, que não tem título.", n=number, column=position + 1))
        values = [row[found[index]].strip() if found.get(index, len(row)) < len(row) else "" for index in range(len(columns))]
        items.append((number, values))
    return items


def read_rows(text):
    """All rows, whichever separator the file uses. Raises csv.Error when it cannot be read."""
    text = text.lstrip("\ufeff")
    first = next((line for line in text.splitlines() if line.strip()), "")
    delimiter = max(";,\t", key=first.count)
    for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True):
        yield [plain_text(cell) for cell in row]
