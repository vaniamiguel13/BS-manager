"""Equipment: who has what, since when, and the history that stays."""
from datetime import date

import pytest

from app import db
from app.models import Equipment, EquipmentLoan, User

from test_people import DAY, concurrent, team  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_todo import together


def equipment_form(**values):
    return {"kind": "portatil", "name": "Portátil 7", "serial": "", "bought_on": "", "warranty_until": "", "note": "", **values}


def add(app, **values):
    with app.app_context():
        item = Equipment(**{"kind": "portatil", "name": "Portátil 7", **values})
        db.session.add(item)
        db.session.commit()
        return item.id


def hand_over(client, item_id, person, day="2026-03-10"):
    return client.post(f"/equipamento/{item_id}/entregar", data={"user_id": person, "from_on": day})


def test_only_people_open_equipment_and_each_person_sees_their_own(team):  # noqa: F811
    app, ids = team
    item_id = add(app, serial="ABC-1", note="Riscado")
    assert hand_over(login(app, "hr"), item_id, ids["mate"]).status_code == 302
    for name, status in (("hr", 200), ("reader", 200), ("admin", 200), ("mate", 403), ("worker", 403), ("finance", 403)):
        client = login(app, name)
        assert client.get("/equipamento/").status_code == client.get(f"/equipamento/{item_id}").status_code == status, name
        assert ("ABC-1" in client.get(f"/equipa/{ids['mate']}").text) == (status == 200 or name == "mate"), name
        if name not in ("hr", "admin"):
            for path in ("novo", f"{item_id}/editar", f"{item_id}/entregar", f"{item_id}/receber", f"{item_id}/abater", f"{item_id}/apagar"):
                assert client.post(f"/equipamento/{path}", data={"version": 1}).status_code == 403, (name, path)


def test_equipment_goes_from_one_person_to_another(team):  # noqa: F811
    app, ids = team
    client = login(app, "hr")
    response = client.post("/equipamento/novo", data=equipment_form(serial="ABC-1", bought_on="2025-01-01", warranty_until="2028-01-01"))
    assert response.status_code == 302
    address = "/equipamento/1"
    assert hand_over(client, 1, ids["mate"], "2026-02-01").status_code == 302
    assert hand_over(client, 1, ids["other"]).status_code == 409, "It is still with someone."
    assert client.post(f"{address}/abater", data={"version": 1}).status_code == 409
    for day, message in (("2026-01-31", "Indique uma data entre 01/02/2026 e 10/03/2026."), ("2026-03-11", "Indique uma data entre"), ("", "Indique a data.")):
        refused = client.post(f"{address}/receber", data={"loan_id": 1, "until_on": day})
        assert refused.status_code == 400 and message in refused.text
    assert client.post(f"{address}/receber", data={"loan_id": 1, "until_on": "2026-03-01", "note": "Bateria fraca"}).status_code == 302
    assert client.post(f"{address}/receber", data={"loan_id": 1, "until_on": "2026-03-01"}).status_code == 409
    # The next person cannot have had it before it was returned.
    assert hand_over(client, 1, ids["other"], "2026-02-20").status_code == 400
    assert hand_over(client, 1, ids["other"]).status_code == 302
    assert client.post(f"{address}/receber", data={"loan_id": 1, "until_on": "2026-03-10"}).status_code == 409, "A page left open does not end the loan of someone else."
    page = client.get(address).text
    assert "Bateria fraca" in page and "Está com Other desde 10/03/2026." in page and "Hr entregou" in page and "Com quem:" in page
    assert client.post(f"{address}/apagar", data={"version": 1}).status_code == 409, "Its history stays."
    with app.app_context():
        assert [(loan.user_id, loan.from_on, loan.until_on) for loan in EquipmentLoan.query.order_by(EquipmentLoan.id)] == [
            (ids["mate"], date(2026, 2, 1), date(2026, 3, 1)), (ids["other"], DAY, None)]


def test_retired_equipment_leaves_the_list_and_can_come_back(team):  # noqa: F811
    app, ids = team
    client, item_id = login(app, "hr"), add(app)
    assert client.post(f"/equipamento/{item_id}/abater", data={"version": 1}).status_code == 302
    assert "Portátil 7" not in client.get("/equipamento/").text and "Portátil 7" in client.get("/equipamento/?estado=abatido").text
    assert hand_over(client, item_id, ids["mate"]).status_code == 409 == client.post(f"/equipamento/{item_id}/abater", data={"version": 1}).status_code
    assert client.post(f"/equipamento/{item_id}/abater", data={"version": 2}).status_code == 302
    assert "Portátil 7" in client.get("/equipamento/?estado=disponivel").text and "Portátil 7" not in client.get("/equipamento/?estado=uso").text
    assert client.post(f"/equipamento/{item_id}/apagar", data={"version": 3}).status_code == 302
    with app.app_context():
        assert Equipment.query.count() == 0


@pytest.mark.parametrize("values,message", [
    ({"name": ""}, "Preencha este campo."), ({"kind": "carro"}, "Escolha uma opção da lista."), ({"serial": "abc-1"}, "Já existe equipamento com este número de série."),
    ({"bought_on": "ontem"}, "Indique uma data válida."), ({"note": "x" * 1001}, "Use no máximo 1000 caracteres."),
])
def test_invalid_equipment_is_refused(team, values, message):  # noqa: F811
    app, ids = team
    add(app, serial="ABC-1")
    response = login(app, "hr").post("/equipamento/novo", data=equipment_form(**values))
    assert response.status_code == 400 and message in response.text
    with app.app_context():
        assert Equipment.query.count() == 1


def test_equipment_is_only_handed_to_the_team_and_not_in_the_future(team):  # noqa: F811
    app, ids = team
    item_id = add(app)
    with app.app_context():
        db.session.get(User, ids["other"]).active = False
        db.session.commit()
    client = login(app, "hr")
    for person, day in ((ids["other"], "2026-03-10"), ("", "2026-03-10"), (9999, "2026-03-10"), (ids["mate"], "2026-03-11")):
        response = hand_over(client, item_id, person, day)
        assert response.status_code == 400 and "Entregue em" in response.text, (person, day)
    with app.app_context():
        assert EquipmentLoan.query.count() == 0


def test_searching_finds_the_person_who_has_it(team):  # noqa: F811
    app, ids = team
    client = login(app, "hr")
    first, _second = add(app, serial="ABC-1"), add(app, name="Chave da porta", kind="chave")
    hand_over(client, first, ids["mate"])
    assert "Portátil 7" in client.get("/equipamento/?q=mate").text and "Chave" not in client.get("/equipamento/?q=mate").text.split("<tbody>")[1]
    assert "Nada com estes filtros" in client.get("/equipamento/?q=nada&tipo=chave&estado=xyz").text


def test_equipment_handed_over_twice_at_once_goes_to_one_person(concurrent):  # noqa: F811
    app, ids = concurrent
    item_id = add(app)
    clients = ((login(app, "hr"), ids["mate"]), (login(app, "admin"), ids["other"]))
    assert together([lambda client=client, person=person: hand_over(client, item_id, person) for client, person in clients]) == [302, 409]
    with app.app_context():
        assert EquipmentLoan.query.count() == 1
