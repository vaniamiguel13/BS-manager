"""Sales stages, the report and amounts."""
from datetime import timedelta

import pytest

from app import db
from app.models import Opportunity, Organisation, RecordChange
from app.money import format_money, parse_money
from app.services import customers
from app.utils import today

from test_customers import add, create, sales, version  # noqa: F401
from test_resilience import login, staff  # noqa: F401


def form(**values):
    return {"title": "Rastreio", "value": "1.250,50", "expected_on": "", "owner_id": "", "stage": "novo", "lost_reason": "", "lost_note": "", "closed_on": "", **values}


def opportunity(app, client, **values):
    organisation_id = create(client)
    response = client.post("/oportunidades/nova", data=form(organisation_id=organisation_id, **values))
    assert response.status_code == 302, response.text
    with app.app_context():
        return Opportunity.query.order_by(Opportunity.id.desc()).first().id, organisation_id


@pytest.mark.parametrize("text,cents", [("0,29", 29), ("0.29", 29), ("1250", 125000), ("1.250", 125000), ("1,250", 125000), ("1.250,5", 125050),
                                        ("1,250.50", 125050), ("1 250,50 €", 125050), ("1.250.000,01", 125000001), ("12,3", 1230)])
def test_amounts_people_type(text, cents):
    assert parse_money(text) == cents


@pytest.mark.parametrize("text", ["", "abc", "-5", "1,2,3", "1.25.000", "1.250.50", "12,345,6", "1e5", "٣"])
def test_amounts_that_are_refused(text):
    with pytest.raises(ValueError):
        parse_money(text)


def test_amounts_follow_the_language(sales):  # noqa: F811
    app, _ = sales
    with app.test_request_context():
        assert format_money(123456789) == "1\N{NO-BREAK SPACE}234\N{NO-BREAK SPACE}567,89\N{NO-BREAK SPACE}€"
        assert format_money(-150, 0) == "-2\N{NO-BREAK SPACE}€" and format_money(None) == ""
    with app.test_request_context(headers={"Cookie": "bs_language=en"}):
        assert format_money(123456789) == "€1,234,567.89"


def test_opportunity_is_checked(sales):  # noqa: F811
    app, _ = sales
    client = login(app)
    organisation_id = create(client)
    for change, message in (({"title": ""}, "Preencha este campo."), ({"value": "muito"}, "Indique um valor como 1250,50."), ({"value": "1000000000"}, "O valor é demasiado alto."),
                            ({"stage": "fechado"}, "Escolha uma opção da lista."), ({"stage": "perdido"}, "Escolha uma opção da lista."), ({"organisation_id": "999"}, "Escolha uma opção da lista."),
                            ({"stage": "ganho", "closed_on": (today() + timedelta(days=1)).isoformat()}, "A data não pode ser no futuro.")):
        response = client.post("/oportunidades/nova", data=form(organisation_id=organisation_id, **change) if "organisation_id" not in change else form(**change))
        assert response.status_code == 400 and message in response.text, change
    with app.app_context():
        assert Opportunity.query.count() == 0


def test_winning_makes_a_customer_and_keeps_history(sales):  # noqa: F811
    app, _ = sales
    client = login(app)
    item_id, organisation_id = opportunity(app, client)
    assert client.post(f"/oportunidades/{item_id}/fase", data={"stage": "ganho", "version": "1"}).status_code == 302
    assert "passou a cliente" in client.get("/oportunidades/").text
    with app.app_context():
        item = db.session.get(Opportunity, item_id)
        assert (item.closed_on, item.value_cents, item.organisation.kind) == (today(), 125050, "cliente")
        assert RecordChange.query.filter_by(kind="opportunity", action="alterou").one().changes["stage"] == ["novo", "ganho"]
    # Reopening clears the closing date.
    assert client.post(f"/oportunidades/{item_id}/fase", data={"stage": "proposta", "version": "2"}).status_code == 302
    with app.app_context():
        assert db.session.get(Opportunity, item_id).closed_on is None


def test_losing_asks_for_the_reason(sales):  # noqa: F811
    app, _ = sales
    client = login(app)
    item_id, _organisation_id = opportunity(app, client)
    response = client.post(f"/oportunidades/{item_id}/fase", data={"stage": "perdido", "version": "1"})
    assert f"/oportunidades/{item_id}/editar?fase=perdido" in response.location
    assert 'value="perdido" selected' in client.get(response.location).text
    assert client.post(f"/oportunidades/{item_id}/editar", data=form(stage="perdido", lost_reason="preco", version="1")).status_code == 302
    assert ">Preço<" in client.get("/oportunidades/?estado=perdido").text


def test_moving_checks_stage_version_and_access(sales):  # noqa: F811
    app, _ = sales
    client = login(app)
    item_id, organisation_id = opportunity(app, client)
    path = f"/oportunidades/{item_id}/fase"
    assert client.post(path, data={"stage": "nada", "version": "1"}).status_code == 400
    assert client.post(path, data={"stage": "piloto", "version": "7"}).status_code == 409
    assert login(app, "other").post(path, data={"stage": "piloto", "version": "1"}).status_code == 403
    client.post(f"/organizacoes/{organisation_id}/arquivar", data={"version": version(app, Organisation, organisation_id)})
    assert client.post(path, data={"stage": "piloto", "version": "1"}).status_code == 409
    assert "Rastreio" not in client.get("/oportunidades/").text


def test_two_people_editing_the_same_opportunity(sales):  # noqa: F811
    app, _ = sales
    client = login(app)
    item_id, _organisation_id = opportunity(app, client)
    path = f"/oportunidades/{item_id}/editar"
    assert client.post(path, data=form(value="2000", version="1")).status_code == 302
    late = login(app, "admin").post(path, data=form(value="3000", version="1"))
    assert late.status_code == 409 and "<strong>2000,00</strong>" in late.text and 'value="3000"' in late.text


def test_board_and_list_show_the_same(sales):  # noqa: F811
    app, _ = sales
    client = login(app)
    item_id, _organisation_id = opportunity(app, client)
    board, listed, viewer = client.get("/oportunidades/").text, client.get("/oportunidades/?vista=lista").text, login(app, "other").get("/oportunidades/").text
    assert "data-board" in board and "data-board" not in listed and all("Rastreio" in page for page in (board, listed, viewer))
    assert "Mudar fase" in board and "Mudar fase" not in viewer and "draggable" not in viewer


def test_opportunity_values_keep_cents_across_pages(sales):  # noqa: F811
    app, _ = sales
    client = login(app, "admin")
    organisation_id = create(client)
    day = today()
    add(app, Opportunity(organisation_id=organisation_id, title="A", stage="novo", value_cents=1049, expected_on=day),
        Opportunity(organisation_id=organisation_id, title="B", stage="novo", value_cents=549),
        Opportunity(organisation_id=organisation_id, title="C", stage="ganho", value_cents=327, closed_on=day),
        Opportunity(organisation_id=organisation_id, title="D", stage="perdido", value_cents=213, closed_on=day, lost_reason="preco"))

    def page(path):
        response = client.get(path)
        assert response.status_code == 200
        return response.text.replace("\N{NO-BREAK SPACE}", " ")

    board = page("/oportunidades/")
    for view in (page("/oportunidades/?vista=lista"), board, page(f"/organizacoes/{organisation_id}")):
        assert "10,49 €" in view and "5,49 €" in view
    assert "15,98 €" in board and "15,98 €" in page("/gestao/semana")
    report = page("/oportunidades/relatorio")
    assert report.count("15,98 €") == 2 and "10,49 €" in report  # Total, stage and forecast month.
    assert "3,27 €" in report and report.count("2,13 €") == 2  # Won, lost and loss reason.


def test_report_adds_up(sales):  # noqa: F811
    app, _ = sales
    client = login(app)
    organisation_id = create(client)
    archived = create(client, name="Arquivada")
    day = today()
    add(app, *(Opportunity(organisation_id=organisation_id, title="x", **values) for values in (
        {"stage": "novo", "value_cents": 1000, "expected_on": day}, {"stage": "novo", "value_cents": None}, {"stage": "proposta", "value_cents": 500, "expected_on": day - timedelta(days=400)},
        {"stage": "ganho", "value_cents": 7000, "closed_on": day}, {"stage": "ganho", "value_cents": 100, "closed_on": day - timedelta(days=500)},
        {"stage": "perdido", "value_cents": 300, "closed_on": day, "lost_reason": "preco"}, {"stage": "perdido", "value_cents": 200, "closed_on": day, "lost_reason": "preco"})),
        Opportunity(organisation_id=archived, title="x", stage="novo", value_cents=99999))
    client.post(f"/organizacoes/{archived}/arquivar", data={"version": "1"})
    with app.app_context():
        report = customers.report(day - timedelta(days=30), day)
        assert report["open"] == (3, 1500) and report["won"] == (1, 7000) and report["lost"] == (2, 500) and report["win_rate"] == 33
        assert report["stages"][0] == ("novo", 2, 1000) and report["months"] == [(day.replace(day=1), 1, 1000)]
        assert (report["reasons"], report["late"], report["undated"]) == ([("preco", 2, 500)], 1, 1)
        assert customers.report(day - timedelta(days=9), day - timedelta(days=8))["win_rate"] is None
    assert client.get("/oportunidades/relatorio?de=2027-02-01&ate=2027-01-01").status_code == 200
    assert "33%" in client.get("/oportunidades/relatorio").text
    extreme = client.get("/oportunidades/relatorio?ate=0001-01-01")
    assert extreme.status_code == 200 and "O fim do período não pode ser anterior ao início." in extreme.text
