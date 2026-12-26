"""The month in numbers, the outlook, the file for the accountant and the bank statement."""
import csv
import io
import threading
import zipfile
from datetime import date, datetime

import pytest

from app import db
from app.models import BankLine, Charge, Expense, Invoice, Payment, Plan
from app.services import bank, finance

from test_customers import PDF, add, version  # noqa: F401
from test_expenses import claim, cost, cost_form, decide, money, recurring_form  # noqa: F401
from test_invoices import books, invoice_form, receive, register, state  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_subscriptions import subscribe

STATEMENT = """Conta;0000 0000 0000
Data Mov.;Data Valor;Descrição do Movimento;Débito;Crédito;Saldo Contabilístico
09-03-2026;09-03-2026;TRF DE HOSPITAL NORTE FT 2026/1;;123,00;1.110,70
06-03-2026;06-03-2026;COMPRA LOJA;12,30;;987,70
02-03-2026;02-03-2026;COMISSÃO;1,00;;1.000,00
02-03-2026;02-03-2026;COMISSÃO;1,00;;1.001,00
Total;;;14,30;123,00;
"""


def numbers(app, day=date(2026, 3, 10)):
    with app.app_context():
        return [(row.month.isoformat()[:7], row.received, row.spent) for row in finance.by_month(day) if row.received or row.spent]


# ── The month ──

def test_month_adds_what_really_came_in_and_went_out(books):
    app, _ids, first, second = books
    client, admin = login(app, "finance"), login(app, "admin")
    paid = register(client, first)
    receive(app, client, paid, "23", paid_on="2026-02-20")
    receive(app, client, paid, "50")
    receive(app, client, paid, "50", kind="credito")  # A credit note is not money.
    cost(client, total="30", paid_on="2026-03-02", spent_on="2026-03-01")
    cost(client, total="99")  # Not paid yet.
    plan_id, = add(app, Plan(name="Base", monthly_cents=10000))
    for organisation_id in (first, second):
        subscription_id = subscribe(admin, plan_id, organisation_id)
        admin.get(f"/subscricoes/{subscription_id}")
    with app.app_context():
        charges = [item.id for item in Charge.query.filter(Charge.period_start == date(2026, 3, 10))]
    for charge_id in charges:  # Received without an invoice in the register: with VAT in Portugal, without it abroad.
        assert client.post(f"/subscricoes/pagamentos/{charge_id}/recebido", data={"version": "1"}).status_code == 302
    assert numbers(app) == [("2026-02", 2300, 0), ("2026-03", 5000 + 12300 + 10000, 3000)]
    page = client.get("/financas/?mes=2026-03").text
    assert "273,00\N{NO-BREAK SPACE}€" in page and "243,00\N{NO-BREAK SPACE}€" in page and "Software e serviços online" in page
    assert client.get("/financas/?mes=2025-01").status_code == 200 and client.get("/financas/?mes=nada").status_code == 200


def test_outlook_counts_late_expected_and_repeating_amounts(books):
    app, _ids, first, _second = books
    client = login(app, "finance")
    register(client, first, due_on="2026-03-05")  # Late: counts in this month.
    register(client, first, number="FT 2026/2", due_on="2026-04-05", net="10")
    cost(client, total="40", due_on="2026-04-20")
    client.post("/financas/recorrentes/nova", data=recurring_form(starts_on="2026-03-20", total="100", payment_days="0"))
    plan_id, = add(app, Plan(name="Base", monthly_cents=10000))
    subscribe(login(app, "admin"), plan_id, first, starts_on="2026-03-15", payment_days="0")
    subscribe(login(app, "admin"), plan_id, first, starts_on="2026-03-20", charges_from="2026-06-01", payment_days="0")
    with app.app_context():
        db.session.add(BankLine(booked_on=date(2026, 3, 9), description="Saldo", amount_cents=1, balance_cents=50000, fingerprint="x", imported_by_id=1))
        db.session.commit()
        rows, statement = finance.outlook(date(2026, 3, 10))
        assert [(row.month.month, row.received, row.spent) for row in rows] == [
            (3, 12300 + 12300, 10000), (4, 1230 + 12300, 4000 + 10000), (5, 12300, 10000)]
        assert statement.balance_cents == 50000 and [row.balance for row in rows] == [64600, 64130, 66430]


def test_home_page_lists_what_finance_has_to_do(books):
    app, _ids, first, _second = books
    client = login(app, "finance")
    register(client, first, issued_on="2026-01-01", due_on="2026-02-01")
    cost(client, due_on="2026-03-12")
    claim(login(app))
    decide(app, client, claim(login(app, "other")))
    page = client.get("/").text
    for text in ("Finanças a tratar", "Despesas por aprovar", "Reembolsos por pagar", "Contas a pagar nos próximos 7 dias", "Faturas em atraso"):
        assert text in page, text
    assert "Finanças a tratar" not in login(app).get("/").text


# ── For the accountant ──

def test_pack_has_the_month_with_totals_and_documents(books):
    app, _ids, first, second = books
    client = login(app, "finance")
    invoice_id = register(client, first, file=(io.BytesIO(PDF), "fatura.pdf"))
    register(client, second, number="FT 2026/2", vat_rate="0", issued_on="2026-03-10")
    register(client, second, number="FT 2025/9", vat_rate="0", issued_on="2026-02-28", due_on="2026-03-30")
    voided = register(client, first, number="FT 2026/3")
    client.post(f"/faturas/{voided}/anular", data={"version": "1"})
    receive(app, client, invoice_id, "24,60", kind="credito")
    cost(client, description="=CMD()", supplier="../../etc", total="106", vat_rate="6", spent_on="2026-03-05", paid_on="2026-03-06", file=(io.BytesIO(PDF), "x.pdf"))
    claim(login(app))  # Not approved, so it is not a cost yet.
    response = client.get("/financas/contabilista?mes=2026-03")
    assert response.status_code == 200 and response.headers["Content-Disposition"] == "attachment; filename=contabilidade-2026-03.zip"
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        assert archive.testzip() is None
        names = archive.namelist()
        tables = {name: list(csv.reader(io.StringIO(archive.read(name).decode("utf-8-sig")), delimiter=";")) for name in names if name.endswith(".csv")}
        documents = [name for name in names if not name.endswith(".csv")]
        assert all(archive.read(name) == PDF for name in documents)
    assert set(tables) == {"faturas.csv", "despesas.csv", "iva.csv"}
    assert len(documents) == 2 and all(".." not in name and name.count("/") == 1 and name.endswith(".pdf") for name in documents)
    assert [row[0] for row in tables["faturas.csv"][1:]] == ["FT 2026/1", "FT 2026/3", "FT 2026/2"]
    assert tables["faturas.csv"][1][5:12] == ["100,00", "23%", "23,00", "123,00", "0,00", "24,60", "Paga em parte"]
    assert tables["despesas.csv"][1][3] == "'=CMD()" and len(tables["despesas.csv"]) == 2
    assert tables["iva.csv"][1:] == [["Faturas emitidas", "23%", "100,00", "23,00", "123,00"], ["Faturas emitidas", "Isento ou 0%", "100,00", "0,00", "100,00"],
                                     ["Notas de crédito", "23%", "-20,00", "-4,60", "-24,60"], ["Despesas", "6%", "100,00", "6,00", "106,00"]]
    client.post("/language", data={"language": "en", "next": "/"})
    with zipfile.ZipFile(io.BytesIO(client.get("/financas/contabilista?mes=2026-03").data)) as archive:
        assert "vat.csv" in archive.namelist()


def test_pack_rounds_partial_credit_note_vat_to_nearest_cent(books):
    app, _ids, first, _second = books
    client = login(app, "finance")
    invoice_id = register(client, first, net="100", vat_rate="23")
    receive(app, client, invoice_id, "10", kind="credito")
    response = client.get("/financas/contabilista?mes=2026-03")
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        vat_rows = list(csv.reader(io.StringIO(archive.read("iva.csv").decode("utf-8-sig")), delimiter=";"))
    assert ["Notas de crédito", "23%", "-8,13", "-1,87", "-10,00"] in vat_rows


def test_credit_rounding_is_per_invoice_and_ignores_cash_receipts(books):
    app, _ids, first, _second = books
    client = login(app, "finance")
    for number in ("FT 2026/1", "FT 2026/2"):
        invoice_id = register(client, first, number=number, net="100", vat_rate="23")
        assert receive(app, client, invoice_id, "1").status_code == 302
        assert receive(app, client, invoice_id, "0,02", kind="credito").status_code == 302
    with zipfile.ZipFile(io.BytesIO(client.get("/financas/contabilista?mes=2026-03").data)) as archive:
        rows = csv.reader(io.StringIO(archive.read("iva.csv").decode("utf-8-sig")), delimiter=";")
        assert ["Notas de crédito", "23%", "-0,04", "0,00", "-0,04"] in rows


@pytest.mark.parametrize("first_credit", ["2026-02-28", "2026-03-01"])
def test_split_credit_notes_reverse_exactly_the_invoiced_vat(books, first_credit):
    app, _ids, first, _second = books
    client = login(app, "finance")
    invoice_id = register(client, first, issued_on="2026-02-01", net="100", vat_rate="23")
    for day in ("2026-03-04", first_credit, "2026-03-08"):
        assert receive(app, client, invoice_id, "41", kind="credito", paid_on=day).status_code == 302

    def credits(month):
        response = client.get(f"/financas/contabilista?mes={month}")
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            rows = csv.reader(io.StringIO(archive.read("iva.csv").decode("utf-8-sig")), delimiter=";")
            return [row[2:] for row in rows if row[0] == "Notas de crédito"]

    if first_credit == "2026-02-28":
        assert credits("2026-02") == [["-33,33", "-7,67", "-41,00"]]
        assert credits("2026-03") == [["-66,67", "-15,33", "-82,00"]]
    else:
        assert credits("2026-02") == []
        assert credits("2026-03") == [["-100,00", "-23,00", "-123,00"]]


# ── Reading a statement ──

@pytest.fixture
def reader(money):  # noqa: F811
    app, _ids = money

    def read(text):
        with app.app_context():
            return [(line["booked_on"].isoformat(), line["amount_cents"], line["balance_cents"]) for line in bank.read_statement(text)]
    return read


@pytest.mark.parametrize("text", [
    "Data;Descrição;Montante;Saldo\n2026-03-01;A;-10,50;89,50\n2026-03-02;B;1.200,00;1.289,50\n",
    "Data;Descrição;Montante;Saldo\n02/03/2026;B;+1 200,00 EUR;1.289,50\n01/03/2026;A;10,50-;89,50\n",
    "Extrato de março\n\nDATA LANÇ.\tDATA VALOR\tDESCRIÇÃO\tVALOR\tSALDO\n01-03-2026\t01-03-2026\tA\t-10,50\t89,50\n02-03-2026\t02-03-2026\tB\t1.200,00\t1.289,50\n",
    'Date,Description,Amount,Balance\n2026-03-01,A,-10.50,89.50\n2026-03-02,B,"1,200.00","1,289.50"\n',
    "Data mov.;Descritivo;Débito;Crédito;Saldo\n01.03.2026;A;10,50;;89,50\n02.03.2026;B;;1.200,00;1.289,50\nSaldo final;;;;1.289,50\n",
    'Date,Description,Debit,Credit,Balance\n2026-03-01,A,"10,50",0,89.50\n2026-03-02,B,0.00,1200,1289.50\n',
    "\ufeffData mov.;Descritivo;Débito;Crédito;Saldo\n01.03.2026;A;10,50;-;89,50\n02.03.2026;B;—;1.200,00;1.289,50\n",
    "Date,Description,Amount,Balance\n2026-03-01,A,(10.50),89.50\n2026-03-02,B,1200.00,1289.50\n",
])
def test_statements_of_several_banks_are_read(reader, text):
    assert reader(text) == [("2026-03-01", -1050, 8950), ("2026-03-02", 120000, 128950)]


@pytest.mark.parametrize("text,message", [
    ("Nome;Valor\nA;1\n", "Não foram encontradas as colunas"), ("Data;Descrição;Valor\n01-03-2026;A;dez\n", "nas linhas"),
    ("Data;Descrição;Valor\n01-03-2026;A;(-10,50)\n", "nas linhas"), ("Data;Descrição;Valor\n01-03-2026;A;()\n", "nas linhas"),
    ("Data;Descrição;Valor\nTotal;;5\n", "O ficheiro não tem movimentos."), ("\x00\x01", "Não foram encontradas as colunas"),
])
def test_unreadable_statements_are_explained(reader, text, message):
    with pytest.raises(bank.StatementError, match=message):
        reader(text)


def import_text(client, text):
    preview = client.post("/financas/banco/importar", data={"file": (io.BytesIO(text.encode("cp1252")), "extrato.csv")})
    assert preview.status_code == 200 and "Movimentos novos" in preview.text, preview.text
    return client.post("/financas/banco/importar", data={"confirmed": "1", "text": text})


def lines(app, *names):
    with app.app_context():
        return [tuple(getattr(line, name) for name in names) for line in BankLine.query.order_by(BankLine.id)]


def test_statement_cannot_silently_drop_or_truncate_invalid_movement_dates(money):  # noqa: F811
    app, _ids = money
    client = login(app, "finance")
    text = ("Data;Descrição;Montante\n"
            "2026-03-01;Compra;-12,00\n"
            "31/02/2026;Transferência;50,00\n"
            "2026-03-105;Comissão;-1,00\n"
            ";Seguro;-3,00\n"
            "Total;;34,00\n")
    path = "/financas/banco/importar"
    preview = client.post(path, data={"file": (io.BytesIO(text.encode()), "extrato.csv")})
    client.set_cookie("bs_language", "en")
    confirmed = client.post(path, data={"confirmed": "1", "text": text})
    assert lines(app, "id") == []
    assert preview.status_code == confirmed.status_code == 400
    assert "Verifique as datas nas linhas 3, 4, 5." in preview.text
    assert "Check the dates on lines 3, 4, 5." in confirmed.text


@pytest.mark.parametrize("text, message", [
    ("Date,Description,Amount,Balance\n2026-03-01,OK,20,20\n2026-03-02,Fee,-10,50,9,50\n", "Check the columns on lines 3."),
    ('Date,Description,Amount,Balance\n2026-03-01,"OK,\nMarch",20,20\n2026-03-02,Fee,-10,50,\n', "Check the columns on lines 4."),
    ("Date,Description,Debit,Credit,Balance\n2026-03-02,Fee,10,50,,\n", "Check the columns on lines 2."),
    ("Date,Description,Amount,Balance,\n2026-03-02,Fee,-10,50,950\n", "Check the columns on lines 2."),
    ("Date,Description,Amount,Balance\n2026-03-02,Fee,10\n", "Check the columns on lines 2."),
    ('Date,Description,Amount\n2026-03-02,"Fee"other,10\n', "The file could not be read."),
    ('Data;Descrição;Montante\n2026-03-01;OK;20,00\n2026-03-02;"Despesa;20\n2026-03-03;Casa;9\n', "The file could not be read."),
])
def test_bad_csv_cannot_shift_amounts_or_swallow_movements(money, text, message):  # noqa: F811
    app, _ids = money
    client = login(app, "finance")
    client.set_cookie("bs_language", "en")
    path = "/financas/banco/importar"
    preview = client.post(path, data={"file": (io.BytesIO(text.encode()), "statement.csv")})
    confirmed = client.post(path, data={"confirmed": "1", "text": text})
    assert lines(app, "id") == []
    for response in (preview, confirmed):
        assert response.status_code == 400
        assert message in response.text


def test_split_amounts_cannot_reverse_or_hide_a_movement(money):  # noqa: F811
    app, _ids = money
    client = login(app, "finance")
    text = ("Date,Description,Debit,Credit\n"
            "2026-03-01,OK,0,20\n"
            "2026-03-02,Fee,10,50\n"
            "2026-03-03,Transfer,5,5\n")
    path = "/financas/banco/importar"
    preview = client.post(path, data={"file": (io.BytesIO(text.encode()), "statement.csv")})
    client.set_cookie("bs_language", "en")
    confirmed = client.post(path, data={"confirmed": "1", "text": text})
    assert lines(app, "id") == []
    assert preview.status_code == confirmed.status_code == 400
    assert "Indique apenas um débito ou um crédito nas linhas 3, 4." in preview.text
    assert "Enter either a debit or a credit on lines 3, 4." in confirmed.text


def test_invalid_signs_and_currency_cannot_change_statement_totals(money):  # noqa: F811
    app, _ids = money
    client = login(app, "finance")
    text = ("Data;Descrição;Montante;Saldo\n"
            "2026-03-01;OK;20,00;20,00\n"
            "2026-03-02;A;+-10,50;9,50\n"
            "2026-03-03;B;10,50-;--1,00\n"
            "2026-03-04;C;1EUR2,30;11,30\n"
            "2026-03-05;D;10,00;21,€30\n"
            "2026-03-06;E;-10,00+;11,30\n")
    path = "/financas/banco/importar"
    preview = client.post(path, data={"file": (io.BytesIO(text.encode()), "extrato.csv")})
    client.set_cookie("bs_language", "en")
    confirmed = client.post(path, data={"confirmed": "1", "text": text})
    assert lines(app, "id") == []
    assert preview.status_code == confirmed.status_code == 400
    assert "Há valores que não se conseguem ler nas linhas 3, 4, 5, 6, 7." in preview.text
    assert "There are amounts that cannot be read on lines 3, 4, 5, 6, 7." in confirmed.text


def test_currency_outside_signed_bank_amounts_is_preserved(reader):
    text = ("Data;Descrição;Montante;Saldo\n"
            "2026-03-01;A;−€10,50;EUR 89,50\n"
            "2026-03-02;B;1 200,00 EUR+;€1.289,50\n"
            "2026-03-03;C;(€10,50);1 279,00 €\n")
    assert reader(text) == [("2026-03-01", -1050, 8950), ("2026-03-02", 120000, 128950), ("2026-03-03", -1050, 127900)]


def test_quoted_amounts_and_multiline_descriptions_stay_together(money):  # noqa: F811
    app, _ids = money
    client = login(app, "finance")
    text = '"Date","Description","Amount","Balance",\n2026-03-01,OK,20,20,\n2026-03-02,"Fee,\nMarch","-10,50","9,50",\n'
    assert import_text(client, text).status_code == 302
    assert lines(app, "description", "amount_cents", "balance_cents") == [("OK", 2000, 2000), ("Fee, March", -1050, 950)]


def test_statement_keeps_timestamps_and_skips_footer_rows(reader):
    text = ("Date;Description;Amount\n"
            "Opening balance;;100\n"
            "2026-03-01T10:22:30;A;10\n"
            "2/3/2026 10:23;B;11\n"
            "Total;;21\n"
            ";Total;21\n"
            ";Saldo final;121\n"
            "End of statement;;\n")
    assert reader(text) == [("2026-03-01", 1000, None), ("2026-03-02", 1100, None)]


def test_import_shows_first_and_never_repeats_a_movement(money):  # noqa: F811
    app, _ids = money
    client = login(app, "finance")
    preview = client.post("/financas/banco/importar", data={"file": (io.BytesIO(STATEMENT.encode("cp1252")), "extrato.csv")})
    assert "COMISSÃO" in preview.text and lines(app, "id") == []
    assert import_text(client, STATEMENT).status_code == 302
    # Two equal commissions on the same day are two movements.
    assert lines(app, "amount_cents", "balance_cents") == [(-100, 100100), (-100, 100000), (-1230, 98770), (12300, 111070)]
    assert "1\N{NO-BREAK SPACE}110,70\N{NO-BREAK SPACE}€" in client.get("/financas/banco").text
    later = STATEMENT.replace("09-03-2026;09-03-2026;TRF", "10-03-2026;10-03-2026;MB WAY;5,00;;1.105,70\n09-03-2026;09-03-2026;TRF", 1)
    assert import_text(client, later).status_code == 302 and len(lines(app, "id")) == 5
    assert "Não há nada de novo neste ficheiro." in client.post("/financas/banco/importar", data={"file": (io.BytesIO(later.encode()), "x.csv")}).text
    for data in ({"file": (io.BytesIO(b""), "x.csv")}, {}, {"file": (io.BytesIO(b"Data;Valor\n" + b"x" * 1100000), "x.csv")}, {"file": (io.BytesIO(b"nada"), "x.csv")}):
        assert client.post("/financas/banco/importar", data=data).status_code == 400
    assert len(lines(app, "id")) == 5


def test_a_statement_of_a_whole_year_is_imported(money):  # noqa: F811
    app, _ids = money
    text = "Data;Descrição;Montante;Saldo\n" + "".join(f"{1 + number % 28:02d}-{1 + number % 12:02d}-2025;Movimento número {number} {'x' * 120};-1,{number % 100:02d};\n" for number in range(5000))
    assert len(text) > 700_000
    assert import_text(login(app, "finance"), text).status_code == 302
    with app.app_context():
        assert BankLine.query.count() == 5000
    assert login(app, "finance").post("/financas/banco/importar", data={"confirmed": "1", "text": text + "01-01-2025;Mais um;1,00;\n"}).status_code == 400


def test_simultaneous_imports_add_each_movement_once(money):  # noqa: F811
    app, _ids = money
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    clients, barrier, statuses = [login(app, "finance"), login(app, "admin")], threading.Barrier(2), []

    def send(client):
        barrier.wait()
        statuses.append(client.post("/financas/banco/importar", data={"confirmed": "1", "text": STATEMENT}).status_code)

    threads = [threading.Thread(target=send, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert statuses == [302, 302] and len(lines(app, "id")) == 4


# ── What each movement was ──

def match(app, client, line_id, record):
    return client.post(f"/financas/banco/{line_id}/conferir", data={"version": version(app, BankLine, line_id), "record": record}, follow_redirects=True)


def test_movements_are_matched_with_invoices_and_expenses(books):
    app, _ids, first, second = books
    client = login(app, "finance")
    invoice_id, other = register(client, first), register(client, second, number="FT 2026/2", vat_rate="0", net="123")
    expense_id = cost(client, due_on="2026-03-08")
    import_text(client, STATEMENT)
    commission, _again, purchase, transfer = [item for item, in lines(app, "id")]
    page = client.get("/financas/banco").text
    # Both invoices have this amount, and the one named in the movement comes first.
    assert page.index(f"invoice:{invoice_id}") < page.index(f"invoice:{other}") and f"expense:{expense_id}" in page
    assert "O valor deste registo não corresponde ao movimento." in match(app, client, commission, f"expense:{expense_id}").text
    assert "O valor deste registo não corresponde ao movimento." in match(app, client, purchase, f"invoice:{invoice_id}").text
    for wrong in ("", "expense:", "expense:x", "user:1", "invoice:99999"):
        assert match(app, client, transfer, wrong).status_code in (400, 404), wrong
    assert "Movimento conferido." in match(app, client, transfer, f"invoice:{invoice_id}").text
    assert state(app, invoice_id) == ("paga", 12300, 0)
    assert "Movimento conferido." in match(app, client, purchase, f"expense:{expense_id}").text
    with app.app_context():
        assert db.session.get(Expense, expense_id).paid_on == date(2026, 3, 6) and Payment.query.one().paid_on == date(2026, 3, 9)
        payment_id = Payment.query.one().id
    assert client.post(f"/financas/banco/{transfer}/conferir", data={"version": version(app, BankLine, transfer), "record": f"invoice:{other}"}, follow_redirects=True).text.count("já está tratado") == 1
    # Neither side can be undone while they are linked.
    client.post(f"/faturas/pagamentos/{payment_id}/apagar")
    client.post(f"/despesas/{expense_id}/pagamento", data={"version": version(app, Expense, expense_id)})
    assert client.post(f"/despesas/empresa/{expense_id}/editar", data=cost_form(total="13", paid_on="2026-03-06", version=version(app, Expense, expense_id))).status_code == 400
    assert state(app, invoice_id)[0] == "paga"
    for line_id in (transfer, purchase):
        assert client.post(f"/financas/banco/{line_id}/desligar", data={"version": version(app, BankLine, line_id)}).status_code == 302
    # The payment stays, and is now suggested as it is, so it is not recorded twice.
    assert f"payment:{payment_id}" in client.get("/financas/banco").text
    match(app, client, transfer, f"payment:{payment_id}")
    with app.app_context():
        assert Payment.query.count() == 1


def test_movement_becomes_a_new_expense_or_needs_no_record(money):  # noqa: F811
    app, _ids = money
    client = login(app, "finance")
    import_text(client, STATEMENT)
    commission, again, _purchase, transfer = [item for item, in lines(app, "id")]
    page = client.get(f"/despesas/empresa/nova?linha={commission}").text
    assert 'value="1,00"' in page and 'value="COMISSÃO"' in page
    form = cost_form(linha=commission, total="1", spent_on="2026-03-02", paid_on="2026-03-02", category="servicos", vat_rate="0")
    assert client.post("/despesas/empresa/nova", data=form | {"total": "2"}).status_code == 400
    assert client.post("/despesas/empresa/nova", data=form).status_code == 302
    assert client.post(f"/financas/banco/{again}/ignorar", data={"version": "1", "reason": ""}, follow_redirects=True).text.count("Escreva porque") == 1
    assert client.post(f"/financas/banco/{again}/ignorar", data={"version": "1", "reason": "Já registada"}).status_code == 302
    assert client.post(f"/financas/banco/{again}/ignorar", data={"version": "2", "reason": "Outra vez"}).status_code == 409
    assert [item for item, in lines(app, "state")] == ["conferido", "ignorado", "porconferir", "porconferir"]
    assert client.post(f"/financas/banco/{transfer}/desligar", data={"version": "1"}).status_code == 409
    assert "Já registada" in client.get("/financas/banco?estado=ignorado").text
    refused = login(app, "viewer")
    assert {refused.post(f"/financas/banco/{again}/{name}", data={"version": "2"}).status_code for name in ("conferir", "ignorar", "desligar")} == {403}
    assert "Sem registo</summary>" not in refused.get("/financas/banco").text


def test_old_months_do_not_depend_on_today(books, monkeypatch):
    app, _ids, first, _second = books
    client = login(app, "finance")
    receive(app, client, register(client, first), "123")
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 8, 1, 12))
    assert "123,00\N{NO-BREAK SPACE}€" in client.get("/financas/?mes=2026-03").text
    with app.app_context():
        assert Invoice.query.one().state(date(2026, 8, 1)) == "paga"


def test_grants_list_runs_in_constant_queries_and_sums_eligible_spend(money):  # noqa: F811
    from sqlalchemy import event
    from app.models import Grant, GrantDeadline, GrantLine
    app, ids = money
    client = login(app, "finance")
    client.get("/financas/financiamentos")  # Warm up daily notices once.

    def add_grants(count):
        with app.app_context():
            for index in range(count):
                grant = Grant(name=f"Apoio {count}-{index}", funder="ANI", starts_on=date(2026, 1, 1), ends_on=date(2027, 12, 31))
                db.session.add(grant)
                db.session.flush()
                line = GrantLine(grant_id=grant.id, name="Equipamento", amount_cents=50000)
                db.session.add_all([line, GrantDeadline(grant_id=grant.id, title="Relatório", due_on=date(2026, 6, 1))])
                db.session.flush()
                db.session.add(Expense(kind="empresa", description="Compra", category="equipamento", spent_on=date(2026, 3, 5),
                                       total_cents=12300, vat_rate="23", vat_cents=2300, eligible_cents=7500, status="aprovada",
                                       person_id=ids["finance"], grant_line_id=line.id))
            db.session.commit()

    def count_queries():
        seen = []
        listener = lambda *args: seen.append(args[2])  # noqa: E731
        with app.app_context():
            engine = db.engine
        event.listen(engine, "before_cursor_execute", listener)
        response = client.get("/financas/financiamentos")
        event.remove(engine, "before_cursor_execute", listener)
        assert response.status_code == 200 and "75,00\N{NO-BREAK SPACE}€" in response.text
        return len(seen)

    add_grants(2)
    few = count_queries()
    add_grants(12)
    many = count_queries()
    assert many == few


def test_accountant_pack_handles_pre_1980_document_months(money):  # noqa: F811
    from app.models import StoredFile
    app, ids = money
    with app.app_context():
        stored = StoredFile(name="recibo.pdf", content_type="application/pdf", size=10, data=b"%PDF-1.4\n%", uploaded_by_id=ids["finance"])
        db.session.add(stored)
        db.session.flush()
        db.session.add(Expense(kind="empresa", description="Arquivo antigo", category="outros", spent_on=date(1975, 5, 10),
                               total_cents=1000, vat_rate="0", vat_cents=0, status="aprovada", person_id=ids["finance"], file_id=stored.id))
        db.session.commit()
    response = login(app, "finance").get("/financas/contabilista?mes=1975-05")
    assert response.status_code == 200
    pack = zipfile.ZipFile(io.BytesIO(response.data))
    assert any(name.startswith("despesas/") for name in pack.namelist())


def test_bank_statement_rejects_out_of_range_dates(money):  # noqa: F811
    from app.services import bank as bank_service
    app, _ids = money
    with app.app_context():
        for raw in ("9999-12-31", "0001-01-01"):
            with pytest.raises(bank_service.StatementError):
                bank_service.read_statement(f"Data;Descrição;Montante\n{raw};Transferência;100,00\n")


def test_edit_money_formats_negative_amounts_accurately(money):  # noqa: F811
    from app.money import edit_money
    app, _ids = money
    with app.test_request_context("/"):
        assert (edit_money(-50), edit_money(-1250), edit_money(0)) == ("-0,50", "-12,50", "0,00")
    with app.test_request_context("/", headers={"Cookie": "bs_language=en"}):
        assert (edit_money(-50), edit_money(-1250), edit_money(0)) == ("-0.50", "-12.50", "0.00")


def test_finance_queries_do_not_grow_per_agreement_or_budget(books):
    from sqlalchemy import event

    app, _, first, second = books
    admin, client = login(app, "admin"), login(app, "finance")
    plan_id, = add(app, Plan(name="Base", monthly_cents=10000))
    form = {"scope": "categoria", "category": "software", "first_on": "2026-01-01", "last_on": "2026-12-31", "amount": "100"}
    cost(client, total="82")
    claim(login(app), category="software", total="7")
    with app.app_context():
        engine = db.engine

    def queries(path):
        seen = []

        def listen(*args):
            seen.append(args[2])

        event.listen(engine, "before_cursor_execute", listen)
        try:
            page = client.get(path)
        finally:
            event.remove(engine, "before_cursor_execute", listen)
        assert page.status_code == 200 and "Software e serviços online" in page.text
        if path.endswith("orcamentos"):
            assert "7,00\N{NO-BREAK SPACE}€ por aprovar" in page.text
        return len(seen)

    subscribe(admin, plan_id, first, payment_days="0")
    assert client.post("/financas/orcamentos/novo", data=form).status_code == 302
    assert client.get("/financas/").status_code == 200
    before = {path: queries(path) for path in ("/financas/", "/financas/orcamentos")}
    for index in range(4):
        subscribe(admin, plan_id, second, payment_days="0")
        assert client.post("/financas/orcamentos/novo", data=form | {"amount": str(101 + index)}).status_code == 302
    with app.app_context():
        assert [row.received for row in finance.expected(date(2026, 3, 10))] == [52300] * 3
    assert {path: queries(path) for path in before} == before


def test_bank_reconciliation_queries_stay_constant_as_movements_grow(books):
    from sqlalchemy import event

    app, ids, first, _second = books
    client = login(app, "finance")
    with app.app_context():
        engine = db.engine
        for index in range(1, 3):
            db.session.add(Invoice(number=f"FT 2026/{index}", organisation_id=first, issued_on=date(2026, 3, index), due_on=date(2026, 3, 20),
                                   net_cents=10000, vat_rate="23", vat_cents=2300, total_cents=12300))
            db.session.add(Expense(kind=Expense.COMPANY, person_id=ids["finance"], description=f"Servidor {index}", category="software",
                                   spent_on=date(2026, 3, index), total_cents=5000 + index * 100, vat_rate="23", vat_cents=935, status=Expense.APPROVED))
            db.session.add(BankLine(booked_on=date(2026, 3, index), description=f"TRF FT 2026/{index}", amount_cents=12300,
                                    fingerprint=f"pos-{index}", imported_by_id=ids["finance"]))
            db.session.add(BankLine(booked_on=date(2026, 3, index), description=f"COMPRA {index}", amount_cents=-(5000 + index * 100),
                                    fingerprint=f"neg-{index}", imported_by_id=ids["finance"]))
        db.session.commit()

    def measure(path):
        seen = []
        listener = lambda *args: seen.append(args[2])  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        try:
            res = client.get(path)
            assert res.status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return len(seen)

    assert client.get("/financas/banco").status_code == 200
    before = measure("/financas/banco")
    with app.app_context():
        for index in range(3, 11):
            db.session.add(BankLine(booked_on=date(2026, 3, min(index, 10)), description=f"TRF FT 2026/1 #{index}", amount_cents=12300,
                                    fingerprint=f"pos-{index}", imported_by_id=ids["finance"]))
            db.session.add(BankLine(booked_on=date(2026, 3, min(index, 10)), description=f"COMPRA #{index}", amount_cents=-5100,
                                    fingerprint=f"neg-{index}", imported_by_id=ids["finance"]))
        db.session.commit()
        all_lines = BankLine.query.order_by(BankLine.id).all()
        batched = bank.suggestions_for(all_lines)
        for line in all_lines:
            assert [(k, r.id) for k, r in batched[line.id]] == [(k, r.id) for k, r in bank.suggestions(line)]
    assert measure("/financas/banco") == before


def test_bank_line_expense_rejects_already_handled_line_and_edit_settles_bill_notice(money):  # noqa: F811
    from app.models import Notification, RecurringCost, StoredFile, User
    import zipfile

    app, ids = money
    client = login(app, "finance")
    import_text(client, STATEMENT)
    commission, _again, _purchase, transfer = [item for item, in lines(app, "id")]
    # Ignore commission concurrently, then try to create an expense from it: must 409 without duplicating an expense.
    assert client.post(f"/financas/banco/{commission}/ignorar", data={"version": "1", "reason": "Duplicado"}).status_code == 302
    form = cost_form(linha=commission, total="1", spent_on="2026-03-02", paid_on="2026-03-02", category="servicos", vat_rate="0")
    assert client.get(f"/despesas/empresa/nova?linha={commission}").status_code == 409
    assert client.post("/despesas/empresa/nova", data=form).status_code == 409
    assert client.get(f"/despesas/empresa/nova?linha={transfer}").status_code == 409
    assert client.get("/despesas/empresa/nova?linha=999999").status_code == 409
    with app.app_context():
        assert Expense.query.count() == 0

    # Marking a company bill as paid via edit_company settles its bill reminder; refilling a recurring cost forgets deleted bills' notices.
    with app.app_context():
        bill = Expense(kind=Expense.COMPANY, person_id=ids["finance"], description="Licença anual", category="software",
                       spent_on=date(2026, 3, 1), due_on=date(2026, 3, 12), total_cents=5000, vat_rate="23", vat_cents=935, status=Expense.APPROVED)
        cost = RecurringCost(description="Servidor mensal", supplier="Cloud", category="software", interval="mensal",
                             starts_on=date(2026, 3, 12), payment_days=0, total_cents=2000, vat_rate="23", vat_cents=374, created_by_id=ids["finance"])
        db.session.add_all([bill, cost])
        db.session.commit()
        bill_id, cost_id = bill.id, cost.id
    assert client.get("/despesas/empresa").status_code == 200  # Fills recurring cost for 2026-03-12.
    with app.app_context():
        db.session.get(User, ids["finance"]).notified_on = None
        db.session.commit()
    assert client.get("/").status_code == 200
    with app.app_context():
        rec_expense = Expense.query.filter_by(recurring_id=cost_id).one()
        assert Notification.query.filter(Notification.user_id == ids["finance"], Notification.key.startswith(f"bill:{bill_id}:"), Notification.read_at.is_(None)).count() == 1
        assert Notification.query.filter(Notification.user_id == ids["finance"], Notification.key.startswith(f"bill:{rec_expense.id}:"), Notification.read_at.is_(None)).count() == 1
        rec_id = rec_expense.id
    # Edit bill to set paid_on -> bill reminder settled.
    assert client.post(f"/despesas/empresa/{bill_id}/editar", data=cost_form(
        description="Licença anual", category="software", total="50", vat_rate="23", spent_on="2026-03-01", due_on="2026-03-12", paid_on="2026-03-10", version="1"
    )).status_code == 302
    # Edit recurring cost to trigger refill -> deleted future expense's bill notice forgotten.
    assert client.post(f"/financas/recorrentes/{cost_id}/editar", data={
        "description": "Servidor mensal", "supplier": "Cloud", "category": "software", "interval": "mensal",
        "starts_on": "2026-03-15", "payment_days": "0", "total": "25", "vat_rate": "23", "version": "1",
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter(Notification.user_id == ids["finance"], Notification.key.startswith(f"bill:{bill_id}:"), Notification.read_at.is_(None)).count() == 0
        assert Notification.query.filter(Notification.key.startswith(f"bill:{rec_id}:")).count() == 0

    # Accountant pack tolerates a document removed mid-stream without crashing.
    with app.app_context():
        stored = StoredFile(name="recibo.pdf", content_type="application/pdf", data=b"%PDF-1.4\n", size=9, uploaded_by_id=ids["finance"])
        db.session.add(stored)
        db.session.flush()
        db.session.get(Expense, bill_id).file_id = stored.id
        db.session.commit()
        stream = finance.accountant_pack(date(2026, 3, 1), date(2026, 3, 31), date(2026, 3, 10))
        # Simulate file removal before the ZIP stream reads document bytes.
        db.session.get(Expense, bill_id).file_id = None
        db.session.delete(db.session.get(StoredFile, stored.id))
        db.session.commit()
        archive = zipfile.ZipFile(io.BytesIO(b"".join(stream)))
        assert "despesas.csv" in archive.namelist()


def test_invoiced_late_charge_is_not_double_counted_in_finance_attention_or_notices(books):
    from app.models import Charge, Notification, Plan, Subscription, SubscriptionChange, User

    app, ids, first, _second = books
    client = login(app, "finance")
    with app.app_context():
        plan = Plan(name="Plano Pro", monthly_cents=10000)
        sub = Subscription(organisation_id=first, term_months=12, notice_days=30, payment_days=15, charged_until=date(2026, 4, 15))
        db.session.add_all([plan, sub])
        db.session.flush()
        db.session.add(SubscriptionChange(subscription_id=sub.id, action=SubscriptionChange.START, effective_on=date(2026, 1, 1),
                                          plan_id=plan.id, quantity=1, unit_cents=10000, discount_points=0, interval="mensal",
                                          amount_cents=10000, actor_id=ids["finance"]))
        inv = Invoice(number="FT 2026/99", organisation_id=first, issued_on=date(2026, 2, 1), due_on=date(2026, 2, 20),
                      net_cents=10000, vat_rate="23", vat_cents=2300, total_cents=12300)
        db.session.add(inv)
        db.session.flush()
        charge = Charge(subscription_id=sub.id, period_start=date(2026, 2, 1), period_end=date(2026, 2, 28),
                        due_on=date(2026, 2, 16), amount_cents=10000, invoice_id=inv.id)
        db.session.add(charge)
        db.session.get(User, ids["finance"]).notified_on = None
        db.session.commit()
        charge_id, inv_id = charge.id, inv.id
    home = client.get("/").text
    assert "Faturas em atraso" in home and "Subscrições em atraso" not in home
    with app.app_context():
        assert Notification.query.filter(Notification.user_id == ids["finance"], Notification.key.startswith(f"invoice-late:{inv_id}:")).count() == 1
        assert Notification.query.filter(Notification.user_id == ids["finance"], Notification.key.startswith(f"charge-late:{charge_id}:")).count() == 0


def test_csv_formula_neutralization_covers_tabs_newlines_and_roundtrips():
    from app.csv_files import csv_text, plain_text

    for raw in ("=SUM(A1)", "+351 912345678", "-10", "@handle", "\tindented", "\rline", "\nline", " =cmd"):
        quoted = csv_text(raw)
        assert quoted.startswith("'"), (raw, quoted)
    assert plain_text(csv_text(" =cmd")) == "=cmd"
    assert plain_text(csv_text("=SUM(A1)")) == "=SUM(A1)"
    assert plain_text(csv_text("\tindented")) == "indented"
    assert plain_text(csv_text("\rline")) == "line"
    assert plain_text(csv_text("\nline")) == "line"
    assert plain_text(csv_text("'normal")) == "'normal"
    assert plain_text(csv_text("normal")) == "normal"


def test_accountant_pack_clamps_post_2107_zip_timestamps(books):
    import zipfile
    from app.models import StoredFile
    from app.services import finance as finance_service

    app, ids, _first, _second = books
    with app.app_context():
        sf = StoredFile(name="future.pdf", content_type="application/pdf", size=5, data=b"%PDF-", uploaded_by_id=ids["finance"])
        db.session.add(sf)
        db.session.flush()
        db.session.add(Expense(kind=Expense.COMPANY, status=Expense.APPROVED, person_id=ids["finance"], description="Futuro",
                               category="software", spent_on=date(2200, 1, 15), total_cents=1000, vat_rate="0", vat_cents=0, file_id=sf.id))
        db.session.commit()
        raw = b"".join(finance_service.accountant_pack(date(2200, 1, 1), date(2200, 1, 31), date(2200, 2, 1)))
        archive = zipfile.ZipFile(io.BytesIO(raw))
        pdf = [info for info in archive.infolist() if info.filename.endswith(".pdf")]
        assert len(pdf) == 1 and pdf[0].date_time[0] == 2107


def test_rescheduling_in_window_bill_deadline_and_late_invoice_settles_old_notices(books):
    from datetime import timedelta
    from app.models import Grant, GrantDeadline, Notification
    from app.utils import today

    app, ids, first, _second = books
    fin = login(app, "finance")
    day = today()
    bill_due, dl_due, inv_due = day + timedelta(days=2), day + timedelta(days=5), day - timedelta(days=5)
    with app.app_context():
        bill = Expense(kind=Expense.COMPANY, status=Expense.APPROVED, person_id=ids["finance"], description="Conta Adiar",
                       category="software", spent_on=day - timedelta(days=1), due_on=bill_due, total_cents=1000, vat_rate="0", vat_cents=0)
        grant = Grant(name="Bolsa Adiar", funder="FCT", starts_on=day - timedelta(days=30), ends_on=day + timedelta(days=180))
        inv = Invoice(number="FT 2026/990", organisation_id=first, issued_on=day - timedelta(days=20), due_on=inv_due,
                      net_cents=1000, vat_rate="0", vat_cents=0, total_cents=1000, paid_cents=0)
        db.session.add_all([bill, grant, inv])
        db.session.flush()
        dl = GrantDeadline(grant_id=grant.id, title="Relatório Adiar", due_on=dl_due)
        db.session.add(dl)
        db.session.commit()
        bill_id, dl_id, inv_id = bill.id, dl.id, inv.id
    assert fin.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["finance"], key=f"bill:{bill_id}:{bill_due}", read_at=None).count() == 1
        assert Notification.query.filter_by(user_id=ids["finance"], key=f"deadline:{dl_id}:{dl_due}", read_at=None).count() == 1
        assert Notification.query.filter_by(user_id=ids["finance"], key=f"invoice-late:{inv_id}:{inv_due}", read_at=None).count() == 1
    assert fin.post(f"/despesas/empresa/{bill_id}/editar", data={
        "description": "Conta Adiar", "category": "software", "total": "10", "vat_rate": "0",
        "spent_on": (day - timedelta(days=1)).isoformat(), "due_on": (day + timedelta(days=4)).isoformat(), "version": "1",
    }).status_code == 302
    assert fin.post(f"/financas/prazos/{dl_id}/editar", data={
        "title": "Relatório Adiar", "due_on": (day + timedelta(days=10)).isoformat(), "version": "1",
    }).status_code == 302
    assert fin.post(f"/faturas/{inv_id}/editar", data={
        "number": "FT 2026/990", "organisation_id": str(first), "issued_on": (day - timedelta(days=20)).isoformat(),
        "due_on": (day - timedelta(days=2)).isoformat(), "vat_rate": "0", "net": "10", "version": "1",
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["finance"], key=f"bill:{bill_id}:{bill_due}", read_at=None).count() == 0
        assert Notification.query.filter_by(user_id=ids["finance"], key=f"deadline:{dl_id}:{dl_due}", read_at=None).count() == 0
        assert Notification.query.filter_by(user_id=ids["finance"], key=f"invoice-late:{inv_id}:{inv_due}", read_at=None).count() == 0


def test_expense_pay_rejects_invalid_paid_on_date_instead_of_paying_today(books):
    from app.utils import today

    app, ids, _first, _second = books
    fin = login(app, "finance")
    day = today()
    with app.app_context():
        exp = Expense(kind=Expense.COMPANY, status=Expense.APPROVED, person_id=ids["finance"], description="Conta Data Inválida",
                      category="software", spent_on=day, due_on=day, total_cents=1000, vat_rate="0", vat_cents=0)
        db.session.add(exp)
        db.session.commit()
        exp_id = exp.id
    res = fin.post(f"/despesas/{exp_id}/pagamento", data={"paid_on": "2026-02-30", "version": "1"}, follow_redirects=True)
    assert res.status_code == 200 and "Indique uma data válida." in res.get_data(as_text=True)
    with app.app_context():
        assert db.session.get(Expense, exp_id).paid_on is None
