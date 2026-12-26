"""Organisations, contacts, next steps, pilots, files, import and merging."""
import io
import re
import threading
import time
from datetime import datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app import db
from app.attendance_time import utc_now
from app.models import (Activity, AreaAccess, Contact, Event, FollowUp, Opportunity, Organisation, OrganisationFile,
                        Pilot, RecordChange, StoredFile, User)
from app.services import customers
from app.utils import now, today

from test_resilience import login, protected, staff, token  # noqa: F401

PDF = b"%PDF-1.4\n%%EOF\n"


@pytest.fixture
def sales(staff):  # noqa: F811
    """worker may edit customers, other may only see them."""
    app, ids = staff
    with app.app_context():
        db.session.add_all([AreaAccess(user_id=ids["worker"], area="comercial", level="editar"),
                            AreaAccess(user_id=ids["other"], area="comercial", level="ver")])
        db.session.commit()
    return app, ids


def organisation_form(**values):
    return {"name": "Hospital Teste", "kind": "potencial", "country": "PT", "tax_number": "", "address": "", "owner_id": "", "tags": "", **values}


def create(client, **values):
    response = client.post("/organizacoes/nova", data=organisation_form(**values))
    assert response.status_code == 302, response.text
    return int(response.location.split("/")[-1].split("#")[0])


def test_a_new_organisation_opens_after_saving(sales):
    app, _ = sales
    client = login(app)
    main = client.get("/organizacoes/nova").text.split("<main")[1]
    assert 'name="next"' not in main.split("</main>")[0]
    page = client.get("/organizacoes/nova?next=/oportunidades/").text
    assert '<input type="hidden" name="next" value="/oportunidades/">' in page
    assert client.post("/organizacoes/nova", data=organisation_form(next="https://example.com/")).location.startswith("/organizacoes/")


def version(app, model, item_id):
    with app.app_context():
        return db.session.get(model, item_id).version


def add(app, *items):
    with app.app_context():
        db.session.add_all(items)
        db.session.commit()
        return [item.id for item in items]


PAGES = ("/organizacoes/", "/organizacoes/{id}", "/organizacoes/exportar", "/oportunidades/", "/oportunidades/relatorio")
EDIT_PAGES = ("/organizacoes/nova", "/organizacoes/{id}/editar", "/organizacoes/{id}/contactos/novo", "/organizacoes/{id}/registos",
              "/organizacoes/{id}/passos/novo", "/organizacoes/{id}/pilotos/novo", "/organizacoes/{id}/ficheiros/novo",
              "/organizacoes/{id}/juntar", "/organizacoes/importar", "/oportunidades/nova")


def test_pages_follow_the_commercial_access(sales):
    app, ids = sales
    organisation_id = create(login(app))
    with app.app_context():
        db.session.add(User(name="Nobody", email="nobody@example.invalid", password_hash=db.session.get(User, ids["other"]).password_hash))
        db.session.commit()
    expected = {"admin": (200, 200), "worker": (200, 200), "other": (200, 403), "nobody": (403, 403)}
    for name, (view, edit) in expected.items():
        client = login(app, name)
        assert {client.get(path.format(id=organisation_id)).status_code for path in PAGES} == {view}, name
        assert {client.get(path.format(id=organisation_id)).status_code for path in EDIT_PAGES} == {edit}, name
        assert ("/organizacoes/" in client.get("/").text) == (view == 200)
    assert app.test_client().get("/organizacoes/").status_code == 302


def test_viewers_cannot_change_anything(sales):
    app, _ = sales
    editor, viewer = login(app), login(app, "other")
    organisation_id = create(editor)
    contact_id, = add(app, Contact(organisation_id=organisation_id, name="Ana"))
    posts = {"/organizacoes/nova": organisation_form(), f"/organizacoes/{organisation_id}/editar": organisation_form(version="1"),
             f"/organizacoes/{organisation_id}/arquivar": {"version": "1"}, f"/organizacoes/contactos/{contact_id}/apagar": {},
             f"/organizacoes/{organisation_id}/juntar": {}, "/organizacoes/importar": {}, "/oportunidades/nova": {}}
    assert {viewer.post(path, data=data).status_code for path, data in posts.items()} == {403}
    page = viewer.get(f"/organizacoes/{organisation_id}").text
    assert "Ana" in page and "/editar" not in page and "Arquivar" not in page and "+ Nov" not in page


def test_organisation_is_checked_and_what_was_typed_stays(sales):
    app, _ = sales
    client = login(app)
    response = client.post("/organizacoes/nova", data=organisation_form(name="", tax_number="123456780", kind="hospital", owner_id="999", address="Rua A"))
    assert response.status_code == 400
    assert "Preencha este campo." in response.text and "Este NIF não é válido" in response.text
    assert response.text.count("Escolha uma opção da lista.") == 2 and "Rua A" in response.text
    assert client.post("/organizacoes/nova", data=organisation_form(name="x" * 201)).status_code == 400
    with app.app_context():
        assert Organisation.query.count() == 0
    # A foreign number is kept as written, since only Portuguese ones can be checked.
    organisation_id = create(client, country="ES", tax_number="x-123 456", tags="Norte,  norte , Clínica  Privada")
    with app.app_context():
        item = db.session.get(Organisation, organisation_id)
        assert item.tax_number == "X123456" and item.tags == ["clínica privada", "norte"]


@pytest.mark.parametrize("number,valid", [("999999990", True), ("PT 999 999 990", True), ("999999991", False), ("99999999", False), ("099999990", False)])
def test_portuguese_tax_number(sales, number, valid):
    app, _ = sales
    status = login(app).post("/organizacoes/nova", data=organisation_form(tax_number=number)).status_code
    assert status == (302 if valid else 400)


def test_possible_duplicate_needs_confirmation(sales):
    app, _ = sales
    client = login(app)
    create(client, name="Hospital São João", tax_number="999999990")
    for data in (organisation_form(name="HOSPITAL  SAO JOAO"), organisation_form(name="Outro", tax_number="999999990")):
        response = client.post("/organizacoes/nova", data=data)
        assert response.status_code == 400 and "Já existe um registo parecido." in response.text
        assert client.post("/organizacoes/nova", data={**data, "confirmed": "1"}).status_code == 302
    with app.app_context():
        assert Organisation.query.count() == 3
        first = Organisation.query.order_by(Organisation.id).first().id
    # Editing something else does not ask again.
    assert client.post(f"/organizacoes/{first}/editar", data=organisation_form(name="Hospital São João", tax_number="999999990", address="Nova", version="1")).status_code == 302


def test_two_people_editing_the_same_organisation(sales):
    app, _ = sales
    first, second = login(app), login(app, "admin")
    organisation_id = create(first, name="Antes")
    path = f"/organizacoes/{organisation_id}/editar"
    assert first.post(path, data=organisation_form(name="Primeiro", address="Rua A", version="1")).status_code == 302
    late = second.post(path, data=organisation_form(name="Segundo", version="1"))
    assert late.status_code == 409
    assert "Alguém alterou este registo" in late.text and 'value="Segundo"' in late.text and "<strong>Primeiro</strong>" in late.text
    with app.app_context():
        assert db.session.get(Organisation, organisation_id).name == "Primeiro"
    # Saving again after seeing the difference is a decision, not an accident.
    current = re.search(r'name="version" value="(\d+)"', late.text)[1]
    assert second.post(path, data=organisation_form(name="Segundo", version=current)).status_code == 302


def test_changing_only_the_tags_is_noticed_by_whoever_saves_next(sales):
    app, _ = sales
    first, second = login(app), login(app, "admin")
    organisation_id = create(first, tags="rastreio")
    path = f"/organizacoes/{organisation_id}/editar"
    assert first.post(path, data=organisation_form(tags="rastreio, norte", version="1")).status_code == 302
    assert second.post(path, data=organisation_form(tags="sul", version="1")).status_code == 409
    with app.app_context():
        assert db.session.get(Organisation, organisation_id).tags == ["norte", "rastreio"]


def test_history_keeps_changes_but_not_personal_details(sales):
    app, _ = sales
    client = login(app)
    organisation_id = create(client, name="Antes")
    client.post(f"/organizacoes/{organisation_id}/editar", data=organisation_form(name="Depois", version="1"))
    path = f"/organizacoes/{organisation_id}/contactos/novo"
    assert client.post(path, data={"name": "Ana Pessoa", "email": "ANA@example.invalid", "phone": "912", "role": "Compras"}).status_code == 302
    with app.app_context():
        contact = Contact.query.one()
        contact_id = contact.id
        assert contact.email == "ana@example.invalid"
    client.post(f"/organizacoes/contactos/{contact_id}/editar", data={"name": "Ana Pessoa", "email": "nova@example.invalid", "phone": "912", "role": "Direção", "version": "1"})
    client.post(f"/organizacoes/contactos/{contact_id}/apagar")
    with app.app_context():
        entries = RecordChange.query.order_by(RecordChange.id).all()
        assert [(item.kind, item.action) for item in entries] == [
            ("organisation", "criou"), ("organisation", "alterou"), ("contact", "criou"), ("contact", "alterou"), ("contact", "apagou")]
        assert entries[1].changes == {"name": ["Antes", "Depois"]}
        assert entries[3].changes == {"role": ["Compras", "Direção"], "email": None}
        stored = " ".join(f"{item.title} {item.changes}" for item in entries)
        assert "Ana" not in stored and "example.invalid" not in stored and Contact.query.count() == 0
    page = client.get(f"/organizacoes/{organisation_id}").text
    assert "Worker alterou" in page and "Antes" in page


def test_contact_with_a_known_email_needs_confirmation(sales):
    app, _ = sales
    client = login(app)
    one, two = create(client, name="Um"), create(client, name="Dois")
    data = {"name": "Ana", "email": "ana@example.invalid"}
    assert client.post(f"/organizacoes/{one}/contactos/novo", data=data).status_code == 302
    again = client.post(f"/organizacoes/{two}/contactos/novo", data=data)
    assert again.status_code == 400 and "Um</a>" in again.text
    assert client.post(f"/organizacoes/{two}/contactos/novo", data={**data, "confirmed": "1"}).status_code == 302
    assert client.post(f"/organizacoes/{two}/contactos/novo", data={"name": "Rui", "email": "nada"}).status_code == 400


def test_do_not_contact_removes_the_links(sales):
    app, _ = sales
    client = login(app)
    organisation_id = create(client)
    add(app, Contact(organisation_id=organisation_id, name="Ana", email="ana@example.invalid", phone="912 000", do_not_contact=True),
        Contact(organisation_id=organisation_id, name="Rui", email="rui@example.invalid", phone="913 000"))
    page = client.get(f"/organizacoes/{organisation_id}").text
    assert "mailto:rui@" in page and "tel:913000" in page and "mailto:ana@" not in page and "tel:912" not in page


def test_search_and_filters(sales):
    app, ids = sales
    client = login(app)
    create(client, name="Hospital São João", tax_number="999999990", tags="norte", kind="cliente")
    second = create(client, name="Clínica 100%", owner_id=ids["worker"])
    add(app, Contact(organisation_id=second, name="Zélia Órfão", email="zelia@example.invalid"))

    def names(**query):
        page = client.get("/organizacoes/", query_string=query).text
        return [name for name in ("Hospital São João", "Clínica 100%") if f">{name}</a>" in page]

    assert names(q="sao joao") == names(q="9999999") == names(tipo="cliente") == names(etiqueta="norte") == ["Hospital São João"]
    assert names(q="zelia orfao") == names(q="ZELIA@example") == names(q="100%") == names(responsavel=ids["worker"]) == ["Clínica 100%"]
    assert names(q="_") == names(tipo="parceiro") == names(estado="arquivadas") == []
    assert len(names(tipo="", responsavel="")) == 2


def test_quiet_organisations(sales):
    app, ids = sales
    old, soon = utc_now() - timedelta(days=60), utc_now() - timedelta(days=5)
    quiet, note_only, called, met, supplier, recent = add(app, *(
        Organisation(name=name, kind=kind, created_at=created) for name, kind, created in (
            ("Quieta", "cliente", old), ("Só nota", "potencial", old), ("Chamada", "cliente", old), ("Reunida", "cliente", old),
            ("Fornecedor", "fornecedor", old), ("Recente", "potencial", soon))))
    add(app, Activity(organisation_id=note_only, kind="nota", happened_at=soon, body="x", author_id=ids["worker"]),
        Activity(organisation_id=called, kind="chamada", happened_at=soon, body="x", author_id=ids["worker"]),
        Activity(organisation_id=quiet, kind="email", happened_at=utc_now() - timedelta(days=45), body="x", author_id=ids["worker"]),
        Event(organisation_id=met, title="Visita", start=now() - timedelta(days=3), created_by_id=ids["worker"]),
        Event(organisation_id=quiet, title="Futura", start=now() + timedelta(days=3), created_by_id=ids["worker"]))
    with app.app_context():
        assert [item.name for item in customers.search(state="paradas")] == ["Quieta", "Só nota"]
        assert customers.last_contacts([met]) == {met: (now() - timedelta(days=3)).date()}


def test_activity_with_next_step(sales):
    app, ids = sales
    client = login(app)
    organisation_id = create(client)
    path = f"/organizacoes/{organisation_id}/registos"
    data = {"kind": "chamada", "happened_at": now().strftime("%Y-%m-%dT%H:%M"), "body": "Falámos.\r\nBem.", "next_title": "Enviar proposta", "next_due": today().isoformat()}
    for change, message in (({"body": ""}, "Preencha este campo."), ({"next_due": ""}, "Indique a data do próximo passo."),
                            ({"next_title": ""}, "Indique o próximo passo."), ({"kind": "carta"}, "Escolha uma opção da lista."),
                            ({"happened_at": (now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")}, "A data não pode ser no futuro."),
                            ({"happened_at": "2026-03-29T01:30"}, "Essa hora não existe por causa da mudança de hora.")):
        response = client.post(path, data={**data, **change})
        assert response.status_code == 400 and message in response.text
    assert client.post(path, data=data).status_code == 302
    with app.app_context():
        assert Activity.query.one().body == "Falámos.\nBem."
        step = FollowUp.query.one()
        assert (step.title, step.due_on, step.assignee_id) == ("Enviar proposta", today(), ids["worker"])
    assert "Enviar proposta" in client.get("/").text
    assert "Enviar proposta" not in login(app, "admin").get("/").text


def test_only_the_author_or_an_administrator_deletes_an_entry(sales):
    app, ids = sales
    organisation_id = create(login(app))
    mine, theirs = add(app, *(Activity(organisation_id=organisation_id, kind="nota", happened_at=utc_now(), body="x", author_id=ids[name]) for name in ("worker", "admin")))
    assert login(app).post(f"/organizacoes/registos/{theirs}/apagar").status_code == 403
    assert login(app).post(f"/organizacoes/registos/{mine}/apagar").status_code == 302
    assert login(app, "admin").post(f"/organizacoes/registos/{theirs}/apagar").status_code == 302


def test_next_step_is_completed_by_its_person_even_without_edit_access(sales):
    app, ids = sales
    organisation_id = create(login(app))
    mine, theirs = add(app, FollowUp(organisation_id=organisation_id, title="Meu", due_on=today() - timedelta(days=2), assignee_id=ids["other"]),
                       FollowUp(organisation_id=organisation_id, title="Alheio", due_on=today(), assignee_id=ids["worker"]))
    viewer = login(app, "other")
    page = viewer.get("/").text
    assert "Em atraso desde" in page and "<strong>Meu</strong>" in page and "<strong>Alheio</strong>" not in page
    assert viewer.post(f"/organizacoes/passos/{theirs}/concluir", data={"version": "1"}).status_code == 403
    assert viewer.post(f"/organizacoes/passos/{mine}/concluir", data={"version": "1", "next": "/"}).location == "/"
    assert viewer.post(f"/organizacoes/passos/{mine}/concluir", data={"version": "1"}).status_code == 409
    with app.app_context():
        assert db.session.get(FollowUp, mine).done_by_id == ids["other"]
    assert "<strong>Meu</strong>" not in viewer.get("/").text
    assert viewer.post(f"/organizacoes/passos/{mine}/concluir", data={"version": "2"}).status_code == 302
    with app.app_context():
        assert db.session.get(FollowUp, mine).done_at is None
    assert "<strong>Meu</strong>" in viewer.get("/").text


def test_next_step_needs_someone_with_access(sales):
    app, ids = sales
    client = login(app)
    organisation_id = create(client)
    add(app, User(name="Sem Acesso", email="none@example.invalid", password_hash="x"))
    with app.app_context():
        outsider = User.query.filter_by(name="Sem Acesso").one().id
    path = f"/organizacoes/{organisation_id}/passos/novo"
    assert "Sem Acesso" not in client.get(path).text
    data = {"title": "Ligar", "due_on": today().isoformat(), "assignee_id": outsider}
    assert client.post(path, data=data).status_code == 400
    assert client.post(path, data={**data, "assignee_id": ids["other"]}).status_code == 302


def test_pilot_rules(sales):
    app, _ = sales
    client = login(app)
    organisation_id = create(client)
    path = f"/organizacoes/{organisation_id}/pilotos/novo"
    data = {"title": "Piloto", "starts_on": "2027-01-10", "ends_on": "2027-02-10", "status": "planeado", "sites": "A\nB", "criteria": "", "outcome": ""}
    assert "O fim não pode ser anterior" in client.post(path, data={**data, "ends_on": "2027-01-09"}).text
    assert "Resuma o resultado" in client.post(path, data={**data, "status": "sucesso"}).text
    assert client.post(path, data=data).status_code == 302
    with app.app_context():
        pilot_id = Pilot.query.one().id
    path = f"/organizacoes/pilotos/{pilot_id}/editar"
    assert client.post(path, data={**data, "status": "sucesso", "outcome": "Correu bem", "version": "1"}).status_code == 302
    assert client.post(path, data={**data, "version": "1"}).status_code == 409


def upload(client, organisation_id, data=PDF, name="contrato.pdf", **values):
    return client.post(f"/organizacoes/{organisation_id}/ficheiros/novo", content_type="multipart/form-data",
                       data={"file": (io.BytesIO(data), name), "kind": "contrato", "expires_on": "", **values})


def test_files_are_checked_by_content_and_downloaded_as_attachments(sales):
    app, _ = sales
    client = login(app)
    organisation_id = create(client)
    for data, name in ((b"<html><script>alert(1)</script>", "pagina.pdf"), (b"", "vazio.pdf"), (b"PK\x03\x04", "folha.xlsx")):
        response = upload(client, organisation_id, data, name)
        assert response.status_code == 400 and "Só são aceites ficheiros PDF, PNG ou JPEG." in response.text
    assert upload(client, organisation_id, name="..\\pasta/con\u202etrato.html").status_code == 302
    with app.app_context():
        item = OrganisationFile.query.one()
        item_id = item.id
        assert (item.file.name, item.file.content_type, item.file.size) == ("contrato.html.pdf", "application/pdf", len(PDF))
    response = login(app, "other").get(f"/organizacoes/ficheiros/{item_id}")
    assert response.data == PDF and response.headers["Content-Disposition"].startswith("attachment") and response.headers["X-Content-Type-Options"] == "nosniff"
    assert client.post(f"/organizacoes/ficheiros/{item_id}/apagar").status_code == 302
    with app.app_context():
        assert StoredFile.query.count() == OrganisationFile.query.count() == 0


def test_upload_limit_applies_only_to_uploads_by_signed_in_people(protected):  # noqa: F811
    app, _ = protected
    admin = login(app, "admin")
    page = admin.get("/organizacoes/nova")
    organisation_id = int(admin.post("/organizacoes/nova", data=organisation_form(csrf_token=token(page))).location.split("/")[-1])
    path, big = f"/organizacoes/{organisation_id}/ficheiros/novo", PDF + b"0" * 3_000_000

    def send(client, target, data, **values):
        return client.post(target, data={"file": (io.BytesIO(data), "a.pdf"), "kind": "contrato", **values}, content_type="multipart/form-data")

    csrf = token(admin.get(path))
    assert send(admin, path, big).status_code == 400  # Without the token.
    assert send(admin, path, big, csrf_token=csrf).status_code == 302
    too_large = send(admin, path, PDF + b"0" * 10_700_000, csrf_token=csrf)
    assert too_large.status_code == 413 and "O ficheiro é demasiado grande" in too_large.text
    slightly = send(admin, path, PDF + b"0" * 10_490_000, csrf_token=csrf)
    assert slightly.status_code == 400 and "mais de 10 MB" in slightly.text
    assert send(admin, "/comentarios/novo", big, csrf_token=csrf).status_code == 413
    assert send(app.test_client(), path, big).status_code == 413


def test_expiring_documents_reach_the_responsible_person(sales):
    app, ids = sales
    client = login(app)
    mine, nobody, theirs = create(client, name="Minha", owner_id=ids["worker"]), create(client, name="De ninguém"), create(client, name="Alheia", owner_id=ids["admin"])
    for organisation_id, days in ((mine, 10), (nobody, -3), (theirs, 5), (mine, 90)):
        assert upload(client, organisation_id, name=f"doc{organisation_id}-{days}.pdf", expires_on=(today() + timedelta(days=days)).isoformat()).status_code == 302
    page = client.get("/").text
    assert f"doc{mine}-10.pdf" in page and f"doc{nobody}--3.pdf" in page
    assert f"doc{theirs}-5.pdf" not in page and f"doc{mine}-90.pdf" not in page


def test_archive_and_restore(sales):
    app, _ = sales
    client = login(app)
    organisation_id = create(client)
    assert client.post(f"/organizacoes/{organisation_id}/arquivar", data={"version": "9"}).status_code == 409
    assert client.post(f"/organizacoes/{organisation_id}/arquivar", data={"version": "1"}).status_code == 302
    assert client.get(f"/organizacoes/{organisation_id}/editar").status_code == 409
    assert client.post(f"/organizacoes/{organisation_id}/contactos/novo", data={"name": "Ana"}).status_code == 409
    step_id, = add(app, FollowUp(organisation_id=organisation_id, title="Fechado", due_on=today(), assignee_id=sales[1]["worker"]))
    assert client.post(f"/organizacoes/passos/{step_id}/concluir", data={"version": "1"}).status_code == 409
    page = client.get(f"/organizacoes/{organisation_id}").text
    assert "Organização arquivada" in page and "Reativar" in page and "Registar contacto" not in page
    assert client.post(f"/organizacoes/{organisation_id}/arquivar", data={"version": "2"}).status_code == 302
    assert client.get(f"/organizacoes/{organisation_id}/editar").status_code == 200


def test_merge_moves_everything(sales):
    app, ids = sales
    client = login(app)
    keep, other = create(client, name="Fica", tags="norte"), create(client, name="Repetida", tax_number="999999990", kind="cliente", tags="sul", owner_id=ids["worker"])
    earlier = create(client, name="Mais antiga")
    client.post(f"/organizacoes/{other}/juntar", data={"other_id": earlier, "version": version(app, Organisation, other), "other_version": "1"})
    add(app, Contact(organisation_id=other, name="Ana"), Opportunity(organisation_id=other, title="Venda"), Pilot(organisation_id=other, title="Piloto", starts_on=today()),
        FollowUp(organisation_id=other, title="Ligar", due_on=today(), assignee_id=ids["worker"]),
        Activity(organisation_id=other, kind="nota", happened_at=utc_now(), body="x", author_id=ids["worker"]),
        Event(organisation_id=other, title="Reunião", start=datetime(2027, 1, 1, 10), created_by_id=ids["worker"]))
    upload(client, other)
    assert "Repetida" in client.get(f"/organizacoes/{keep}/juntar?outra={other}").text
    data = {"other_id": other, "version": version(app, Organisation, keep), "other_version": version(app, Organisation, other)}
    assert client.post(f"/organizacoes/{keep}/juntar", data={**data, "other_version": "99"}).status_code == 409
    assert client.post(f"/organizacoes/{keep}/juntar", data={**data, "other_id": keep, "other_version": data["version"]}).status_code == 409
    assert client.post(f"/organizacoes/{keep}/juntar", data=data).status_code == 302
    with app.app_context():
        item = db.session.get(Organisation, keep)
        assert (item.name, item.tax_number, item.kind, item.owner_id, item.tags) == ("Fica", "999999990", "cliente", ids["worker"], ["norte", "sul"])
        for model in (Contact, Opportunity, Pilot, FollowUp, Activity, Event, OrganisationFile):
            assert model.query.one().organisation_id == keep
        assert db.session.get(Organisation, other).archived_at
    assert client.get(f"/organizacoes/{other}").location == client.get(f"/organizacoes/{earlier}").location == f"/organizacoes/{keep}"
    assert client.post(f"/organizacoes/{keep}/juntar", data=data).status_code == 409
    page = client.get(f"/organizacoes/{keep}").text
    assert "juntou outra organização" in page and "Repetida" in page


CSV = "Organização;Tipo;NIF;Etiquetas;Contacto;Email;Não contactar\n" \
      "Hospital Novo;Cliente;999999990;Norte, Sul;Ana;ana@example.invalid;\n" \
      "HOSPITAL NOVO;;;;Rui;;sim\n" \
      "Existente;;;;Zé;ze@example.invalid;\n" \
      "Existente;;;;Já Cá;;\n" \
      ";;;;Sem Casa;;\n" \
      "Errada;Planeta;123;;;;\n"


def import_csv(client, text, **values):
    data = text if isinstance(text, bytes) else text.encode()
    return client.post("/organizacoes/importar", data={"file": (io.BytesIO(data), "lista.csv"), **values}, content_type="multipart/form-data")


def test_import_shows_the_result_before_saving(sales):
    app, ids = sales
    client = login(app)
    existing = create(client, name="Existente")
    add(app, Contact(organisation_id=existing, name="Já cá"))
    preview = import_csv(client, CSV)
    assert preview.status_code == 200 and "Linha 6" in preview.text and "Tipo desconhecido." in preview.text and "NIF inválido." in preview.text
    with app.app_context():
        assert Organisation.query.count() == 1
    done = client.post("/organizacoes/importar", data={"confirmed": "1", "text": CSV})
    assert done.status_code == 302 and "1 organizações e 3 contactos" in client.get("/organizacoes/").text
    with app.app_context():
        new = Organisation.query.filter_by(name="Hospital Novo").one()
        assert (new.kind, new.tax_number, new.tags, new.owner_id) == ("cliente", "999999990", ["norte", "sul"], ids["worker"])
        assert {(item.name, item.do_not_contact) for item in new.contacts} == {("Ana", False), ("Rui", True)}
        assert {item.name for item in db.session.get(Organisation, existing).contacts} == {"Já cá", "Zé"}
    again = import_csv(client, CSV)
    assert "Não há nada de novo neste ficheiro." in again.text


def test_import_reads_common_files_and_refuses_the_rest(sales):
    app, _ = sales
    client = login(app)
    assert "Clínica" in import_csv(client, "Organização;Tipo\nClínica;Cliente\n".encode("cp1252")).text
    assert "Clinic" in import_csv(client, "Organisation,Type\nClinic,Lead\n").text
    for text, message in (("", "Escolha um ficheiro CSV com dados."), ("Nome\nX\n", "Falta a coluna"), ('Organização\n"aberta\n', "Não foi possível ler"),
                          ("Organização\n" + "x\n" * 2001, "mais de 2000 linhas"), ("Organização\n" + "x" * 1_100_000, "mais de 1 MB")):
        response = import_csv(client, text)
        assert response.status_code == 400 and message in response.text, message


def test_duplicate_import_headers_in_different_languages_cannot_hide_an_opt_out(sales):
    app, _ids = sales
    client = login(app)
    client.set_cookie("bs_language", "en")
    text = "Organisation;Contact;Não contactar;Do not contact\nSerra;Ana;sim;\n"
    preview = import_csv(client, text)
    saved = client.post("/organizacoes/importar", data={"confirmed": "1", "text": text})
    with app.app_context():
        assert Organisation.query.count() == Contact.query.count() == 0
    for response in (preview, saved):
        assert response.status_code == 400
        assert "The column “Do not contact” appears more than once." in response.text


def test_extra_cell_cannot_hide_a_contact_preference(sales):
    app, _ids = sales
    client = login(app)
    text = ("Organisation;Contact;Email;Do not contact\n"
            "Serra;Ana;ana@example.invalid;\n"
            "Serra;Ana;ana@example.invalid;;yes\n")
    preview = import_csv(client, text)
    client.set_cookie("bs_language", "en")
    saved = client.post("/organizacoes/importar", data={"confirmed": "1", "text": text})
    with app.app_context():
        assert Organisation.query.count() == Contact.query.count() == 0
    assert preview.status_code == saved.status_code == 400
    assert "A linha 3 tem mais colunas do que o cabeçalho." in preview.text
    assert "Row 3 has more columns than the header." in saved.text


def test_import_counts_multiline_cells_as_one_spreadsheet_row(sales):
    app, _ids = sales
    client = login(app)
    text = ('Organisation;Contact;Do not contact\r\n'
            '"Serra\r\nNorte";Ana;yes\r\n'
            '\r\n'
            'Serra;Bruno;ye\r\n')
    preview = import_csv(client, text)
    client.set_cookie("bs_language", "en")
    saved = client.post("/organizacoes/importar", data={"confirmed": "1", "text": text})
    assert preview.status_code == saved.status_code == 400
    assert "Na linha 4, indique sim ou não" in preview.text
    assert "On row 4, enter yes or no" in saved.text


def test_blank_heading_cannot_hide_a_contact_preference(sales):
    app, _ids = sales
    client = login(app)
    text = ("Organisation;Contact;Email;  ;Do not contact;Extra\n"
            "Serra;Ana;ana@example.invalid;;;A\n"
            "Serra;Ana;ana@example.invalid;yes;;B\n")
    preview = import_csv(client, text)
    client.set_cookie("bs_language", "en")
    saved = client.post("/organizacoes/importar", data={"confirmed": "1", "text": text})
    with app.app_context():
        assert Organisation.query.count() == Contact.query.count() == 0
    assert preview.status_code == saved.status_code == 400
    assert "A linha 3 tem dados na coluna 4, que não tem título." in preview.text
    assert "Row 3 contains data in column 4, which has no heading." in saved.text
    assert import_csv(client, text.replace(";yes;;", ";;yes;")).status_code == 200


def test_an_unknown_contact_preference_cannot_be_lost_to_a_duplicate(sales):
    app, _ids = sales
    client = login(app)
    text = ("Organisation;Contact;Email;Do not contact\n"
            "Serra;Ana;ana@example.invalid;\n"
            "Serra;Ana;ana@example.invalid;sm\n")
    preview = import_csv(client, text)
    client.set_cookie("bs_language", "en")
    saved = client.post("/organizacoes/importar", data={"confirmed": "1", "text": text})
    with app.app_context():
        assert Organisation.query.count() == Contact.query.count() == 0
    assert preview.status_code == saved.status_code == 400
    assert "Na linha 3, indique sim ou não em «Não contactar»" in preview.text
    assert "On row 3, enter yes or no in “Do not contact”" in saved.text


def test_import_accepts_explicit_contact_choices_and_blank_cells(sales):
    app, _ids = sales
    client = login(app)
    yes = ["sim", "Yes", "1", "X", "TRUE"]
    no = ["não", "NAO", "No", "0", "False", ""]
    text = "Organização;Contacto;Não contactar\n" + "".join(f"Serra;Pessoa {i};{answer}\n" for i, answer in enumerate(yes + no))
    assert client.post("/organizacoes/importar", data={"confirmed": "1", "text": text}).status_code == 302
    with app.app_context():
        assert [c.do_not_contact for c in Contact.query.order_by(Contact.id)] == [True] * len(yes) + [False] * len(no)


def test_export_can_be_imported_again(sales):
    app, _ = sales
    client = login(app)
    organisation_id = create(client, name="=Hospital", tags="norte")
    create(client, name="Sem contactos", kind="cliente")
    add(app, Contact(organisation_id=organisation_id, name="Ana", phone="+351 912", do_not_contact=True))
    text = client.get("/organizacoes/exportar").data.decode("utf-8-sig")
    assert "'=Hospital" in text and "'+351 912" in text and text.count("\n") == 3
    assert client.get("/organizacoes/exportar?tipo=cliente").data.decode("utf-8-sig").count("\n") == 2
    with app.app_context():
        for model in (RecordChange, Contact, db.metadata.tables["organisation_tag"], Organisation):
            db.session.execute(db.delete(model))
        db.session.commit()
    client.post("/organizacoes/importar", data={"confirmed": "1", "text": text})
    assert client.get("/organizacoes/exportar").data.decode("utf-8-sig") == text


def test_calendar_link_is_visible_only_with_access(sales):
    app, ids = sales
    client = login(app)
    organisation_id = create(client, name="Hospital Discreto")
    assert f'value="{organisation_id}" selected' in client.get(f"/calendario/evento/novo?organizacao={organisation_id}").text
    data = {"title": "Visita", "start": "2027-01-04T10:00", "end": "2027-01-04T11:00", "organisation_id": organisation_id}
    for unknown in ("999", "0", "x"):
        assert client.post("/calendario/evento", data={**data, "organisation_id": unknown}).status_code == 400, unknown
    assert client.post("/calendario/evento", data=data).status_code == 302
    feed = "/calendario/eventos?start=2027-01-01&end=2027-02-01"
    assert next(item for item in client.get(feed).json if item["kind"] == "evento")["link"] == "Hospital Discreto"
    with app.app_context():
        AreaAccess.query.filter_by(user_id=ids["worker"]).delete()
        db.session.commit()
        event_id = Event.query.one().id
    assert "Hospital Discreto" not in client.get(feed).text and "Hospital Discreto" not in client.get(f"/calendario/evento/{event_id}/editar").text
    # The author can still change the event, and the link stays as it was.
    assert client.post(f"/calendario/evento/{event_id}/editar", data={key: value for key, value in data.items() if key != "organisation_id"} | {"title": "Nova", "version": 1}).status_code == 302
    with app.app_context():
        assert (Event.query.one().title, Event.query.one().organisation_id) == ("Nova", organisation_id)
    assert client.post("/calendario/evento", data=data).status_code == 400


@pytest.mark.parametrize("item", [
    lambda org, user: Organisation(name="x", kind="hospital"),
    lambda org, user: Opportunity(organisation_id=org, title="x", stage="ganho"),
    lambda org, user: Opportunity(organisation_id=org, title="x", stage="perdido", closed_on=today()),
    lambda org, user: Opportunity(organisation_id=org, title="x", value_cents=-1),
    lambda org, user: Pilot(organisation_id=org, title="x", starts_on=today(), ends_on=today() - timedelta(days=1)),
    lambda org, user: Activity(organisation_id=org, kind="carta", happened_at=utc_now(), body="x", author_id=user),
])
def test_database_refuses_impossible_records(sales, item):
    app, ids = sales
    organisation_id = create(login(app))
    with app.app_context():
        db.session.add(item(organisation_id, ids["worker"]))
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_adding_to_an_organisation_waits_for_a_merge_in_progress(sales):
    """PostgreSQL: a contact saved during a merge would otherwise stay on the archived record."""
    app, _ = sales
    client = login(app)
    organisation_id = create(client)
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("SQLite allows one writer at a time")
        merging = db.engine.connect()
    merging.execute(db.text("UPDATE organisation SET archived_at = now(), version = version + 1 WHERE id = :id"), {"id": organisation_id})
    answers = []
    saving = threading.Thread(target=lambda: answers.append(client.post(f"/organizacoes/{organisation_id}/contactos/novo", data={"name": "Ana"}).status_code))
    saving.start()
    time.sleep(0.5)
    assert saving.is_alive() and not answers
    merging.commit()
    merging.close()
    saving.join(10)
    assert answers == [409]
    with app.app_context():
        assert Contact.query.count() == 0


def test_last_contacts_skips_empty_ids_and_eager_loads_event_skips(sales):
    from sqlalchemy import event as sa_event
    from app.services import customers as customer_service

    app, ids = sales
    client = login(app)
    org_ids = [create(client, name=f"Clinica {i}") for i in range(6)]
    with app.app_context():
        assert customer_service.last_contacts([]) == {}
        for oid in org_ids:
            db.session.add(Event(organisation_id=oid, title="Reunião semanal", start=datetime(2025, 1, 6, 10), end=datetime(2025, 1, 6, 11), repeats="semanal", created_by_id=ids["worker"]))
        db.session.commit()
        seen = []
        listener = lambda *args: seen.append(args[2])  # noqa: E731
        sa_event.listen(db.engine, "before_cursor_execute", listener)
        try:
            got = customer_service.last_contacts(org_ids)
        finally:
            sa_event.remove(db.engine, "before_cursor_execute", listener)
        assert len(got) == len(org_ids)
        # Activity + Event + repeating Event + batched selectinload(Event.skips) = 4 queries regardless of org count.
        assert len(seen) <= 4


def test_csv_import_deduplicates_same_tax_number_within_one_file(sales):
    from app.services import customers as customer_service

    app, ids = sales
    rows = [
        list(customer_service.COLUMNS),
        ["Hospital Central", "cliente", "501442600", "PT", "", "", "Ana", "Diretora", "ana@example.invalid", "", ""],
        ["Hospital Central EPE", "cliente", "501442600", "PT", "", "", "Bruno", "Compras", "bruno@example.invalid", "", ""],
    ]
    with app.app_context():
        items = customer_service.read_import(rows)
        assert len(items) == 1 and len(items[0]["contacts"]) == 2
        created, contacts = customer_service.save_import(items, db.session.get(User, ids["worker"]))
        db.session.commit()
        assert (created, contacts) == (1, 2) and Organisation.query.filter_by(tax_number="501442600").count() == 1


def test_organisation_merge_and_concurrent_project_or_invoice_edit_do_not_deadlock(sales):
    from datetime import date
    from app.models import Invoice, Project

    app, ids = sales
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
        admin = db.session.get(User, ids["admin"])
        keep, other = Organisation(name="Keep Lock"), Organisation(name="Other Lock")
        db.session.add_all([keep, other])
        db.session.flush()
        proj = Project(name="Projeto Lock", status=Project.ACTIVE, lead_id=admin.id, members=[admin], organisation_id=other.id)
        inv = Invoice(number="FT-LOCK/1", organisation_id=other.id, issued_on=date(2026, 3, 1), due_on=date(2026, 3, 20),
                      net_cents=10000, vat_rate="23", vat_cents=2300, total_cents=12300)
        db.session.add_all([proj, inv])
        db.session.commit()
        keep_id, other_id, proj_id, inv_id = keep.id, other.id, proj.id, inv.id

    clients, barrier, results, errors = [login(app, "admin"), login(app, "admin"), login(app, "admin")], threading.Barrier(3), {}, []

    def run(name, fn):
        try:
            barrier.wait(timeout=10)
            results[name] = fn()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=("merge", lambda: clients[0].post(
            f"/organizacoes/{keep_id}/juntar", data={"other_id": other_id, "version": 1, "other_version": 1}).status_code)),
        threading.Thread(target=run, args=("project", lambda: clients[1].post(
            f"/projetos/{proj_id}/editar", data={"name": "Projeto Lock 2", "status": "ativo", "lead_id": ids["admin"],
                                                 "members": [ids["admin"]], "organisation_id": other_id, "version": 1}).status_code)),
        threading.Thread(target=run, args=("invoice", lambda: clients[2].post(
            f"/faturas/{inv_id}/editar", data={"number": "FT-LOCK/1", "organisation_id": other_id, "issued_on": "2026-03-01",
                                               "due_on": "2026-03-25", "net": "100", "vat_rate": "23", "version": 1}).status_code)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert errors == [] and results.get("merge") == 302
    assert results.get("project") in (302, 400) and results.get("invoice") in (302, 400)
    with app.app_context():
        assert db.session.get(Organisation, other_id).archived_at is not None
        assert db.session.get(Project, proj_id).organisation_id == keep_id
        assert db.session.get(Invoice, inv_id).organisation_id == keep_id


def test_commercial_dashboard_cards_org_detail_and_personal_expenses_stay_constant_queries(sales):
    from datetime import date
    from sqlalchemy import event
    from app.models import Expense, FollowUp, OrganisationFile, Project, StoredFile

    app, ids = sales
    admin = login(app, "admin")
    assert admin.get("/").status_code == 200  # Warm daily notification check.

    def seed(prefix, count, org_id):
        with app.app_context():
            u = db.session.get(User, ids["admin"])
            for i in range(count):
                other_org = Organisation(name=f"{prefix} Org {i}", owner_id=u.id)
                proj = Project(name=f"{prefix} Proj {i}", status=Project.ACTIVE, lead_id=u.id, members=[u], organisation_id=org_id)
                sf = StoredFile(name=f"{prefix}-{i}.pdf", content_type="application/pdf", size=5, data=b"%PDF-", uploaded_by_id=u.id)
                db.session.add_all([other_org, proj, sf])
                db.session.flush()
                db.session.add(OrganisationFile(organisation_id=org_id, file_id=sf.id, kind="contrato", expires_on=date(2026, 3, 20)))
                db.session.add(FollowUp(organisation_id=other_org.id, title=f"{prefix} Step {i}", due_on=date(2026, 3, 12), assignee_id=u.id))
                db.session.add(FollowUp(organisation_id=org_id, title=f"{prefix} Own {i}", due_on=date(2026, 3, 12), assignee_id=u.id))
                db.session.add(Expense(kind=Expense.CLAIM, status=Expense.PENDING, description=f"{prefix} Claim {i}", category="software",
                                       spent_on=date(2026, 3, 5), total_cents=1000, vat_cents=0, vat_rate="0", person_id=u.id, project_id=proj.id))
            db.session.commit()

    with app.app_context():
        main_org = Organisation(name="Main Eager Org", owner_id=ids["admin"])
        db.session.add(main_org)
        db.session.commit()
        org_id = main_org.id

    def measure(path):
        seen = []
        def listener(*_args):
            seen.append(1)
        with app.app_context():
            engine = db.engine
        event.listen(engine, "before_cursor_execute", listener)
        try:
            assert admin.get(path).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return len(seen)

    seed("A", 1, org_id)
    before = {path: measure(path) for path in ("/", f"/organizacoes/{org_id}", "/despesas/")}
    seed("B", 5, org_id)
    after = {path: measure(path) for path in before}
    assert after == before


def test_org_owner_change_merge_step_date_change_and_bom_csv(sales):
    from app.models import Notification

    app, ids = sales
    worker, admin = login(app), login(app, "admin")
    org_a = create(worker, name="Org A", owner_id=ids["worker"])
    org_b = create(admin, name="Org B", owner_id=ids["admin"])
    assert upload(worker, org_a, name="contrato-a.pdf", expires_on=(today() + timedelta(days=5)).isoformat()).status_code == 302
    assert upload(worker, org_b, name="contrato-b.pdf", expires_on=(today() + timedelta(days=5)).isoformat()).status_code == 302
    step_id, = add(app, FollowUp(organisation_id=org_a, title="Ligar hoje", due_on=today() - timedelta(days=2), assignee_id=ids["worker"]))
    with app.app_context():
        file_a = OrganisationFile.query.filter_by(organisation_id=org_a).one().id
        file_b = OrganisationFile.query.filter_by(organisation_id=org_b).one().id
    assert worker.get("/").status_code == 200 and admin.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"file:{file_a}:")).count() == 1
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"step:{step_id}:")).count() == 1
        assert Notification.query.filter_by(user_id=ids["admin"], read_at=None).filter(Notification.key.startswith(f"file:{file_b}:")).count() == 1
    # 1. Moving an overdue step to another due date still <= today settles the superseded date notice.
    assert worker.post(f"/organizacoes/passos/{step_id}/editar", data={
        "title": "Ligar hoje", "due_on": today().isoformat(), "assignee_id": ids["worker"], "version": "1",
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], key=f"step:{step_id}:{today() - timedelta(days=2)}", read_at=None).count() == 0
    # 2. Reassigning Org A to Admin settles Worker's expiring-file notice immediately.
    assert worker.post(f"/organizacoes/{org_a}/editar", data={
        "name": "Org A", "kind": "potencial", "country": "PT", "owner_id": ids["admin"], "version": version(app, Organisation, org_a),
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"file:{file_a}:")).count() == 0
    # 3. Merging Org B (owned by Admin) into an org owned by Worker settles Admin's expiring-file notice.
    org_c = create(worker, name="Org C", owner_id=ids["worker"])
    assert worker.post(f"/organizacoes/{org_c}/juntar", data={
        "other_id": org_b, "version": version(app, Organisation, org_c), "other_version": version(app, Organisation, org_b),
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], read_at=None).filter(Notification.key.startswith(f"file:{file_b}:")).count() == 0
    # 4. Direct confirmed CSV text with leading UTF-8 BOM parses header cleanly.
    bom_csv = "\ufeffOrganização;Tipo\nHospital BOM;Cliente\n"
    assert worker.post("/organizacoes/importar", data={"confirmed": "1", "text": bom_csv}).status_code == 302
    with app.app_context():
        assert Organisation.query.filter_by(name="Hospital BOM").count() == 1


def test_nif_rejects_non_ascii_digits_and_admin_email_rejects_separators(sales):
    from app.countries import valid_portuguese_tax_number

    assert valid_portuguese_tax_number("501442600") is True
    assert valid_portuguese_tax_number("5\u0660\u0661\u0664\u0664\u0662\u0666\u0660\u0660") is False
    app, _ids = sales
    admin = login(app, "admin")
    for bad in ("a@example.invalid,b@example.invalid", "a@example.invalid;b@example.invalid"):
        res = admin.post("/admin/utilizadores/novo", data={"name": "Lista", "email": bad, "vacation_days": "22", "active": "1"})
        assert res.status_code == 400


def test_skipped_repeating_meeting_is_not_counted_as_contact_and_old_ended_series_stays_visible(sales):
    from datetime import date, datetime, timedelta, timezone
    from app.models import EventSkip
    from app.services import customers as customer_service

    app, ids = sales
    client = login(app)
    skipped_org = create(client, name="Hospital Cancelado")
    ended_org = create(client, name="Hospital Antigo")
    with app.app_context():
        day = today()
        meeting_day = day - timedelta(days=5)
        db.session.get(Organisation, skipped_org).created_at = datetime(2020, 1, 1, tzinfo=timezone.utc)
        ev_skipped = Event(organisation_id=skipped_org, title="Reunião semanal", start=datetime.combine(meeting_day, datetime.min.time().replace(hour=10)),
                           end=datetime.combine(meeting_day, datetime.min.time().replace(hour=11)), repeats="semanal", repeats_until=meeting_day, created_by_id=ids["worker"],
                           skips=[EventSkip(day=meeting_day)])
        ev_ended = Event(organisation_id=ended_org, title="Série antiga", start=datetime(2024, 1, 8, 10), end=datetime(2024, 1, 8, 11),
                         repeats="semanal", repeats_until=date(2024, 1, 22), created_by_id=ids["worker"])
        db.session.add_all([ev_skipped, ev_ended])
        db.session.commit()
        assert customer_service.last_contacts([skipped_org, ended_org]) == {ended_org: date(2024, 1, 22)}
        quiet_ids = {org.id for org in customer_service.search(state="paradas").all()}
        assert skipped_org in quiet_ids


def test_reassigning_completed_follow_up_does_not_notify_new_assignee(sales):
    from app.models import Notification

    app, ids = sales
    worker = login(app)
    org_id = create(worker, name="Clinica Passo Feito")
    assert worker.post(f"/organizacoes/{org_id}/passos/novo", data={
        "title": "Enviar minuta", "due_on": str(today()), "assignee_id": ids["worker"],
    }).status_code == 302
    with app.app_context():
        step_id = FollowUp.query.filter_by(organisation_id=org_id).one().id
    assert worker.post(f"/organizacoes/passos/{step_id}/concluir", data={"version": version(app, FollowUp, step_id)}).status_code == 302
    assert worker.post(f"/organizacoes/passos/{step_id}/editar", data={
        "title": "Enviar minuta", "due_on": str(today()), "assignee_id": ids["admin"], "version": version(app, FollowUp, step_id),
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"step-given:{step_id}").count() == 0


def test_import_keeps_a_contact_opt_out_in_either_row_order(sales):
    app, _ids = sales
    client = login(app)
    text = ("Organização;Contacto;Email;Não contactar\n"
            "Serra;Inês;ines@example.invalid;\n"
            "SERRA;INES;INES@example.invalid;sim\n"
            "Serra;Ana;ana@example.invalid;yes\n"
            "Serra;Ana;ana@example.invalid;no\n"
            "Serra;Ana;outra@example.invalid;\n")
    preview = import_csv(client, text)
    assert client.post("/organizacoes/importar", data={"confirmed": "1", "text": text}).status_code == 302
    with app.app_context():
        organisation = Organisation.query.filter_by(name="Serra").one()
        assert [(c.email, c.do_not_contact) for c in Contact.query.order_by(Contact.id)] == [
            ("ines@example.invalid", True), ("ana@example.invalid", True), ("outra@example.invalid", False)]
        address = f"/organizacoes/{organisation.id}"
    assert preview.text.count('>Não contactar</span>') == 2
    page = client.get(address).text
    assert "mailto:ines@" not in page and "mailto:ana@" not in page and "mailto:outra@" in page


def test_import_skips_conflicting_and_ambiguous_organisations(sales):
    app, _ids = sales
    client = login(app)
    first = create(client, name="Clínica Norte", tax_number="999999990")
    create(client, name="Clínica Sul", tax_number="501442600")
    create(client, name="Serra")
    second = create(client, name="SERRA", tax_number="509442013", confirmed="1")
    text = ("Organização;NIF;Contacto\n"
            "Clinica Norte;501442600;Ana\n"
            "Serra;;Rui\n"
            "Outro;;Bia\n")
    preview = import_csv(client, text)
    assert client.post("/organizacoes/importar", data={"confirmed": "1", "text": text}).status_code == 302
    with app.app_context():
        assert [(person.name, person.organisation.name) for person in Contact.query] == [("Bia", "Outro")]
    assert "Linha 2" in preview.text and "Linha 3" in preview.text
    assert preview.text.count("Verifique o nome e o NIF da organização.") == 2
    # A unique tax number still recognises a renamed organisation.
    corrected = "Organização;NIF;Contacto\nNova designação;999999990;Ana\nSerra;509442013;Rui\n"
    assert client.post("/organizacoes/importar", data={"confirmed": "1", "text": corrected}).status_code == 302
    with app.app_context():
        assert Contact.query.filter_by(name="Ana").one().organisation_id == first
        assert Contact.query.filter_by(name="Rui").one().organisation_id == second


def test_import_checks_later_names_and_numbers_before_grouping_contacts(sales):
    app, _ids = sales
    client = login(app)
    create(client, name="Norte", tax_number="999999990")
    create(client, name="Sul", tax_number="501442600")
    text = ("Organização;NIF;Contacto\n"
            "Nova designação;999999990;Ana\n"
            "Sul;999999990;Rui\n"
            "Outra;;Bia\n"
            "Outra;501442600;Lia\n"
            "Outra;999999990;Eva\n")
    assert client.post("/organizacoes/importar", data={"confirmed": "1", "text": text}).status_code == 302
    with app.app_context():
        assert Organisation.query.count() == 2
        assert {(c.name, c.organisation.name) for c in Contact.query} == {("Bia", "Sul"), ("Lia", "Sul")}


def test_import_recognises_the_same_contact_by_stored_name_and_tax_number(sales):
    app, _ids = sales
    client = login(app)
    organisation = create(client, name="Norte", tax_number="999999990")
    text = ("Organização;NIF;Contacto;Email;Não contactar\n"
            "Norte;;Inês;ines@example.invalid;\n"
            "Nome anterior;999999990;INES;ines@example.invalid;sim\n"
            "Nome anterior;999999990;Inês;outra@example.invalid;\n")
    preview = import_csv(client, text)
    assert client.post("/organizacoes/importar", data={"confirmed": "1", "text": text}).status_code == 302
    with app.app_context():
        assert [(c.organisation_id, c.email, c.do_not_contact) for c in Contact.query.order_by(Contact.id)] == [
            (organisation, "ines@example.invalid", True), (organisation, "outra@example.invalid", False)]
    assert "Contactos novos <strong>2</strong>" in preview.text
    assert preview.text.count(">Não contactar</span>") == 1
    assert "Não há nada de novo neste ficheiro." in import_csv(client, text).text


def test_import_matches_a_missing_address_before_removing_existing_contacts(sales):
    app, _ids = sales
    client = login(app)
    organisation = create(client, name="Norte", tax_number="999999990")
    add(app, Contact(organisation_id=organisation, name="Inês", email="ines@example.invalid"))
    text = ("Organização;NIF;Contacto;Email;Não contactar\n"
            "Norte;;Inês;;sim\n"
            "Nome anterior;999999990;INES;outro@example.invalid;\n")
    assert "Não há nada de novo neste ficheiro." in import_csv(client, text).text
    assert client.post("/organizacoes/importar", data={"confirmed": "1", "text": text}).status_code == 302
    with app.app_context():
        contact = Contact.query.one()
        assert contact.email == "ines@example.invalid" and not contact.do_not_contact


def test_import_matches_many_contacts_without_comparing_every_pair(sales, monkeypatch):
    from app.services import customers

    app, ids = sales
    rows = [["Organização", "Contacto", "Email", "Não contactar"]]
    rows.extend(["Serra", f"Pessoa {i}", f"p{i}@example.invalid", ""] for i in range(50))
    rows.extend([["Serra", "PESSOA 0", "outra@example.invalid", ""], ["Serra", "Pessoa 0", "", "sim"],
                 ["Serra", "Pessoa 1", "", ""], ["Serra", "Pessoa 2", "p2@example.invalid", "yes"]])
    calls = []
    normalise = customers.search_key

    def counted(value):
        if value.lower().startswith("pessoa "):
            calls.append(1)
        return normalise(value)

    monkeypatch.setattr(customers, "search_key", counted)
    with app.app_context():
        items = customers.read_import(rows)
        assert [c["email"] for c in items[0]["contacts"] if c["do_not_contact"]] == ["p0@example.invalid", "p2@example.invalid"]
        assert customers.save_import(items, db.session.get(User, ids["worker"])) == (1, 51)
        db.session.commit()
        assert customers.read_import(rows)[0]["contacts"] == []
    assert len(calls) <= 4 * len(rows)
