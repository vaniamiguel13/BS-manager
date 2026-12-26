"""Search: finds by any part of a name, and never shows what the person may not open."""
from datetime import date, datetime
from html import unescape

import pytest

from app import db
from app.models import Contact, Document, DocumentEdition, Equipment, Event, Expense, Grant, Invoice, Opportunity, Organisation, Project, StoredFile, Task, TaskEntry, User

from test_people import team  # noqa: F401
from test_resilience import login, staff  # noqa: F401


@pytest.fixture
def filled(team):  # noqa: F811
    """One record of every kind with the word Horizonte. The project has mate, the task and the claim are of worker."""
    app, ids = team
    with app.app_context():
        organisation = Organisation(name="Clínica Horizonte", kind="cliente", tax_number="509442013")
        archived = Organisation(name="Horizonte Antigo", kind="cliente", archived_at=datetime(2026, 1, 1).astimezone())
        project = Project(name="Portal Horizonte", members=[db.session.get(User, ids["mate"])])
        db.session.add_all([organisation, archived, project])
        db.session.flush()
        file = StoredFile(name="guia.pdf", content_type="application/pdf", size=3, data=b"PDF", uploaded_by_id=ids["admin"])
        db.session.add(file)
        db.session.flush()
        db.session.add_all([
            Contact(organisation_id=organisation.id, name="Horizonte Silva", email="silva@example.invalid"), Opportunity(organisation_id=organisation.id, title="Contrato Horizonte"),
            Task(title="Ligar ao Horizonte", created_by_id=ids["worker"], assignee_id=ids["worker"]), Event(title="Visita Horizonte", start=datetime(2026, 3, 12, 10), created_by_id=ids["worker"]),
            Document(title="Contrato de Mate Horizonte", user_id=ids["mate"], editions=[DocumentEdition(number=1, file_id=file.id, published_by_id=ids["hr"])]),
            Equipment(kind="portatil", name="Portátil Horizonte", serial="SN-77"), Grant(name="Fundo Horizonte", starts_on=date(2026, 1, 1), ends_on=date(2026, 12, 31)),
            Invoice(number="HORIZONTE/1", organisation_id=organisation.id, issued_on=date(2026, 3, 1), due_on=date(2026, 3, 31), net_cents=100, vat_rate="0", vat_cents=0, total_cents=100),
            Expense(kind="reembolso", description="Táxi Horizonte", category="deslocacoes", spent_on=date(2026, 3, 2), total_cents=900, vat_rate="0", vat_cents=0, status="pendente", person_id=ids["worker"]),
            TaskEntry(title="Registo Horizonte", user_id=ids["worker"], date=date(2026, 3, 3), hours=1)])
        db.session.commit()
    return app, ids


def results(client, text):
    page = client.get("/pesquisar/", query_string={"q": text})
    assert page.status_code == 200
    main = unescape(page.text.split('<div class="search-results">')[-1].split("</main>")[0]) if "search-results" in page.text else ""
    return main


SALES = {"Clínica Horizonte", "Horizonte Silva", "Contrato Horizonte"}
MONEY = {"HORIZONTE/1", "Fundo Horizonte", "Táxi Horizonte"}
EVERYTHING = SALES | MONEY | {"Portal Horizonte", "Ligar ao Horizonte", "Visita Horizonte", "Contrato de Mate Horizonte", "Portátil Horizonte", "Registo Horizonte", "Horizonte Antigo"}


@pytest.mark.parametrize("name, expected", [
    ("other", {"Visita Horizonte"}),
    ("mate", {"Visita Horizonte", "Portal Horizonte", "Contrato de Mate Horizonte"}),
    ("worker", {"Visita Horizonte", "Ligar ao Horizonte", "Táxi Horizonte", "Registo Horizonte"}),
    ("reader", {"Visita Horizonte", "Contrato de Mate Horizonte", "Portátil Horizonte"}),
    ("finance", {"Visita Horizonte"} | SALES | MONEY),
    ("admin", EVERYTHING - {"Registo Horizonte", "Horizonte Antigo"}),
])
def test_each_person_only_finds_what_they_may_open(filled, name, expected):
    app, _ids = filled
    client = login(app, name)
    found = results(client, "horizonte")
    assert {title for title in EVERYTHING if f"<strong>{title}</strong>" in found} == expected
    # Everything found opens.
    for address in {part.split('"')[0].split("#")[0] for part in found.split('<a href="')[1:]}:
        assert client.get(address).status_code == 200, address


def test_accents_order_and_case_do_not_matter(filled):
    app, _ids = filled
    client = login(app, "finance")
    assert "Clínica Horizonte" in results(client, "HORIZONTE clinica") and "Clínica Horizonte" in results(client, "509442013")
    assert "Worker" in results(client, "worker@example") and "Engenharia" in results(client, "engenharia")
    assert results(client, "clínica inexistente") == ""


def test_pages_are_found_only_when_they_open(filled):
    app, _ids = filled
    assert "Faturas emitidas" in results(login(app, "finance"), "fatura") and "Faturas emitidas" not in results(login(app), "fatura")
    admin = login(app, "admin")
    admin.set_cookie("bs_language", "en")
    assert "Weekly report" in results(admin, "weekly")


def test_short_empty_and_strange_texts(filled):
    app, _ids = filled
    client = login(app)
    assert "Escreva pelo menos 2 letras." in client.get("/pesquisar/?q=a").text
    assert "Escreva pelo menos" not in client.get("/pesquisar/").text
    page = client.get("/pesquisar/", query_string={"q": "<script>alert(1)</script> %_"}).text
    assert "<script>alert(1)" not in page and "Nada encontrado para" in page
    assert client.get("/pesquisar/", query_string={"q": "x" * 5000}).status_code == 200
    assert app.test_client().get("/pesquisar/?q=horizonte").status_code == 302


def test_many_results_say_how_many_are_left(filled):
    app, ids = filled
    with app.app_context():
        db.session.add_all(Task(title=f"Repetida {n}", created_by_id=ids["other"], assignee_id=ids["other"]) for n in range(11))
        db.session.commit()
    found = results(login(app, "other"), "repetida")
    assert found.count("<li>") == 8 and "E mais 3." in found


def test_multiword_search_normalises_each_task_once_and_keeps_late_prefix_matches(filled, monkeypatch):
    from app.services import search

    app, ids = filled
    # The task list puts the newest first. The best matches arrive after eight other results.
    titles = ["Clínica Norte nova", "Clinica Norte antiga", *(f"Plano da Clínica Norte {i}" for i in range(10))]
    with app.app_context():
        db.session.add_all(Task(title=title, created_by_id=ids["other"]) for title in titles)
        db.session.commit()

    calls = []
    normalise = search.search_key

    def counted(value):
        if value in titles:
            calls.append(value)
        return normalise(value)

    monkeypatch.setattr(search, "search_key", counted)
    found = results(login(app, "other"), "clinica norte")
    shown = [titles[1], titles[0], *reversed(titles[-6:])]
    assert [part.split("</strong>")[0] for part in found.split("<strong>")[1:]] == shown
    assert "E mais 4." in found
    assert sorted(calls) == sorted(titles)
