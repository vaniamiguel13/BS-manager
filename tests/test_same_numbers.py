"""A number that several pages, reports and exports show must be the same in all of them."""
import csv
import html
import io
import re
from datetime import timedelta

import pytest

from app.models import User
from app.utils import today

from test_resilience import login
from test_sample_data import demo, run  # noqa: F401

MONTHS = "Janeiro Fevereiro Março Abril Maio Junho Julho Agosto Setembro Outubro Novembro Dezembro".split()


class Reader:
    """An administrator who reads pages as a list of texts, and exports as rows."""
    def __init__(self, app):
        self.client = login(app, "admin")
        with app.app_context():
            self.people = [(user.id, user.name) for user in User.query.filter_by(active=True)]

    def page(self, address):
        response = self.client.get(address)
        assert response.status_code == 200, address
        main = re.sub(r"(?s)<(script|style|select)\b.*?</\1>", " ", re.search(r"(?s)<main.*?</main>", response.text)[0])
        return [text for text in (re.sub(r"\s+", " ", html.unescape(part)).strip() for part in re.split(r"<[^>]+>", main)) if text]

    def rows(self, address):
        response = self.client.get(address)
        assert response.status_code == 200, address
        return list(csv.DictReader(io.StringIO(response.data.decode("utf-8-sig")), delimiter=";"))


@pytest.fixture
def reader(demo):  # noqa: F811
    app, _ids = demo
    assert run(app).exit_code == 0
    return Reader(app)


def after(texts, label, start=0):
    return texts[texts.index(label, start) + 1]


def minutes(text):
    """-1h40 as -100, and a dash as nothing."""
    found = re.fullmatch(r"([+-]?)(\d+)h(\d\d)", text)
    return (-1 if found[1] == "-" else 1) * (int(found[2]) * 60 + int(found[3])) if found else 0


def number(text):
    """1 250,50 € and 1250,50 in hundredths, and a dash as nothing."""
    text = re.sub(r"[^\d,-]", "", text)
    return round(float(text.replace(",", ".")) * 100) if re.search(r"\d", text) else 0


def as_minutes(hours):
    return round(number(hours) * 60 / 100)


def this_month_and_the_last():
    first = today().replace(day=1)
    return first - timedelta(days=1), today()


def test_hours_of_each_person(reader):
    for day in this_month_and_the_last():
        month, label = f"{day:%Y-%m}", f"{MONTHS[day.month - 1]} {day.year}"
        team, export = reader.page(f"/picagens/equipa?mes={month}"), {row["Colaborador"]: row for row in reader.rows(f"/picagens/equipa/exportar?mes={month}")}
        for user_id, name in reader.people:
            sheet, listed, year = (reader.page(f"/picagens/{page}user={user_id}") for page in (f"folha?mes={month}&", f"?mes={month}&", f"saldo?ano={day.year}&"))
            worked, expected, balance, extra, extra_rest = (minutes(text) for text in team[team.index(name) + 1:team.index(name) + 6])
            saved = sum(float(row["Horas"].replace(",", ".")) for row in reader.rows(f"/picagens/exportar?mes={month}&user={user_id}"))
            assert minutes(after(sheet, "Trabalhadas")) == minutes(after(listed, "Total do mês:")) == round(saved * 60) == worked, (month, name)
            assert minutes(after(sheet, "Previstas")) == expected and minutes(sheet[next(i for i, text in enumerate(sheet) if text.startswith("Saldo")) + 1]) == balance, (month, name)
            assert (minutes(after(sheet, "Horas extra")) if "Horas extra" in sheet else 0) == extra + extra_rest, (month, name)
            assert all(abs(as_minutes(export[name][column]) - value) <= 1 for column, value in (("Horas trabalhadas", worked), ("Horas previstas", expected), ("Saldo", balance))), (month, name)
            if label in year:
                assert [minutes(text) for text in year[year.index(label) + 1:] if re.fullmatch(r"[+-]?\d+h\d\d", text)][:3] == [worked, expected, balance], (month, name)


def test_work_log(reader):
    for day in this_month_and_the_last():
        page, rows = reader.page(f"/tarefas/?mes={day:%Y-%m}"), reader.rows(f"/tarefas/exportar?mes={day:%Y-%m}")
        if rows:
            assert int(after(page, "Registos")) == len(rows) and abs(minutes(after(page, "Total:")) - sum(as_minutes(row["Horas"]) for row in rows)) <= len(rows) / 2


def test_week(reader):
    monday = today() - timedelta(days=today().weekday() + 7)
    days, week = [str(monday + timedelta(days=n)) for n in range(7)], reader.page(f"/gestao/semana?semana={monday}")
    months = {day[:7] for day in days}
    total = 0
    for user_id, name in reader.people:
        worked = round(60 * sum(float(row["Horas"].replace(",", ".")) for month in months for row in reader.rows(f"/picagens/exportar?mes={month}&user={user_id}") if row["Data"] in days))
        assert minutes(after(week, name)) == worked, name
        total += worked
    assert minutes(after(week, "Horas trabalhadas")) == total > 0
    logged = sum(as_minutes(row["Horas"]) for month in months for row in reader.rows(f"/tarefas/exportar?mes={month}") if row["Data"] in days)
    assert minutes(after(week, "Horas no registo de trabalho")) == logged > 0
    paid = sum(number(row["Total"]) for row in reader.rows("/despesas/empresa/exportar") if row["Pago em"] in days)
    received, spent, difference = (number(after(week, label, week.index("Finanças"))) for label in ("Recebido", "Pago", "Diferença"))
    assert spent == paid and received - spent == difference


def test_money_of_the_month(reader):
    for day in this_month_and_the_last():
        page, label = reader.page(f"/financas/?mes={day:%Y-%m}"), f"{MONTHS[day.month - 1]} {day.year}"
        received, spent, result = (number(after(page, label)) for label in ("Recebido", "Pago", "Diferença"))
        assert spent == sum(number(row["Total"]) for row in reader.rows("/despesas/empresa/exportar") if row["Pago em"].startswith(f"{day:%Y-%m}"))
        start = page.index(label, page.index("Últimos 12 meses"))
        assert [number(text) for text in page[start + 1:start + 4]] == [received, spent, result] and received - spent == result
    # Every row adds up as it is written, and each month starts with what the one before left.
    page = reader.page("/financas/")
    outlook = page[page.index("Saldo no fim") + 1:]
    lines = [[number(text) for text in outlook[start + 1:start + 5]] for start in (0, 5, 10)]
    assert all(incoming - outgoing == difference for incoming, outgoing, difference, _balance in lines)
    assert [balance - difference for _incoming, _outgoing, difference, balance in lines][1:] == [line[3] for line in lines][:-1]


def test_sales_and_revenue(reader):
    week, subscriptions, revenue, report = (reader.page(address) for address in ("/gestao/semana", "/subscricoes/", "/subscricoes/receita", "/oportunidades/relatorio"))
    assert after(week, "Receita mensal") == after(subscriptions, "Receita mensal") == after(revenue, "Receita mensal")
    assert after(subscriptions, "Receita anual") == after(revenue, "Receita anual")
    assert after(week, "Oportunidades em aberto") == after(report, "Valor total")
    stages = report[report.index("Por fase"):report.index("Valor por mês previsto")]
    assert sum(number(text) for text in stages if "€" in text) == number(after(report, "Valor total")) > 0


def test_leave_left(reader):
    users = reader.page("/admin/utilizadores")
    for user_id, name in reader.people:
        page = reader.page(f"/ferias/?user={user_id}&ano={today().year}")
        left = page[next(i for i, text in enumerate(page) if text in ("dias disponíveis", "dia disponível")) - 1]
        assert left in users[users.index(name):users.index(name) + 8], name
