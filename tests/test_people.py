"""The team: directory, private records, own data, training, joining and leaving, announcements and dates to celebrate."""
import io
from datetime import date, datetime, timedelta

import pytest

from app import db
from app.models import (Announcement, AreaAccess, ChecklistTemplate, Equipment, EquipmentLoan, RecordChange, StaffChecklist, StaffRecord, StaffStep, StoredFile, Training, User)
from app.services import people

from test_customers import PDF, version
from test_resilience import login, staff  # noqa: F401
from test_todo import together

DAY = date(2026, 3, 10)  # A Tuesday.


@pytest.fixture
def team(staff, monkeypatch):  # noqa: F811
    """It is 10 March 2026. mate answers to worker, other to nobody. hr edits the People area and reader only sees it."""
    app, ids = staff
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 10, 12))
    with app.app_context():
        secret = db.session.get(User, ids["other"]).password_hash
        for name, areas in (("mate", {}), ("hr", {"pessoas": "editar"}), ("reader", {"pessoas": "ver"}), ("finance", {"financas": "editar", "comercial": "editar"})):
            user = User(name=name.title(), email=f"{name}@example.invalid", password_hash=secret, areas=[AreaAccess(area=area, level=level) for area, level in areas.items()])
            db.session.add(user)
            db.session.flush()
            ids[name] = user.id
        db.session.add(StaffRecord(user_id=ids["mate"], manager_id=ids["worker"], job_title="Engenharia", department="Plataforma", phone="910 000 001", starts_on=date(2024, 3, 15), contract="certo",
                                   contract_ends_on=date(2026, 4, 1), emergency_name="Pessoa Próxima", emergency_phone="910 000 999"))
        db.session.commit()
    return app, ids


def record_form(**values):
    return {"job_title": "", "department": "", "phone": "", "manager_id": "", "starts_on": "", "contract": "", "contract_ends_on": "", "probation_ends_on": "",
            "emergency_name": "", "emergency_relation": "", "emergency_phone": "", **{name: str(value) for name, value in values.items()}}


# ── Who sees what ──

def test_everyone_sees_the_directory_but_only_the_person_and_people_see_the_record(team):
    app, ids = team
    address = f"/equipa/{ids['mate']}"
    for name, private in (("worker", False), ("other", False), ("finance", False), ("mate", True), ("hr", True), ("reader", True), ("admin", True)):
        client = login(app, name)
        listed, page = client.get("/equipa/").text, client.get(address).text
        for text in ("910 000 001", "Engenharia", "Plataforma", "mate@example.invalid"):
            assert text in listed and text in page, (name, text)
        for text in ("910 000 999", "Pessoa Próxima", "A termo certo", "Formação e certificados"):
            assert text not in listed and (text in page) == private, (name, text)


def test_writing_follows_the_area_and_each_person_only_writes_about_themselves(team):
    app, ids = team
    with app.app_context():
        db.session.add_all([Training(user_id=ids["mate"], title="Curso", done_on=DAY), StaffChecklist(user_id=ids["mate"], kind="entrada", due_on=DAY, created_by_id=ids["hr"], steps=[StaffStep(title="Passo")]),
                            Announcement(title="Aviso", starts_on=DAY, ends_on=DAY, created_by_id=ids["hr"])])
        db.session.commit()
    mate = ids["mate"]
    paths = {f"/equipa/{mate}/ficha": record_form(), f"/equipa/{mate}/listas/saida": {"due_on": "2026-03-20", "steps": "Passo"}, "/equipa/passos/1": {"done": "1"},
             "/equipa/avisos/novo": {"title": "X", "starts_on": "2026-03-10", "ends_on": "2026-03-10"}, "/equipa/avisos/1/editar": {}, "/equipa/avisos/1/apagar": {"version": 1}, "/equipa/listas/1/apagar": {}}
    for name in ("worker", "other", "finance", "mate", "reader"):
        client = login(app, name)
        for path, data in paths.items():
            assert client.post(path, data=data).status_code == 403, (name, path)
        assert client.get("/equipa/prazos").status_code == (200 if name == "reader" else 403)
        for path in (f"/equipa/{mate}/formacao/nova", "/equipa/formacao/1/editar", "/equipa/formacao/1/apagar"):
            assert client.post(path, data={"version": 1, "title": "Curso", "done_on": "2026-03-01"} if "apagar" not in path and name == "mate" else {}).status_code == \
                ((302 if "nova" in path else 409 if "apagar" in path else 302) if name == "mate" else 403), (name, path)
    assert login(app, "hr").get("/equipa/prazos").status_code == 200


def test_the_page_of_someone_who_left_is_only_for_people(team):
    app, ids = team
    with app.app_context():
        db.session.get(User, ids["mate"]).active = False
        db.session.commit()
    address = f"/equipa/{ids['mate']}"
    assert login(app, "worker").get(address).status_code == 404 and "Mate" not in login(app, "worker").get("/equipa/").text
    page = login(app, "hr").get(address)
    assert page.status_code == 200 and "Sem conta ativa" in page.text


def test_searching_the_directory_ignores_accents_and_order(team):
    app, ids = team
    with app.app_context():
        db.session.add(StaffRecord(user_id=ids["other"], job_title="Investigação clínica", department="Ciência"))
        db.session.commit()
    client = login(app)
    assert "Other" in client.get("/equipa/?q=clinica+OTHER").text
    assert "Ninguém corresponde" in client.get("/equipa/?q=nada+disto").text
    filtered = client.get("/equipa/?departamento=Plataforma").text
    assert "Mate" in filtered and "other@example.invalid" not in filtered


# ── Records ──

def test_people_write_a_record_and_the_history_never_holds_private_details(team):
    app, ids = team
    client = login(app, "hr")
    form = record_form(job_title="Dados", department="Ciência", manager_id=ids["worker"], starts_on="2025-01-10", contract="certo", contract_ends_on="2026-12-31", emergency_name="Segredo Um", emergency_phone="911 222 333")
    assert client.post(f"/equipa/{ids['other']}/ficha", data=form).status_code == 302
    with app.app_context():
        record = db.session.get(User, ids["other"]).record
        assert (record.job_title, record.manager_id, record.emergency_phone) == ("Dados", ids["worker"], "911 222 333")
    assert client.post(f"/equipa/{ids['other']}/ficha", data=form | {"version": "1", "job_title": "Dados clínicos", "emergency_phone": "919 999 999", "emergency_name": "Segredo Dois"}).status_code == 302
    with app.app_context():
        stored = " ".join(str(item.changes) + item.title for item in RecordChange.query)
        assert "Dados clínicos" in stored and not any(text in stored for text in ("Segredo", "919 999 999", "911 222 333"))
    page = client.get(f"/equipa/{ids['other']}").text
    assert "Telefone de emergência:" in page and "Hr alterou" in page


@pytest.mark.parametrize("values,message", [
    ({"contract": "outro"}, "Escolha uma opção da lista."), ({"manager_id": "9999"}, "Escolha uma opção da lista."), ({"department": "x" * 121}, "Use no máximo 120 caracteres."),
    ({"starts_on": "2026-13-01"}, "Indique uma data válida."), ({"starts_on": "2026-03-01", "contract_ends_on": "2026-02-01", "contract": "certo"}, "O fim não pode ser anterior ao início."),
    ({"starts_on": "2026-03-01", "probation_ends_on": "2026-02-01"}, "O fim não pode ser anterior ao início."), ({"contract": "semtermo", "contract_ends_on": "2027-01-01"}, "Um contrato sem termo não tem data de fim."),
    ({"emergency_name": "Alguém"}, "Indique o telefone deste contacto."),
])
def test_invalid_records_change_nothing(team, values, message):
    app, ids = team
    response = login(app, "hr").post(f"/equipa/{ids['other']}/ficha", data=record_form(**values))
    assert response.status_code == 400 and message in response.text
    with app.app_context():
        assert db.session.get(User, ids["other"]).record is None


def test_nobody_answers_to_themselves_or_in_a_circle(team):
    app, ids = team
    client = login(app, "hr")
    assert client.post(f"/equipa/{ids['other']}/ficha", data=record_form(manager_id=ids["mate"])).status_code == 302
    own = client.post(f"/equipa/{ids['worker']}/ficha", data=record_form(manager_id=ids["worker"]))
    assert own.status_code == 400 and "Escolha uma opção da lista." in own.text
    circle = client.post(f"/equipa/{ids['worker']}/ficha", data=record_form(manager_id=ids["other"]))
    assert circle.status_code == 400 and "Other já responde a Worker, diretamente ou não." in circle.text


def test_a_record_changed_meanwhile_is_not_overwritten(team):
    app, ids = team
    client, address = login(app, "hr"), f"/equipa/{ids['mate']}/ficha"
    assert client.post(address, data=record_form(job_title="Primeira", version=1)).status_code == 302
    late = client.post(address, data=record_form(job_title="Segunda", version=1))
    assert late.status_code == 409 and "Segunda" in late.text
    # Two people starting the same record: the second sees what the first wrote.
    assert client.post(f"/equipa/{ids['other']}/ficha", data=record_form(job_title="Primeira")).status_code == 302
    assert client.post(f"/equipa/{ids['other']}/ficha", data=record_form(job_title="Segunda")).status_code == 409
    with app.app_context():
        assert {record.job_title for record in StaffRecord.query} == {"Primeira"}


# ── What each person writes ──

def test_each_person_writes_their_own_contacts_and_nothing_else(team):
    app, ids = team
    client = login(app, "mate")
    page = client.get("/equipa/os-meus-dados").text
    assert "910 000 999" in page and "contract_ends_on" not in page
    form = {"version": 1, "phone": "920 000 000", "emergency_name": "Outra", "emergency_relation": "irmã", "emergency_phone": "930 000 000", "birth_day": "29", "birth_month": "2", "shares_anniversary": "1",
            "job_title": "Direção", "manager_id": "", "contract": "semtermo"}
    assert client.post("/equipa/os-meus-dados", data=form).status_code == 302
    with app.app_context():
        record = db.session.get(User, ids["mate"]).record
        assert (record.phone, record.emergency_relation, record.birthday, record.shares_anniversary) == ("920 000 000", "irmã", date(2000, 2, 29), True)
        assert (record.job_title, record.manager_id, record.contract) == ("Engenharia", ids["worker"], "certo")
        assert "2000-02-29" not in " ".join(str(item.changes) for item in RecordChange.query)
    # Taking the birthday back removes it.
    assert client.post("/equipa/os-meus-dados", data={"version": 2, "phone": "920 000 000"}).status_code == 302
    with app.app_context():
        record = db.session.get(User, ids["mate"]).record
        assert record.birthday is None and record.shares_anniversary is False and record.emergency_phone == ""


@pytest.mark.parametrize("day,month", [("30", "2"), ("", "5"), ("5", ""), ("0", "1"), ("x", "1")])
def test_an_incomplete_birthday_is_refused(team, day, month):
    app, ids = team
    response = login(app, "other").post("/equipa/os-meus-dados", data={"birth_day": day, "birth_month": month})
    assert response.status_code == 400 and "Indique o dia e o mês, ou deixe os dois vazios." in response.text
    with app.app_context():
        assert db.session.get(User, ids["other"]).record is None


# ── Dates to celebrate ──

def test_only_shared_dates_are_celebrated(team):
    app, ids = team
    with app.app_context():
        mate = db.session.get(User, ids["mate"]).record
        assert people.celebrations(DAY, DAY + timedelta(14)) == [], "Nothing is shown before the person chooses it."
        mate.birthday, mate.shares_anniversary = date(2000, 3, 12), True
        db.session.add(StaffRecord(user_id=ids["other"], starts_on=DAY, shares_anniversary=True))
        db.session.commit()
        found = people.celebrations(DAY, DAY + timedelta(14))
        assert [(item.person.name, item.on, item.years) for item in found] == [("Mate", date(2026, 3, 12), None), ("Mate", date(2026, 3, 15), 2)], "The first day at work is not an anniversary."
        # Across the end of the year, and on 28 February in years without a 29th.
        mate.birthday = date(2000, 1, 2)
        assert [item.on for item in people.celebrations(date(2026, 12, 25), date(2027, 1, 8))] == [date(2027, 1, 2)]
        mate.birthday = date(2000, 2, 29)
        assert people.celebrations(date(2027, 2, 1), date(2027, 2, 28))[0].on == date(2027, 2, 28) and people.celebrations(date(2028, 2, 1), date(2028, 3, 1))[0].on == date(2028, 2, 29)
        db.session.commit()
    client = login(app, "finance")
    home = client.get("/").text
    assert "Datas a celebrar" in home and "2 anos na equipa" in home
    events = client.get("/calendario/eventos?start=2026-02-20&end=2026-03-20").get_json()
    assert [(item["title"], item["start"]) for item in events if item["kind"] == "celebracao"] == [("Aniversário de Mate", "2026-02-28"), ("Mate: 2 anos na equipa", "2026-03-15")]
    with app.app_context():
        db.session.get(User, ids["mate"]).active = False
        db.session.commit()
    assert "Datas a celebrar" not in client.get("/").text


# ── Training ──

def test_training_is_private_and_a_renewal_ends_the_warning(team):
    app, ids = team
    client = login(app, "mate")
    address = f"/equipa/{ids['mate']}/formacao/nova"
    form = {"title": "Primeiros socorros", "provider": "Escola", "done_on": "2024-04-01", "expires_on": "2026-04-01"}
    assert client.post(address, data=form | {"file": (io.BytesIO(PDF), "certificado.pdf")}, content_type="multipart/form-data").status_code == 302
    assert "Primeiros socorros" in client.get("/").text and "Certificado: Primeiros socorros" in login(app, "hr").get("/").text
    for name, status in (("mate", 200), ("hr", 200), ("reader", 200), ("worker", 403), ("finance", 403)):
        assert login(app, name).get("/equipa/formacao/1/ficheiro").status_code == status, name
    assert client.post(address, data=form | {"title": "PRIMEIROS  Socorros", "done_on": "2026-03-09", "expires_on": "2028-03-09"}).status_code == 302
    assert "Documentos e certificados" not in client.get("/").text
    with app.app_context():
        assert people.expiring_training(DAY) == []
    # Deleting also removes the certificate.
    assert client.post("/equipa/formacao/1/apagar", data={"version": 1}).status_code == 302
    with app.app_context():
        assert Training.query.count() == 1 and StoredFile.query.count() == 0


@pytest.mark.parametrize("values,message", [
    ({"title": ""}, "Preencha este campo."), ({"done_on": "2026-03-11"}, "Indique uma data entre 01/01/1950 e 10/03/2026."), ({"done_on": "2026-03-01", "expires_on": "2026-02-01"}, "O fim não pode ser anterior ao início."),
    ({"file": (io.BytesIO(b"MZ"), "virus.exe")}, "PDF"),
])
def test_invalid_training_is_refused(team, values, message):
    app, ids = team
    response = login(app, "mate").post(f"/equipa/{ids['mate']}/formacao/nova", data={"title": "Curso", "done_on": "2026-03-01", **values}, content_type="multipart/form-data")
    assert response.status_code == 400 and message in response.text
    with app.app_context():
        assert Training.query.count() == StoredFile.query.count() == 0


# ── Joining and leaving ──

def test_a_leaving_list_starts_with_what_the_person_has_and_stays_with_people(team):
    app, ids = team
    with app.app_context():
        laptop = Equipment(kind="portatil", name="Portátil 7")
        db.session.add(laptop)
        db.session.flush()
        db.session.add(EquipmentLoan(equipment_id=laptop.id, user_id=ids["mate"], from_on=DAY))
        db.session.commit()
    client, address = login(app, "hr"), f"/equipa/{ids['mate']}/listas/saida"
    assert "Receber: Portátil 7" in client.get(address).text
    assert client.post(address, data={"due_on": "2026-03-05", "steps": "- Receber: Portátil 7\n\n* Fechar a conta  \n", "keep": "1"}).status_code == 302
    with app.app_context():
        assert [step.title for step in StaffStep.query.order_by(StaffStep.id)] == ["Receber: Portátil 7", "Fechar a conta"]
        assert db.session.get(ChecklistTemplate, "saida").steps == "Fechar a conta", "What one person returns is not a step for everyone."
    assert "Saída" not in login(app, "mate").get(f"/equipa/{ids['mate']}").text
    assert client.get(address).status_code == 302, "One unfinished list of each kind is enough."
    assert "Lista de saída com passos por fazer" in client.get("/equipa/prazos").text
    # The page says what it wants, so doing it twice agrees.
    for _attempt in range(2):
        assert client.post("/equipa/passos/1", data={"done": "1"}).status_code == 302
    client.post("/equipa/passos/2", data={"done": "1"})
    with app.app_context():
        assert db.session.get(StaffChecklist, 1).left == 0 and db.session.get(StaffStep, 1).done_by_id == ids["hr"]
    assert "com passos por fazer" not in client.get("/equipa/prazos").text
    client.post("/equipa/passos/2", data={"done": ""})
    with app.app_context():
        assert db.session.get(StaffStep, 2).done_at is None is db.session.get(StaffStep, 2).done_by_id
    assert client.post("/equipa/listas/1/apagar").status_code == 302
    with app.app_context():
        assert StaffChecklist.query.count() == StaffStep.query.count() == 0


def test_a_joining_list_is_shown_to_the_person(team):
    app, ids = team
    client, address = login(app, "hr"), f"/equipa/{ids['mate']}/listas/entrada"
    assert 'value="2024-03-15"' in client.get(address).text, "The first day comes from the record."
    for steps in ("", "\n \n", "x" * 201, "\n".join("a" * 3 for _ in range(101))):
        response = client.post(address, data={"due_on": "2026-03-10", "steps": steps})
        assert response.status_code == 400 and "Escreva um passo por linha" in response.text
    assert client.post(address, data={"due_on": "2026-03-10", "steps": "Assinar"}).status_code == 302
    page = login(app, "mate").get(f"/equipa/{ids['mate']}").text
    assert "Assinar" in page and "/equipa/passos/1" not in page
    assert client.get(f"/equipa/{ids['mate']}/listas/outra").status_code == 404


# ── Announcements ──

def test_announcements_are_on_the_home_page_between_their_dates(team, monkeypatch):
    app, ids = team
    client = login(app, "hr")
    form = {"title": "Obras no edifício", "body": "<b>Sexta</b>", "starts_on": "2026-03-11", "ends_on": "2026-03-12"}
    assert client.post("/equipa/avisos/novo", data=form).status_code == 302
    assert "Obras" not in client.get("/").text and "Por publicar" in client.get("/equipa/avisos").text and "Obras" not in login(app).get("/equipa/avisos").text
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 12, 23, 59))
    home = login(app).get("/").text
    assert "Obras no edifício" in home and "&lt;b&gt;Sexta" in home
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 13, 0, 1))
    assert "Obras" not in login(app).get("/").text and "Obras" in login(app).get("/equipa/avisos").text
    late = client.post("/equipa/avisos/novo", data=form | {"ends_on": "2026-03-10"})
    assert late.status_code == 400 and "O fim não pode ser anterior ao início." in late.text
    assert client.post("/equipa/avisos/1/editar", data=form | {"title": "Obras adiadas", "version": 1}).status_code == 302
    assert client.post("/equipa/avisos/1/editar", data=form | {"version": 1}).status_code == 409 == client.post("/equipa/avisos/1/apagar", data={"version": 1}).status_code
    assert client.post("/equipa/avisos/1/apagar", data={"version": version(app, Announcement, 1)}).status_code == 302
    with app.app_context():
        assert Announcement.query.count() == 0


# ── What needs attention ──

def test_people_are_told_about_dates_and_loose_ends(team):
    app, ids = team
    with app.test_request_context():
        assert [(item.text, item.on) for item in people.alerts(DAY)] == [("Fim do contrato", date(2026, 4, 1))]
        assert people.alerts(date(2026, 1, 30)) == [], "Contracts are shown 60 days before."
        mate = db.session.get(User, ids["mate"]).record
        mate.probation_ends_on = DAY - timedelta(1)
        db.session.add(StaffRecord(user_id=ids["other"], probation_ends_on=DAY + timedelta(30)))
        laptop = Equipment(kind="portatil", name="Portátil 7")
        db.session.add(laptop)
        db.session.flush()
        db.session.add(EquipmentLoan(equipment_id=laptop.id, user_id=ids["worker"], from_on=DAY))
        db.session.get(User, ids["worker"]).active = False
        db.session.commit()
        assert [(item.person.name, item.text) for item in people.alerts(DAY)] == [
            ("Mate", "Responde a Worker, que já não tem conta ativa"), ("Worker", "Por devolver: Portátil 7"), ("Mate", "Fim do contrato"), ("Other", "Fim do período experimental")]
    for name, shown in (("hr", True), ("reader", True), ("admin", True), ("mate", False), ("finance", False)):
        assert ("Pessoas a tratar" in login(app, name).get("/").text) == shown, name
    page = login(app, "hr").get("/equipa/prazos").text
    assert "Por devolver: Portátil 7" in page and "Contacto de emergência" in page


# ── Simultaneous changes (PostgreSQL) ──

@pytest.fixture
def concurrent(team):
    with team[0].app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    return team


def test_two_people_never_end_up_answering_to_each_other(concurrent):
    app, ids = concurrent
    first, second = login(app, "hr"), login(app, "admin")
    assert together([lambda: first.post(f"/equipa/{ids['other']}/ficha", data=record_form(manager_id=ids["finance"])),
                     lambda: second.post(f"/equipa/{ids['finance']}/ficha", data=record_form(manager_id=ids["other"]))]) == [302, 400]
    with app.app_context():
        assert StaffRecord.query.filter(StaffRecord.user_id.in_([ids["other"], ids["finance"]])).count() == 1


def test_a_record_started_twice_at_once_exists_once(concurrent):
    app, ids = concurrent
    own, people_ = login(app, "other"), login(app, "hr")
    assert together([lambda: own.post("/equipa/os-meus-dados", data={"phone": "910 000 000"}), lambda: people_.post(f"/equipa/{ids['other']}/ficha", data=record_form(job_title="Dados"))]) == [302, 409]


def test_two_lists_started_at_once_are_one(concurrent):
    app, ids = concurrent
    clients = [login(app, "hr"), login(app, "admin")]
    assert together([lambda client=client: client.post(f"/equipa/{ids['other']}/listas/entrada", data={"due_on": "2026-03-10", "steps": "Um"}) for client in clients]) == [302, 302]
    with app.app_context():
        assert StaffChecklist.query.count() == 1


def test_detail_and_recurring_pages_stay_constant_queries(team):
    from datetime import datetime, timezone
    from sqlalchemy import event
    from app.models import (Document, DocumentEdition, Equipment, EquipmentLoan, Event, EventGuest, Invoice, LeaveDocument, LeaveRequest,
                            Organisation, Payment, Project, RecurringCost, StaffStep, StoredFile, Training)

    app, ids = team
    admin = login(app, "admin")
    assert admin.get("/").status_code == 200  # Warm daily notification check.

    with app.app_context():
        org = Organisation(name="Org Detail Queries")
        eq = Equipment(kind="portatil", name="Laptop Queries")
        ev = Event(title="Team Sync", start=datetime(2026, 3, 15, 10, 0), created_by_id=ids["admin"])
        doc = Document(title="Policy Queries", edition=1, read_from=1, needs_reading=True)
        db.session.add_all([org, eq, ev, doc])
        db.session.flush()
        inv = Invoice(number="FT-Q/1", organisation_id=org.id, issued_on=date(2026, 3, 1), due_on=date(2026, 3, 30),
                      net_cents=100000, vat_rate="0", vat_cents=0, total_cents=100000, paid_cents=0)
        db.session.add(inv)
        db.session.commit()
        doc_id, eq_id, ev_id, inv_id = doc.id, eq.id, ev.id, inv.id

    def seed(prefix, count, offset):
        with app.app_context():
            doc_row = db.session.get(Document, doc_id)
            for i in range(count):
                guest_user = User(name=f"{prefix} Guest {i}", email=f"{prefix.lower()}g{i}@example.invalid", password_hash="x")
                proj = Project(name=f"{prefix} Proj {i}", status=Project.ACTIVE, lead_id=ids["admin"])
                f1 = StoredFile(name=f"{prefix}-t-{i}.pdf", content_type="application/pdf", size=5, data=b"%PDF-", uploaded_by_id=ids["admin"])
                f2 = StoredFile(name=f"{prefix}-m-{i}.pdf", content_type="application/pdf", size=5, data=b"%PDF-", uploaded_by_id=ids["admin"])
                f3 = StoredFile(name=f"{prefix}-d-{i}.pdf", content_type="application/pdf", size=5, data=b"%PDF-", uploaded_by_id=ids["admin"])
                db.session.add_all([guest_user, proj, f1, f2, f3])
                db.session.flush()
                db.session.add(DocumentEdition(document_id=doc_id, number=1 + offset + i, body=f"Edition {prefix} {i}", file_id=f3.id, published_by_id=guest_user.id))
                doc_row.edition = 1 + offset + i
                db.session.add(RecurringCost(description=f"{prefix} Cost {i}", category="software", project_id=proj.id, interval="mensal",
                                             starts_on=date(2026, 1, 1), total_cents=1000, vat_cents=0, vat_rate="0", created_by_id=ids["admin"]))
                db.session.add(Training(user_id=ids["mate"], title=f"{prefix} Cert {i}", done_on=date(2026, 1, 1), file_id=f1.id))
                cl = StaffChecklist(user_id=ids["mate"], kind=StaffChecklist.JOINING, due_on=date(2026, 3, 20), created_by_id=ids["admin"],
                                    steps=[StaffStep(title=f"Step {i}", done_at=datetime(2026, 3, 10, 12, tzinfo=timezone.utc), done_by_id=guest_user.id)])
                day = date(2026, 4, 1 + offset + i)
                lr = LeaveRequest(user_id=ids["mate"], kind=LeaveRequest.MEDICAL, start_date=day, end_date=day, status=LeaveRequest.APPROVED, working_weekdays="0,1,2,3,4")
                db.session.add_all([cl, lr])
                db.session.flush()
                db.session.add(LeaveDocument(leave_id=lr.id, file_id=f2.id))
                db.session.add(EquipmentLoan(equipment_id=eq_id, user_id=guest_user.id, from_on=date(2025, 1, 1 + offset + i), until_on=date(2025, 1, 1 + offset + i)))
                db.session.add(EventGuest(event_id=ev_id, user_id=guest_user.id))
                db.session.add(Payment(invoice_id=inv_id, kind=Payment.RECEIVED, amount_cents=100, paid_on=date(2026, 3, 2), created_by_id=ids["admin"]))
            db.session.commit()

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

    paths = ("/financas/recorrentes", f"/equipa/{ids['mate']}", f"/documentos/{doc_id}", f"/equipamento/{eq_id}", f"/calendario/evento/{ev_id}", f"/faturas/{inv_id}")
    seed("A", 2, 0)
    for path in paths:
        assert admin.get(path).status_code == 200  # Settle any unread notices for these pages before measuring.
    before = {path: measure(path) for path in paths}
    seed("B", 5, 10)
    after = {path: measure(path) for path in paths}
    assert after == before


def test_training_expiry_date_change_settles_old_notice_and_realerts_new_date(team):
    from app.models import Notification, Training

    app, ids = team
    mate, admin = login(app, "mate"), login(app, "admin")
    with app.app_context():
        first_exp, second_exp = date(2026, 3, 25), date(2026, 4, 5)
        tr = Training(user_id=ids["mate"], title="Segurança", done_on=date(2025, 3, 25), expires_on=first_exp)
        db.session.add(tr)
        db.session.commit()
        tr_id = tr.id
    assert mate.get("/").status_code == 200 and admin.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["mate"], key=f"training:{tr_id}:{first_exp}", read_at=None).count() == 1
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"certificate:{tr_id}:{first_exp}", read_at=None).count() == 1
    assert mate.post("/notificacoes/lidas").status_code == 302
    assert mate.post(f"/equipa/formacao/{tr_id}/editar", data={
        "title": "Segurança", "provider": "", "done_on": "2025-03-25", "expires_on": second_exp.isoformat(), "version": "1",
    }).status_code == 302
    with app.app_context():
        # Changing expiry date settles the old certificate notice immediately.
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"certificate:{tr_id}:{first_exp}", read_at=None).count() == 0
        db.session.get(User, ids["mate"]).notified_on = None
        db.session.commit()
    assert mate.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["mate"], key=f"training:{tr_id}:{second_exp}", read_at=None).count() == 1


def test_account_deactivation_and_reactivation_settle_obsolete_people_alerts(team):
    from app.models import Equipment, EquipmentLoan, Notification, StaffRecord, Training

    app, ids = team
    admin = login(app, "admin")
    with app.app_context():
        # Set up mate with contract/probation/certificate alerts, and worker managed by mate + laptop on mate.
        mate_rec = StaffRecord.query.filter_by(user_id=ids["mate"]).first() or StaffRecord(user_id=ids["mate"])
        mate_rec.contract, mate_rec.contract_ends_on, mate_rec.probation_ends_on = "certo", date(2026, 3, 25), date(2026, 3, 20)
        worker_rec = StaffRecord.query.filter_by(user_id=ids["worker"]).first() or StaffRecord(user_id=ids["worker"])
        worker_rec.manager_id = ids["mate"]
        db.session.add_all([mate_rec, worker_rec])
        tr = Training(user_id=ids["mate"], title="ISO", done_on=date(2025, 3, 25), expires_on=date(2026, 3, 25))
        eq = Equipment(kind="portatil", name="Portátil Mate")
        db.session.add_all([tr, eq])
        db.session.flush()
        loan = EquipmentLoan(equipment_id=eq.id, user_id=ids["mate"], from_on=date(2026, 1, 1))
        db.session.add(loan)
        db.session.commit()
        tr_id, loan_id = tr.id, loan.id
    assert admin.get("/").status_code == 200
    with app.app_context():
        for prefix in (f"contract:{ids['mate']}:", f"probation:{ids['mate']}:", f"certificate:{tr_id}:"):
            assert Notification.query.filter_by(user_id=ids["admin"], read_at=None).filter(Notification.key.startswith(prefix)).count() == 1
    # Deactivating mate settles active-only contract, probation and certificate alerts immediately.
    assert admin.post(f"/admin/utilizadores/{ids['mate']}", data={
        "name": "Mate", "email": "mate@example.invalid", "vacation_days": "22", "left_on": "2026-03-10",
    }).status_code == 302
    with app.app_context():
        for prefix in (f"contract:{ids['mate']}:", f"probation:{ids['mate']}:", f"certificate:{tr_id}:"):
            assert Notification.query.filter_by(user_id=ids["admin"], read_at=None).filter(Notification.key.startswith(prefix)).count() == 0
        # Next daily look raises inactive-only loan and inactive-manager lead alerts.
        db.session.get(User, ids["admin"]).notified_on = None
        db.session.commit()
    assert admin.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], read_at=None).filter(Notification.key.startswith(f"loan:{loan_id}:")).count() == 1
        assert Notification.query.filter_by(user_id=ids["admin"], read_at=None).filter(Notification.key.startswith(f"lead:{ids['worker']}:")).count() == 1
    # Reactivating mate settles both inactive-only loan and inactive-manager lead alerts immediately.
    assert admin.post(f"/admin/utilizadores/{ids['mate']}", data={
        "name": "Mate", "email": "mate@example.invalid", "vacation_days": "22", "active": "1",
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], read_at=None).filter(Notification.key.startswith(f"loan:{loan_id}:")).count() == 0
        assert Notification.query.filter_by(user_id=ids["admin"], read_at=None).filter(Notification.key.startswith(f"lead:{ids['worker']}:")).count() == 0


def test_edit_own_rejects_oversized_and_non_ascii_birth_day_inline(team):
    from app.utils import parse_hours

    app, _ids = team
    worker = login(app)
    for bad in ("9" * 30, "\u00b2", "\u0661\u0665"):
        res = worker.post("/equipa/os-meus-dados", data={"birth_month": "1", "birth_day": bad})
        assert res.status_code == 400
        assert "Indique o dia e o mês" in res.get_data(as_text=True)
    with pytest.raises(ValueError):
        parse_hours("\u0662:30")
    with pytest.raises(ValueError):
        parse_hours("\u0662,5")


def test_rescheduling_in_window_contract_or_probation_settles_old_notice(team):
    from app.models import Notification, StaffRecord

    app, ids = team
    admin = login(app, "admin")
    old_contract, old_probation = date(2026, 3, 25), date(2026, 3, 20)
    with app.app_context():
        rec = StaffRecord.query.filter_by(user_id=ids["mate"]).first() or StaffRecord(user_id=ids["mate"])
        rec.contract, rec.contract_ends_on, rec.probation_ends_on = "certo", old_contract, old_probation
        db.session.add(rec)
        db.session.commit()
        ver = rec.version
    assert admin.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"contract:{ids['mate']}:{old_contract}", read_at=None).count() == 1
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"probation:{ids['mate']}:{old_probation}", read_at=None).count() == 1
    assert admin.post(f"/equipa/{ids['mate']}/ficha", data={
        "contract": "certo", "contract_ends_on": "2026-04-05", "probation_ends_on": "2026-03-28", "version": str(ver),
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"contract:{ids['mate']}:{old_contract}", read_at=None).count() == 0
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"probation:{ids['mate']}:{old_probation}", read_at=None).count() == 0


def test_inactive_manager_is_plain_text_for_employee_and_linked_for_people_viewer(team):
    app, ids = team
    employee, reader = login(app, "mate"), login(app, "reader")
    with app.app_context():
        db.session.get(User, ids["worker"]).active = False
        db.session.commit()
    profile = f"/equipa/{ids['mate']}"
    manager = f"/equipa/{ids['worker']}"
    assert employee.get(manager).status_code == 404
    assert reader.get(manager).status_code == 200
    html = employee.get(profile).text
    assert "Worker" in html and f'href="{manager}"' not in html
    assert f'href="{manager}"' in reader.get(profile).text
