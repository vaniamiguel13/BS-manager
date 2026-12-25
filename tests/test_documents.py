"""Company documents: who may read them, editions and confirmed reading."""
import io

import pytest

from app import db
from app.models import Document, DocumentEdition, DocumentReading, StoredFile, User
from app.services import people

from test_customers import PDF, version
from test_people import concurrent, team  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_todo import together


def publish(client, document_id=None, **values):
    data = {"title": "Política de férias", "body": "Peça com antecedência.", "needs_reading": "1", **values}
    path = f"/documentos/{document_id}/editar" if document_id else "/documentos/novo"
    return client.post(path, data={name: value for name, value in data.items() if value is not None}, content_type="multipart/form-data")


def confirm(client, document_id=1, edition=1):
    return client.post(f"/documentos/{document_id}/confirmar", data={"edition": edition})


def waiting(app, user_id):
    with app.app_context():
        return [item.title for item in people.unread(db.session.get(User, user_id))]


def test_everyone_reads_company_documents_and_only_one_person_their_own(team):  # noqa: F811
    app, ids = team
    hr = login(app, "hr")
    assert publish(hr).status_code == 302
    assert publish(hr, title="Contrato", user_id=str(ids["mate"]), body="", file=(io.BytesIO(PDF), "contrato.pdf")).status_code == 302
    for name, sees in (("mate", True), ("hr", True), ("reader", True), ("admin", True), ("worker", False), ("other", False), ("finance", False)):
        client = login(app, name)
        listed = client.get("/documentos/").text
        assert "Política de férias" in listed and ("Contrato" in listed) == sees, name
        for path in ("/documentos/2", "/documentos/2/ficheiro/1"):
            assert client.get(path).status_code == (200 if sees else 403), (name, path)
        assert client.get("/documentos/1").status_code == 200 and client.get("/documentos/1/ficheiro/1").status_code == client.get("/documentos/2/ficheiro/9").status_code - (0 if sees else -1) == 404
        if name not in ("hr", "admin"):
            assert publish(client).status_code == 403 == publish(client, 1).status_code == client.post("/documentos/1/arquivar", data={"version": 1}).status_code, name
        assert confirm(client, 2).status_code == (302 if name == "mate" else 409 if sees else 403), name


def test_a_confirmation_belongs_to_an_edition(team):  # noqa: F811
    app, ids = team
    hr, mate = login(app, "hr"), login(app, "mate")
    publish(hr)
    assert waiting(app, ids["mate"]) == ["Política de férias"] and "Política de férias" in mate.get("/").text
    for _attempt in range(2):
        assert confirm(mate).status_code == 302
    assert waiting(app, ids["mate"]) == [] and "Confirmou a leitura em" in mate.get("/documentos/1").text
    # A small correction makes a new edition but keeps the confirmations.
    assert publish(hr, 1, body="Peça com antecedência. ", version=1).status_code == 302
    with app.app_context():
        assert DocumentEdition.query.count() == 1, "Only spaces at the end are not a change."
    assert publish(hr, 1, body="Peça com um mês de antecedência.", version=version(app, Document, 1)).status_code == 302
    assert waiting(app, ids["mate"]) == [] and waiting(app, ids["other"]) == ["Política de férias"]
    # Someone with the old page open has not read the new one.
    late = login(app, "other").post("/documentos/1/confirmar", data={"edition": 1}, follow_redirects=True)
    assert "Este documento mudou entretanto." in late.text and waiting(app, ids["other"]) == ["Política de férias"]
    assert publish(hr, 1, body="Peça com um mês de antecedência.", again="1", version=version(app, Document, 1)).status_code == 302
    assert waiting(app, ids["mate"]) == ["Política de férias"]
    assert confirm(mate, edition=3).status_code == 302 and waiting(app, ids["mate"]) == []
    with app.app_context():
        assert [(item.number, item.body) for item in DocumentEdition.query.order_by(DocumentEdition.number)] == [
            (1, "Peça com antecedência."), (2, "Peça com um mês de antecedência."), (3, "Peça com um mês de antecedência.")]
        assert [(item.user_id, item.edition) for item in DocumentReading.query.order_by(DocumentReading.edition)] == [(ids["mate"], 1), (ids["mate"], 3)]
    page = hr.get("/documentos/1").text
    assert "1/7" in page and "Edições anteriores" in page


def test_a_new_file_replaces_the_old_one_only_in_the_new_edition(team):  # noqa: F811
    app, ids = team
    hr = login(app, "hr")
    publish(hr, body="", file=(io.BytesIO(PDF), "um.pdf"))
    assert publish(hr, 1, body="Resumo", version=1).status_code == 302
    assert publish(hr, 1, body="Resumo", version=2, file=(io.BytesIO(PDF + b"dois"), "dois.pdf")).status_code == 302
    client = login(app)
    assert [client.get(f"/documentos/1/ficheiro/{number}").data for number in (1, 2, 3)] == [PDF, PDF, PDF + b"dois"]
    with app.app_context():
        assert StoredFile.query.count() == 2


@pytest.mark.parametrize("values,message", [
    ({"title": ""}, "Preencha este campo."), ({"body": ""}, "Escreva o texto ou junte um ficheiro."), ({"body": "x" * 20001}, "Use no máximo 20000 caracteres."), ({"user_id": "9999"}, "Escolha uma opção da lista."),
])
def test_invalid_documents_are_refused(team, values, message):  # noqa: F811
    app, _ids = team
    response = publish(login(app, "hr"), **values)
    assert response.status_code == 400 and message in response.text
    with app.app_context():
        assert Document.query.count() == DocumentEdition.query.count() == 0


def test_an_archived_document_asks_nothing_and_is_only_for_people(team):  # noqa: F811
    app, ids = team
    hr, mate = login(app, "hr"), login(app, "mate")
    publish(hr)
    assert hr.post("/documentos/1/arquivar", data={"version": 1}).status_code == 302
    assert mate.get("/documentos/1").status_code == 404 == mate.get("/documentos/1/ficheiro/1").status_code == confirm(mate).status_code and waiting(app, ids["mate"]) == []
    assert confirm(hr).status_code == 409 == publish(hr, 1, version=2).status_code == hr.post("/documentos/1/arquivar", data={"version": 1}).status_code
    assert "Política" not in hr.get("/documentos/").text and "Política" in hr.get("/documentos/?estado=arquivado").text
    assert "Política" not in mate.get("/documentos/?estado=arquivado").text
    assert hr.post("/documentos/1/arquivar", data={"version": 2}).status_code == 302 and mate.get("/documentos/1").status_code == 200


def test_a_document_edited_meanwhile_is_not_overwritten(team):  # noqa: F811
    app, _ids = team
    hr = login(app, "hr")
    publish(hr)
    assert publish(hr, 1, body="Primeira", version=1).status_code == 302
    late = publish(hr, 1, body="Segunda", version=1)
    assert late.status_code == 409 and "Segunda" in late.text
    with app.app_context():
        assert db.session.get(Document, 1).current.body == "Primeira"


def test_text_is_shown_as_text(team):  # noqa: F811
    app, _ids = team
    publish(login(app, "hr"), title="<i>Título</i>", body="<script>alert(1)</script>")
    page = login(app).get("/documentos/1").text
    assert "&lt;script&gt;alert(1)" in page and "<script>alert(1)" not in page and "<i>Título" not in page


def test_confirming_and_publishing_at_once_agree(concurrent):  # noqa: F811
    app, ids = concurrent
    publish(login(app, "hr"))
    clients = [login(app, "mate"), login(app, "mate")]
    assert together([lambda client=client: confirm(client) for client in clients]) == [302, 302]
    with app.app_context():
        assert DocumentReading.query.count() == 1
    editors = [login(app, "hr"), login(app, "admin")]
    assert together([lambda client=client, body=body: publish(client, 1, body=body, version=1) for client, body in zip(editors, ("A", "B"))]) == [302, 409]
    with app.app_context():
        assert DocumentEdition.query.count() == 2


def test_archiving_or_turning_off_reading_clears_document_notifications(team):  # noqa: F811
    from test_notices import told

    app, ids = team
    hr, mate = login(app, "hr"), login(app, "mate")
    publish(hr, title="Política temporária", body="Ler")
    assert mate.get("/").status_code == 200
    assert any("Política temporária" in text for _kind, text in told(app, ids["mate"]))
    assert hr.post("/documentos/1/editar", data={"title": "Política temporária", "body": "Ler", "version": 1}).status_code == 302
    assert not any("Política temporária" in text for _kind, text in told(app, ids["mate"]))
    assert hr.post("/documentos/1/editar", data={"title": "Política temporária", "body": "Ler v2", "needs_reading": "1", "again": "1", "version": 2}).status_code == 302
    with app.app_context():
        db.session.get(User, ids["mate"]).notified_on = None
        db.session.commit()
    assert mate.get("/").status_code == 200
    assert any("Política temporária" in text for _kind, text in told(app, ids["mate"], unread=False))
    assert hr.post("/documentos/1/arquivar", data={"version": 3}).status_code == 302
    assert not any("Política temporária" in text for _kind, text in told(app, ids["mate"], unread=False))
