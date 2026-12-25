"""A copy of someone's data, and erasing it some years after they leave."""
import csv
import io
import json
import re
import zipfile
from datetime import date

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DatabaseError

from app import db
from app.models import AttendanceAudit, Expense, LeaveAudit, LeaveRequest, RecordChange, StaffRecord, StoredFile, TaskComment, TaskEntry, User, WorkSession
from app.services import personal, settings
from app.utils import today

from conftest import add_project
from test_notices import told
from test_people import team  # noqa: F401
from test_reports import account
from test_resilience import login, staff  # noqa: F401
from test_sample_data import demo, run  # noqa: F401


def tables(response):
    """The files of a copy: the lines of each table, without the header, and the names of the rest."""
    assert response.status_code == 200 and response.mimetype == "application/zip" and response.headers["Cache-Control"] == "no-store"
    pack = zipfile.ZipFile(io.BytesIO(response.data))
    names = pack.namelist()
    return {name[:-4]: list(csv.DictReader(io.StringIO(pack.read(name).decode("utf-8-sig")), delimiter=";")) for name in names if "/" not in name}, [name for name in names if "/" in name]


def leave_company(app, user_id, years=6):
    with app.app_context():
        user = db.session.get(User, user_id)
        user.active, user.left_on = False, today().replace(day=1, year=today().year - years)
        db.session.commit()


def pages(client):
    return client.get("/gestao/dados-pessoais").text


# ── What belongs to a person ──

def test_every_link_to_a_person_is_either_theirs_or_a_colleagues_part():
    """A new table that points to a person has to be added to one of the two lists."""
    links = {f"{table.name}.{column.name}" for table in db.metadata.tables.values() for column in table.columns for key in column.foreign_keys if key.column.table.name == "user"}
    own = {f"{model.__tablename__}.{column}" for _name, model, column in personal.OWN} - {"user.id"}
    assert own | personal.OTHERS == links and not own & personal.OTHERS


def test_every_column_of_a_copy_has_a_heading(staff):  # noqa: F811
    from app.models import StaffStep
    app, _ids = staff
    with app.app_context():
        for model in {model for _name, model, _column in personal.OWN} | {StaffStep, AttendanceAudit, LeaveAudit, RecordChange}:
            missing = [column.key for column in personal._columns(model) if not personal.label(model, column.key)]
            assert not missing, (model.__name__, missing)


# ── The copy ──

def test_a_copy_has_what_the_person_wrote_and_nothing_secret_or_of_others(demo):  # noqa: F811
    app, ids = demo
    assert run(app).exit_code == 0
    with app.app_context():
        person = User.query.filter_by(name="Rui Tavares").one()
        person.password_hash = db.session.get(User, ids["worker"]).password_hash
        user_id, email, secrets = person.id, person.email, (person.password_hash, person.session_token)
        hours, absences, claims = (model.query.filter(getattr(model, column) == user_id).count() for model, column in ((WorkSession, "user_id"), (LeaveRequest, "user_id"), (Expense, "person_id")))
        db.session.commit()
    client = app.test_client()
    client.post("/login", data={"email": email, "password": "synthetic-password-12345"})
    response = client.get("/perfil/copia")
    found, files = tables(response)
    assert found["conta"][0]["Email"] == email and len(found["conta"]) == 1
    assert (len(found["picagens"]), len(found["ausencias"]), len(found["despesas"])) == (hours, absences, claims) and hours and claims
    whole = json.dumps(found, ensure_ascii=False)
    assert not any(secret in whole for secret in secrets) and "token" not in whole and all(row["Pessoa"] == "Rui Tavares" for row in found["picagens"])
    assert all(re.match(r"[^/]+/[^/]+/\d+-", name) for name in files)

    client.set_cookie("bs_language", "en")
    english, _files = tables(client.get("/perfil/copia"))
    assert english["account"][0]["Email"] == email and len(english) == len(found) and "clock-ins" not in found


def test_a_longer_copy_does_not_ask_the_database_for_the_same_names_again(staff):  # noqa: F811
    app, ids = staff
    client = login(app)
    with app.app_context():
        project_id, engine = add_project("Portal").id, db.engine
        db.session.commit()

    def queries_with(more):
        with app.app_context():
            db.session.add_all(TaskEntry(user_id=ids["worker"], date=date(2026, 3, 2), project_id=project_id, title="Trabalho", hours=1) for _ in range(more))
            db.session.commit()
        seen = []
        listener = lambda *args: seen.append(args[2])  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        found = tables(client.get("/perfil/copia"))[0]["registo-de-trabalho"]
        event.remove(engine, "before_cursor_execute", listener)
        assert {row["Projeto"] for row in found} == {"Portal"}
        return len(found), len(seen)

    client.get("/perfil/copia")  # The first request also does things that happen once.
    (few, before), (many, after) = queries_with(2), queries_with(30)
    assert (few, many) == (2, 32) and before == after


def test_the_copy_of_a_person_hides_the_leaving_checklist_that_people_prepare(team):  # noqa: F811
    app, ids = team
    hr = login(app, "hr")
    assert hr.post(f"/equipa/{ids['mate']}/listas/saida", data={"due_on": "2026-03-20", "steps": "Devolver o portátil"}).status_code == 302
    own, _files = tables(login(app, "mate").get("/perfil/copia"))
    company, _files = tables(login(app, "admin").get(f"/gestao/dados-pessoais/copia?pessoa={ids['mate']}"))
    assert "Devolver" not in json.dumps(own, ensure_ascii=False) and "listas" not in own
    assert company["passos-das-listas"][0]["Título"] == "Devolver o portátil"


def test_copies_of_others_are_only_for_administrators(team):  # noqa: F811
    app, ids = team
    for name in ("worker", "hr"):
        client = login(app, name)
        assert client.get(f"/gestao/dados-pessoais/copia?pessoa={ids['mate']}").status_code == 403
        assert client.post(f"/gestao/dados-pessoais/{ids['mate']}/anonimizar", data={"email": "mate@example.invalid"}).status_code == 403
    admin = login(app, "admin")
    assert admin.get("/gestao/dados-pessoais/copia?pessoa=999").status_code == admin.get("/gestao/dados-pessoais/copia").status_code == 404


def test_a_text_that_looks_like_a_formula_stays_text(staff):  # noqa: F811
    app, _ids = staff
    client = login(app)
    client.post("/perfil", data={"action": "profile", "name": "=1+1", "color": "#112233"})
    assert tables(client.get("/perfil/copia"))[0]["conta"][0]["Nome"] == "'=1+1"


# ── When someone leaves ──

def test_the_last_day_is_kept_with_the_account_and_decides_how_long_data_stays(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    address = f"/admin/utilizadores/{ids['mate']}"
    for bad in ("2026-02-30", "x", "1000-01-01"):
        assert admin.post(address, data=account(active="", left_on=bad)).status_code == 400
    assert admin.post(address, data=account(active="", left_on="2026-02-28")).status_code == 302
    page = pages(admin)
    assert "Saiu em 28/02/2026" in page and "a guardar até 28/02/2031" in page and "Apagar os dados pessoais" not in page
    assert admin.get(f"/gestao/dados-pessoais/{ids['mate']}/anonimizar").status_code == 409
    assert admin.post(address, data=account(active="1")).status_code == 302
    with app.app_context():
        assert db.session.get(User, ids["mate"]).left_on is None
    assert admin.post(address, data=account(active="")).status_code == 302  # Without a date it is today.
    assert "Saiu em 10/03/2026" in pages(admin)


def test_someone_without_a_last_day_is_never_erased(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        db.session.get(User, ids["mate"]).active = False
        db.session.commit()
    admin = login(app, "admin")
    assert "Falta o último dia na empresa." in pages(admin)
    assert admin.post(f"/gestao/dados-pessoais/{ids['mate']}/anonimizar", data={"email": "mate@example.invalid"}).status_code == 409


def test_the_years_to_keep_data_can_change_and_administrators_are_told_when_they_end(team, monkeypatch):  # noqa: F811
    app, ids = team
    with app.app_context():
        user = db.session.get(User, ids["mate"])
        user.active, user.left_on = False, date(2023, 3, 9)
        db.session.commit()
    admin = login(app, "admin")
    admin.get("/")
    assert not [kind for kind, words in told(app, ids["admin"]) if "dados pessoais" in words]
    with app.app_context():
        settings.put(settings.RETENTION_YEARS, 3)
        db.session.commit()
    monkeypatch.setattr("app.routes.notices.today", lambda: date(2026, 3, 11))
    admin.get("/")
    assert [words for _kind, words in told(app, ids["admin"]) if "dados pessoais" in words] == ["Os dados pessoais de Mate já podem ser apagados."]
    assert not [words for _kind, words in told(app, ids["hr"]) if "dados pessoais" in words]
    address = f"/gestao/dados-pessoais/{ids['mate']}/anonimizar"
    for typed in ("", "other@example.invalid"):
        assert admin.post(address, data={"email": typed}).status_code == 400
    assert admin.post(address, data={"email": " MATE@example.invalid "}).status_code == 302
    assert not [words for _kind, words in told(app, ids["admin"], unread=False) if "dados pessoais" in words]
    assert admin.get(address).status_code == admin.post(address, data={"email": f"pessoa-{ids['mate']}@anonimo.invalid"}).status_code == 404


def everything():
    """Every value of every table as text."""
    for table in db.metadata.sorted_tables:
        for row in db.session.execute(table.select()).mappings():
            for name, value in row.items():
                if isinstance(value, bytes):
                    value = value.decode("latin-1")
                yield table.name, name, row.get("id"), json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)


def test_nothing_says_who_an_anonymised_person_was_and_the_totals_stay(demo):  # noqa: F811
    app, ids = demo
    assert run(app).exit_code == 0
    with app.app_context():
        person = User.query.filter_by(name="Rui Tavares").one()
        user_id, name, email = person.id, person.name, person.email
        record = person.record or StaffRecord(user_id=user_id)
        record.phone, record.emergency_name, record.emergency_phone = "911 222 333", "Contacto Sintético", "933 444 555"
        db.session.add(record)
        absence = LeaveRequest.query.filter_by(user_id=user_id).first()
        absence.reason = "Motivo muito privado"
        comment = TaskComment.query.first()
        comment.body = f"Olá @{name}, e @{name}zinho não é ninguém."
        db.session.commit()
        hours = [(item.id, item.start, item.end) for item in WorkSession.query.filter_by(user_id=user_id).order_by(WorkSession.id)]
        spent = [(item.id, item.total_cents, item.file_id) for item in Expense.query.filter_by(person_id=user_id).order_by(Expense.id)]
        others = {item.id: (item.name, item.email) for item in User.query.filter(User.id != user_id)}
        audits = AttendanceAudit.query.count(), LeaveAudit.query.count()
        comment_id, files = comment.id, StoredFile.query.count()
    leave_company(app, user_id)

    admin = login(app, "admin")
    assert "Apagar os dados pessoais" in pages(admin)
    page = admin.get(f"/gestao/dados-pessoais/{user_id}/anonimizar").text
    assert email in page
    assert admin.post(f"/gestao/dados-pessoais/{user_id}/anonimizar", data={"email": email}).status_code == 302

    with app.app_context():
        # The colleague's sentence about somebody else is not touched.
        assert db.session.get(TaskComment, comment_id).body == f"Olá @Pessoa {user_id}, e @{name}zinho não é ninguém."
        db.session.delete(db.session.get(TaskComment, comment_id))
        db.session.flush()
        private = (name, email, "911 222 333", "Contacto Sintético", "933 444 555", "Motivo muito privado")
        left = [(table, column, number, value[:120]) for table, column, number, value in everything() if any(word in value for word in private)]
        assert not left, left
        db.session.rollback()
        assert [(item.id, item.start, item.end) for item in WorkSession.query.filter_by(user_id=user_id).order_by(WorkSession.id)] == hours
        assert [(item.id, item.total_cents, item.file_id) for item in Expense.query.filter_by(person_id=user_id).order_by(Expense.id)] == spent
        assert {item.id: (item.name, item.email) for item in User.query.filter(User.id != user_id)} == others
        assert (AttendanceAudit.query.count(), LeaveAudit.query.count()) == audits and StoredFile.query.count() <= files
        person = db.session.get(User, user_id)
        assert person.name == f"Pessoa {user_id}" and not person.active and not person.has_password and person.anonymised_at and person.record is None

    # The rest of the app goes on, and the account cannot be opened or used again.
    for path in ("/gestao/semana", "/gestao/historico", "/picagens/equipa", "/despesas/empresa", "/projetos/carga", "/ferias/", "/equipa/", "/admin/utilizadores", "/calendario/", "/gestao/dados-pessoais", "/a-fazer/"):
        assert admin.get(path).status_code == 200, path
    assert f'href="/admin/utilizadores/{user_id}"' not in admin.get("/gestao/historico?grupo=contas").text and f'href="/admin/utilizadores/{user_id}"' not in admin.get("/admin/utilizadores").text
    assert admin.get(f"/admin/utilizadores/{user_id}").status_code == 404 and admin.post(f"/admin/utilizadores/{user_id}/ligacao").status_code == 409
    assert "Dados apagados em" in pages(admin)


# ── The histories that never change ──

@pytest.fixture
def audited(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    assert admin.post("/picagens/nova", data={"user_id": ids["mate"], "start": "2026-03-09T09:00", "end": "2026-03-09T17:00", "note": "Nota privada", "reason": "Esqueceu-se"}).status_code == 302
    mate = login(app, "mate")
    assert mate.post("/ferias/pedir", data={"kind": "outro", "start_date": "2026-03-12", "end_date": "2026-03-12", "reason": "Razão privada"}).status_code == 302
    with app.app_context():
        assert AttendanceAudit.query.count() == 1 and LeaveAudit.query.count() == 1
    return app, ids


def change(statement, **values):
    """Whether the database lets this through. Nothing is kept."""
    try:
        db.session.execute(text(statement), values)
        db.session.flush()
        return True
    except DatabaseError:
        return False
    finally:
        db.session.rollback()


def test_the_database_lets_audits_lose_only_their_texts_and_only_for_an_anonymised_person(audited):
    app, ids = audited
    with app.app_context():
        audit = db.session.get(AttendanceAudit, 1)
        blank = json.dumps({**audit.after, "note": ""})
        other_time = json.dumps({**audit.after, "note": "", "start": "2026-01-01T09:00:00+00:00"})
        erase = "UPDATE attendance_audit SET reason = '', after = :after"
        assert not change(erase, after=blank)  # Mate still works here.
        for query in ("UPDATE attendance_audit SET actor_id = NULL", "DELETE FROM attendance_audit", "UPDATE leave_audit SET actor_id = NULL", "DELETE FROM leave_audit"):
            assert not change(query), query
        db.session.execute(text('UPDATE "user" SET anonymised_at = CURRENT_TIMESTAMP WHERE id = :id'), {"id": ids["mate"]})
        db.session.commit()
        assert change(erase, after=blank)
        assert not change(erase, after=other_time)
        assert not change(erase.replace("''", "'Outra razão'"), after=blank)
        for query in ("UPDATE attendance_audit SET reason = '', action = 'void', after = :after", "UPDATE attendance_audit SET reason = '', actor_id = NULL, after = :after"):
            assert not change(query, after=blank), query
        assert not change("UPDATE attendance_audit SET reason = ''")  # The note is still there.
        for table in ("attendance_audit", "leave_audit"):
            assert not change(f"DELETE FROM {table}")
        after = {**db.session.get(LeaveAudit, 1).after}
        assert after["reason"] == "Razão privada"
        assert change("UPDATE leave_audit SET after = :after", after=json.dumps({**after, "reason": ""}))
        assert not change("UPDATE leave_audit SET after = :after", after=json.dumps({**after, "reason": "", "status": "aprovado"}))


def test_two_administrators_erasing_someone_at_once_do_it_once(team, monkeypatch):  # noqa: F811
    from test_todo import together

    app, ids = team
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
        user = db.session.get(User, ids["mate"])
        user.active, user.left_on = False, date(2020, 3, 9)
        db.session.commit()
    clients = [login(app, "admin") for _ in range(3)]
    statuses = together([lambda client=client: client.post(f"/gestao/dados-pessoais/{ids['mate']}/anonimizar", data={"email": "mate@example.invalid"}) for client in clients])
    assert statuses == [302, 404, 404]
    with app.app_context():
        assert RecordChange.query.filter_by(action="anonimizou").count() == 1


def test_copy_deduplicates_shared_document_files_and_anonymisation_scrubs_history_and_blocks_writes(team):  # noqa: F811
    import warnings
    app, ids = team
    hr, mate, admin = login(app, "hr"), login(app, "mate"), login(app, "admin")
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
    # Upload a personal document, then edit its body without replacing the file (edition 2 reuses edition 1's file).
    assert hr.post("/documentos/novo", data={"title": "Contrato Mate Secreto", "user_id": ids["mate"], "body": "Primeira versão", "file": (io.BytesIO(pdf), "contrato-mate-secreto.pdf")}).status_code == 302
    with app.app_context():
        from app.models import Document
        doc_id = Document.query.filter_by(user_id=ids["mate"]).one().id
    assert hr.post(f"/documentos/{doc_id}/editar", data={"title": "Contrato Mate Secreto", "body": "Segunda versão", "version": 1}).status_code == 302
    # Record phone and training through the web forms so RecordChange entries are written.
    assert mate.post("/equipa/os-meus-dados", data={"phone": "966 777 888", "version": 1}).status_code == 302
    assert mate.post(f"/equipa/{ids['mate']}/formacao/nova", data={"title": "Certificado Secreto Mate", "provider": "Entidade Privada", "done_on": "2026-03-01",
                                                                    "file": (io.BytesIO(pdf), "certificado-mate.pdf")}).status_code == 302
    # Exporting the personal copy must not emit duplicate ZIP member warnings or duplicate entries.
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        response = mate.get("/perfil/copia")
    assert not [w for w in caught if issubclass(w.category, UserWarning) and "Duplicate name" in str(w.message)]
    pack = zipfile.ZipFile(io.BytesIO(response.data))
    assert len(pack.namelist()) == len(set(pack.namelist()))
    # Anonymise Mate and confirm phone, document title/filename, and training title/filename are gone from every table.
    leave_company(app, ids["mate"])
    assert admin.post(f"/gestao/dados-pessoais/{ids['mate']}/anonimizar", data={"email": "mate@example.invalid"}).status_code == 302
    with app.app_context():
        private = ("966 777 888", "Contrato Mate Secreto", "contrato-mate-secreto.pdf", "Certificado Secreto Mate", "Entidade Privada", "certificado-mate.pdf")
        left = [(table, column, number, value[:120]) for table, column, number, value in everything() if any(word in value for word in private)]
        assert not left, left
    # People editors cannot write new personal records onto an anonymised user.
    assert hr.get(f"/equipa/{ids['mate']}/ficha").status_code == 404
    assert hr.post(f"/equipa/{ids['mate']}/ficha", data={"phone": "911 000 000"}).status_code == 404
    assert hr.get(f"/equipa/{ids['mate']}/formacao/nova").status_code == 404
    assert hr.get(f"/equipa/{ids['mate']}/listas/entrada").status_code == 404
    # Administrators also cannot write new leave, medical proofs, attendance or work-log entries onto an anonymised account.
    assert admin.post("/ferias/pedir", data={"user_id": ids["mate"], "kind": "falta", "start_date": "2026-03-10"}).status_code == 404
    assert admin.post("/ferias/prever", data={"user_id": ids["mate"], "kind": "falta", "start_date": "2026-03-10"}).status_code == 404
    with app.app_context():
        med = LeaveRequest(user_id=ids["mate"], kind=LeaveRequest.MEDICAL, start_date=date(2025, 1, 10), end_date=date(2025, 1, 10), status=LeaveRequest.APPROVED, working_weekdays="0,1,2,3,4")
        old_entry = TaskEntry(user_id=ids["mate"], date=date(2025, 1, 10), title="Antigo", hours=1)
        db.session.add_all([med, old_entry])
        db.session.commit()
        med_id, old_entry_id = med.id, old_entry.id
    assert admin.post(f"/ferias/{med_id}/comprovativos", data={"file": (io.BytesIO(b"%PDF-1.4\n"), "baixa.pdf")}, content_type="multipart/form-data").status_code == 404
    assert admin.post("/picagens/nova", data={"user_id": ids["mate"], "start": "2026-03-09T09:00", "end": "2026-03-09T17:00", "reason": "Teste"}).status_code == 404
    assert f"Pessoa {ids['mate']}" not in admin.get("/picagens/nova").get_data(as_text=True)
    assert admin.post("/tarefas/nova", data={"user_id": ids["mate"], "date": "2026-03-09", "title": "Trabalho", "hours": "1"}).status_code == 400
    assert f"Pessoa {ids['mate']}" not in admin.get("/tarefas/nova").get_data(as_text=True)
    assert admin.get(f"/tarefas/{old_entry_id}/editar").status_code == 404
    assert admin.post(f"/tarefas/{old_entry_id}/editar", data={"user_id": ids["admin"], "date": "2025-01-10", "title": "Reatribuir", "hours": "1"}).status_code == 404
    assert admin.post(f"/tarefas/semana?user={ids['mate']}&semana=2026-03-09", data={"title": ["Trabalho"], "project_id": [""], "d0": ["1"]}).status_code == 404
    # Operator recovery CLI commands also refuse to reactivate or set credentials on an anonymised account.
    runner, placeholder = app.test_cli_runner(), f"pessoa-{ids['mate']}@anonimo.invalid"
    assert runner.invoke(args=["reset-password", "--email", placeholder, "--password", "synthetic-password-123"]).exit_code == 1
    assert runner.invoke(args=["reset-two-step", "--email", placeholder]).exit_code == 1
    assert runner.invoke(args=["create-admin", "--name", "Anon", "--email", placeholder, "--password", "synthetic-password-123"]).exit_code == 1


def test_far_future_left_on_does_not_overflow_retention(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        user = db.session.get(User, ids["mate"])
        user.active, user.left_on = False, date(9998, 6, 1)
        db.session.commit()
        assert personal.kept_until(user) == date.max
    admin = login(app, "admin")
    assert admin.get("/gestao/dados-pessoais").status_code == 200
    assert admin.get("/").status_code == 200


def test_own_data_copy_redacts_inaccessible_organisations_grants_and_tasks(team):  # noqa: F811
    from datetime import datetime, timezone
    from app.models import Event, Grant, GrantLine, Organisation, Project, Task, Timer

    app, ids = team
    with app.app_context():
        org = Organisation(name="Hospital Confidencial", kind="cliente")
        grant = Grant(name="Bolsa Privada", funder="FCT", starts_on=date(2026, 1, 1), ends_on=date(2026, 12, 31))
        db.session.add_all([org, grant])
        db.session.flush()
        line = GrantLine(grant_id=grant.id, name="Rubrica Reservada", amount_cents=50000)
        project = Project(name="Projeto Interno", status=Project.ACTIVE, lead_id=ids["worker"], members=[db.session.get(User, ids["worker"])])
        db.session.add_all([line, project])
        db.session.flush()
        task = Task(project_id=project.id, title="Tarefa Confidencial Renomeada", status=Task.DONE, done_at=datetime(2026, 3, 9, 12, tzinfo=timezone.utc), created_by_id=ids["worker"], assignee_id=ids["mate"])
        db.session.add(task)
        db.session.flush()
        db.session.add_all([
            Event(title="Reunião clínica", start=datetime(2026, 3, 10, 10, tzinfo=timezone.utc), end=datetime(2026, 3, 10, 11, tzinfo=timezone.utc),
                  created_by_id=ids["mate"], organisation_id=org.id),
            Expense(kind=Expense.CLAIM, person_id=ids["mate"], description="Comboio", category="viagens", spent_on=date(2026, 3, 9),
                    total_cents=2500, vat_rate="23", vat_cents=467, status=Expense.APPROVED, grant_line_id=line.id),
            TaskEntry(user_id=ids["mate"], date=date(2026, 3, 9), project_id=project.id, task_id=task.id, title="Trabalho original", hours=1),
            Timer(user_id=ids["mate"], task_id=task.id),
        ])
        db.session.commit()
    own, _files = tables(login(app, "mate").get("/perfil/copia"))
    own_dump = json.dumps(own, ensure_ascii=False)
    assert "Hospital Confidencial" not in own_dump
    assert "Rubrica Reservada" not in own_dump
    assert "Tarefa Confidencial Renomeada" not in own_dump
    assert "tarefas" not in own and own["registo-de-trabalho"][0]["Título"] == "Trabalho original"
    company, _files = tables(login(app, "admin").get(f"/gestao/dados-pessoais/copia?pessoa={ids['mate']}"))
    company_dump = json.dumps(company, ensure_ascii=False)
    assert "Hospital Confidencial" in company_dump and "Rubrica Reservada" in company_dump and "Tarefa Confidencial Renomeada" in company_dump


def test_anonymisation_scrubs_case_accent_and_first_name_task_mentions(team):  # noqa: F811
    from app.models import Project, Task, TaskComment, TaskMention
    from app.services import personal as personal_service

    app, ids = team
    with app.app_context():
        mate = db.session.get(User, ids["mate"])
        mate.name = "João Silva"
        mate.active, mate.left_on = False, date(2020, 1, 1)
        worker = db.session.get(User, ids["worker"])
        project = Project(name="Projeto Menções", status=Project.ACTIVE, lead_id=worker.id, members=[worker, mate])
        db.session.add(project)
        db.session.flush()
        task = Task(project_id=project.id, title="Rever", created_by_id=worker.id, assignee_id=worker.id)
        db.session.add(task)
        db.session.flush()
        c_full = TaskComment(task_id=task.id, author_id=worker.id, body="Ver @joao silva e @JOÃO SILVA amanhã.")
        c_first = TaskComment(task_id=task.id, author_id=worker.id, body="Olha @joao, podes confirmar?", mentions=[TaskMention(user_id=mate.id)])
        c_other = TaskComment(task_id=task.id, author_id=worker.id, body="Outro @joao não ligado fica.")
        db.session.add_all([c_full, c_first, c_other])
        db.session.commit()
        c_ids = (c_full.id, c_first.id, c_other.id)
        personal_service.anonymise(mate)
        db.session.commit()
        placeholder = f"@Pessoa {ids['mate']}"
        assert db.session.get(TaskComment, c_ids[0]).body == f"Ver {placeholder} e {placeholder} amanhã."
        assert db.session.get(TaskComment, c_ids[1]).body == f"Olha {placeholder}, podes confirmar?"
        assert db.session.get(TaskComment, c_ids[2]).body == "Outro @joao não ligado fica."


def test_anonymised_records_cannot_be_voided_deleted_or_reviewed(team):  # noqa: F811
    from datetime import datetime, timezone
    from app.models import AttendanceRequest, WorkSession
    from app.services import attendance_requests as proposals, leave as leave_service, weekly

    app, ids = team
    admin = login(app, "admin")
    with app.app_context():
        session = WorkSession(user_id=ids["mate"], start=datetime(2025, 1, 10, 9, tzinfo=timezone.utc), end=datetime(2025, 1, 10, 17, tzinfo=timezone.utc))
        req = AttendanceRequest(user_id=ids["mate"], start=datetime(2025, 1, 11, 9, tzinfo=timezone.utc), end=datetime(2025, 1, 11, 17, tzinfo=timezone.utc), reason="Falta")
        lv = LeaveRequest(user_id=ids["mate"], kind="ferias", start_date=date(2025, 2, 10), end_date=date(2025, 2, 10), status=LeaveRequest.PENDING, working_weekdays="0,1,2,3,4")
        entry = TaskEntry(user_id=ids["mate"], date=date(2025, 1, 10), title="Retido", hours=2)
        db.session.add_all([session, req, lv, entry])
        db.session.commit()
        session_id, req_id, lv_id, entry_id = session.id, req.id, lv.id, entry.id
    leave_company(app, ids["mate"])
    assert admin.post(f"/gestao/dados-pessoais/{ids['mate']}/anonimizar", data={"email": "mate@example.invalid"}).status_code == 302
    assert admin.get(f"/picagens/{session_id}/apagar").status_code == 404
    assert admin.post(f"/picagens/{session_id}/apagar", data={"version": "1", "reason": "Tentar"}).status_code == 404
    assert admin.post(f"/picagens/pedidos/{req_id}/rever", data={"decision": "rejeitar", "review_note": "Nota", "version": "1"}).status_code == 404
    assert admin.post(f"/ferias/{lv_id}/rever", data={"decision": "rejeitar", "review_note": "Nota", "version": "1"}).status_code == 404
    assert admin.post(f"/ferias/{lv_id}/cancelar", data={"review_note": "Nota", "version": "1"}).status_code == 404
    assert admin.post(f"/tarefas/{entry_id}/apagar").status_code == 404
    with app.app_context():
        admin_user = db.session.get(User, ids["admin"])
        assert db.session.get(WorkSession, session_id).voided_at is None
        assert db.session.get(TaskEntry, entry_id) is not None
        assert leave_service.waiting(admin_user) == []
        assert proposals.waiting(admin_user) == []
        report = weekly.report(date(2026, 3, 9), admin_user, date(2026, 3, 10))
        assert report.now.leave == 0 and report.now.corrections == 0


def test_create_admin_cli_validates_email_and_settles_retention_on_reactivation(team):  # noqa: F811
    from app.models import Notification

    app, ids = team
    runner = app.test_cli_runner()
    for bad in ("sem-dominio@localhost", "a@example.invalid,b@example.invalid", "a@example.invalid;b@example.invalid"):
        assert runner.invoke(args=["create-admin", "--name", "Bad", "--email", bad, "--password", "synthetic-password-123"]).exit_code == 1
    leave_company(app, ids["mate"])
    admin = login(app, "admin")
    assert admin.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"retention:{ids['mate']}", read_at=None).count() == 1
    assert runner.invoke(args=["create-admin", "--name", "Mate", "--email", "mate@example.invalid", "--password", "synthetic-password-123"]).exit_code == 0
    with app.app_context():
        user = db.session.get(User, ids["mate"])
        assert user.active and user.is_admin and user.left_on is None
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"retention:{ids['mate']}", read_at=None).count() == 0


def test_anonymised_person_views_omit_dead_mutation_links_and_block_edit_gets(team):  # noqa: F811
    from datetime import datetime, timezone

    app, ids = team
    admin = login(app, "admin")
    with app.app_context():
        closed_session = WorkSession(user_id=ids["mate"], start=datetime(2025, 1, 10, 9, tzinfo=timezone.utc),
                                     end=datetime(2025, 1, 10, 17, tzinfo=timezone.utc))
        open_session = WorkSession(user_id=ids["mate"], start=datetime(2025, 1, 11, 9, tzinfo=timezone.utc))
        lv = LeaveRequest(user_id=ids["mate"], kind=LeaveRequest.MEDICAL, start_date=date(2025, 2, 10),
                          end_date=date(2025, 2, 10), status=LeaveRequest.APPROVED, working_weekdays="0,1,2,3,4")
        entry = TaskEntry(user_id=ids["mate"], date=date(2025, 1, 10), title="Retido", hours=2)
        db.session.add_all([closed_session, open_session, lv, entry])
        db.session.commit()
        session_id, open_id, lv_id, entry_id = closed_session.id, open_session.id, lv.id, entry.id

    leave_company(app, ids["mate"])
    assert admin.post(f"/gestao/dados-pessoais/{ids['mate']}/anonimizar", data={"email": "mate@example.invalid"}).status_code == 302

    # Edit/week GET endpoints refuse anonymised accounts consistently with POST.
    assert admin.get(f"/picagens/{session_id}/editar").status_code == 404
    assert admin.get(f"/tarefas/semana?user={ids['mate']}").status_code == 404

    def history_page(path):
        response = admin.get(path)
        assert response.status_code == 200
        return response.text

    people_html = history_page(f"/equipa/{ids['mate']}")
    assert f"mailto:pessoa-{ids['mate']}@anonimo.invalid" not in people_html
    for dead in (f"/equipa/{ids['mate']}/ficha", f"/equipa/{ids['mate']}/listas/", f"/admin/utilizadores/{ids['mate']}",
                 f"/equipa/{ids['mate']}/formacao/nova", f"/documentos/novo?pessoa={ids['mate']}"):
        assert dead not in people_html

    users_html = history_page("/admin/utilizadores")
    assert f"/picagens/{open_id}/editar" not in users_html

    att_html = history_page(f"/picagens/?mes=2025-01&user={ids['mate']}")
    assert f"/picagens/{session_id}/historico" in att_html
    assert f"/picagens/{session_id}/editar" not in att_html
    assert f"/picagens/{session_id}/apagar" not in att_html
    assert f"/picagens/nova?user={ids['mate']}" not in att_html

    tasks_html = history_page(f"/tarefas/?mes=2025-01&user={ids['mate']}")
    assert "Retido" in tasks_html
    assert f"/tarefas/{entry_id}/editar" not in tasks_html
    assert f"/tarefas/{entry_id}/apagar" not in tasks_html

    leave_html = history_page(f"/ferias/?ano=2025&user={ids['mate']}")
    assert f"/ferias/{lv_id}/historico" in leave_html
    assert 'id="leave-request"' not in leave_html
    assert f"/ferias/{lv_id}/cancelar" not in leave_html

    leave_hist_html = history_page(f"/ferias/{lv_id}/historico")
    assert f"/ferias/{lv_id}/comprovativos" not in leave_hist_html


def test_personal_copy_preserves_audit_references_without_looking_up_each_record(audited):
    app, ids = audited
    admin, mate = login(app, "admin"), login(app, "mate")
    with app.app_context():
        engine = db.engine

    def queries_for_copy():
        seen = []

        def observe(*_args):
            seen.append(1)

        event.listen(engine, "before_cursor_execute", observe)
        try:
            rows, _ = tables(mate.get("/perfil/copia"))
        finally:
            event.remove(engine, "before_cursor_execute", observe)
        for history, column, records in (("historico-das-picagens", "Picagem", "picagens"), ("historico-das-ausencias", "Ausência", "ausencias")):
            assert [row[column] for row in rows[history]] == [row["Número"] for row in rows[records]]
        return len(rows["picagens"]), len(rows["ausencias"]), len(seen)

    mate.get("/perfil/copia")
    before = queries_for_copy()
    for day in ("16", "17", "18"):
        assert admin.post("/picagens/nova", data={"user_id": ids["mate"], "start": f"2026-03-{day}T09:00", "end": f"2026-03-{day}T17:00", "reason": "Teste"}).status_code == 302
        assert mate.post("/ferias/pedir", data={"kind": "outro", "start_date": f"2026-03-{day}", "end_date": f"2026-03-{day}", "reason": "Teste"}).status_code == 302
    assert before[:2] == (1, 1)
    assert queries_for_copy() == (4, 4, before[2])


def test_anonymisation_warns_about_open_shift_and_limits_of_name_search(team):  # noqa: F811
    from datetime import datetime, timezone

    app, ids = team
    admin = login(app, "admin")
    person = ids["mate"]
    leave_company(app, person)
    address = f"/gestao/dados-pessoais/{person}/anonimizar"
    assert "Reveja a cópia antes de a entregar." in pages(admin)
    assert "Corrigir picagem" not in admin.get(address).text
    with app.app_context():
        shift = WorkSession(user_id=person, start=datetime(2020, 3, 1, 9, tzinfo=timezone.utc))
        db.session.add(shift)
        db.session.commit()
        edit = f"/picagens/{shift.id}/editar"
    preview = admin.get(address)
    assert preview.status_code == 200 and f'href="{edit}"' in preview.text
    assert "menções" in preview.text and "A pesquisa não abrange" in preview.text
    assert admin.get(edit).status_code == 200
    admin.set_cookie("bs_language", "en")
    refused = admin.post(address, data={"email": "incorrect@example.invalid"})
    assert refused.status_code == 400 and f'href="{edit}"' in refused.text
    assert "Review the copy before sharing it." in pages(admin)
    assert "clock-out" in refused.text and "Search does not cover" in refused.text


def test_anonymisation_distinguishes_comma_separated_names_in_project_history_and_notices(team):  # noqa: F811
    from app import history
    from app.models import Notification
    from app.services import notices, projects

    app, ids = team
    with app.app_context():
        mate, other, worker = (db.session.get(User, ids[name]) for name in ("mate", "other", "worker"))
        mate.name, other.name = "Évora, Ana", "Évora, Anabela"
        project = add_project("Arquivo", worker)
        changes, _ = projects.set_members(project, [worker, mate, other])
        history.record("alterou", project, changes, actor_id=worker.id)
        notices.tell([worker], Notification.TASK, "task:0", "{name} deu-lhe uma tarefa: {title}", "todo.show",
                     {"task_id": 0}, name="Évora, Ana Maria", title="Rever com Évora, Anabela")
        for person in (mate, other):
            notices.tell([worker], Notification.TASK, f"task:{person.id}", "{name} deu-lhe uma tarefa: {title}", "todo.show",
                         {"task_id": person.id}, name=person.name, title="Rever")
        db.session.commit()
        project_id = project.id
    leave_company(app, ids["mate"])
    admin = login(app, "admin")
    assert admin.post(f"/gestao/dados-pessoais/{ids['mate']}/anonimizar", data={"email": "mate@example.invalid"}).status_code == 302
    assert told(app, ids["worker"], unread=False) == [
        ("tarefa", "Évora, Ana Maria deu-lhe uma tarefa: Rever com Évora, Anabela"),
        ("tarefa", "Évora, Anabela deu-lhe uma tarefa: Rever"),
    ]
    with app.app_context():
        change = RecordChange.query.filter_by(kind="project", record_id=project_id).one()
        assert change.changes["members"] == ["Worker", f"Worker, Pessoa {ids['mate']}, Évora, Anabela"]
