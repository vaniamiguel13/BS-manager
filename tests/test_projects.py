"""Projects: who opens them, their plan, templates, milestones, results and workload."""
import re
import threading
from datetime import date, datetime, timezone

import pytest
from flask_migrate import upgrade
from sqlalchemy import text

from app import create_app, db
from app.models import (AreaAccess, Budget, ChecklistItem, Expense, LeaveRequest, Milestone, Organisation, Project, Task, TaskEntry, User)
from app.services import projects

from conftest import add_project
from test_customers import version
from test_resilience import login, staff  # noqa: F401

DAY = date(2026, 3, 10)  # A Tuesday.


@pytest.fixture
def work(staff, monkeypatch):  # noqa: F811
    """It is 10 March 2026. worker leads Portal, mate works on it, other does not. finance sees money and seller sees customers."""
    app, ids = staff
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 10, 12))
    with app.app_context():
        secret = db.session.get(User, ids["other"]).password_hash
        for name, areas in (("mate", ()), ("finance", ("financas",)), ("seller", ("comercial",))):
            user = User(name=name, email=f"{name}@example.invalid", password_hash=secret, areas=[AreaAccess(area=area, level="editar") for area in areas])
            db.session.add(user)
            db.session.flush()
            ids[name] = user.id
        ids["portal"] = add_project("Portal", ids["worker"], ids["mate"], lead_id=ids["worker"], value_cents=100000).id
        db.session.commit()
    return app, ids


def project_form(*members, **values):
    return {"name": "Novo", "status": "ativo", "lead_id": "", "starts_on": "", "ends_on": "", "budget_hours": "", "description": "", "members": [str(item) for item in members], **values}


def create(client, *members, **values):
    response = client.post("/projetos/novo", data=project_form(*members, **values))
    assert response.status_code == 302, response.text
    return int(response.location.split("/")[-1])


def words(page):
    return " ".join(re.sub(r"<[^>]+>", " ", page).split())


# ── Access ──

def test_only_members_and_administrators_open_a_project(work):
    app, ids = work
    address = f"/projetos/{ids['portal']}"
    with app.app_context():
        db.session.add(Milestone(project_id=ids["portal"], title="Entrega secreta", due_on=date(2026, 3, 20)))
        db.session.commit()
    for name, status in (("worker", 200), ("mate", 200), ("admin", 200), ("other", 403), ("finance", 403), ("seller", 403)):
        client = login(app, name)
        assert client.get(address).status_code == status, name
        seen = status == 200
        assert ("Portal" in client.get("/projetos/").text) == seen, name
        assert ("Portal" in client.get("/projetos/?vista=cronograma").text) == seen, name
        assert ("Portal" in client.get("/tarefas/nova").text) == seen, name
        events = client.get("/calendario/eventos?start=2026-03-01&end=2026-04-01").json
        assert any("Entrega secreta" in event["title"] for event in events) == seen, name
        assert client.get(f"/projetos/novo?de={ids['portal']}").status_code == status, name
    # Changing the plan belongs to the person in charge.
    for name, status in (("worker", 200), ("admin", 200), ("mate", 403), ("other", 403)):
        client = login(app, name)
        assert client.get(address + "/editar").status_code == status, name
        assert client.get(address + "/marcos/novo").status_code == status, name
        if status == 403:
            assert client.post(address + "/editar", data=project_form()).status_code == 403
            assert client.post(address + "/marcos/novo", data={"title": "X", "due_on": "2026-04-01"}).status_code == 403
            assert client.post(address + "/apagar", data={"version": 1}).status_code == 403
        assert client.get(address + "/juntar").status_code == (200 if name == "admin" else 403)
    assert login(app).get("/projetos/9999").status_code == 404


def test_value_and_customer_are_only_for_people_with_those_areas(work):
    app, ids = work
    with app.app_context():
        customer = Organisation(name="Hospital Discreto")
        db.session.add(customer)
        db.session.flush()
        ids["customer"] = customer.id
        db.session.commit()
    admin = login(app, "admin")
    form = project_form(ids["worker"], ids["mate"], ids["finance"], ids["seller"], name="Portal", lead_id=ids["worker"], organisation_id=ids["customer"], value="1500", version=1)
    assert admin.post(f"/projetos/{ids['portal']}/editar", data=form).status_code == 302
    pages = {name: login(app, name).get(f"/projetos/{ids['portal']}").text for name in ("worker", "finance", "seller")}
    assert "1500,00" not in pages["worker"].replace("\N{NO-BREAK SPACE}", "").replace(" ", "") and "Hospital Discreto" not in pages["worker"] and "Valor acordado" not in pages["worker"]
    assert "Valor acordado" in pages["finance"] and "Hospital Discreto" not in pages["finance"]
    assert "Valor acordado" in pages["seller"] and "Hospital Discreto" in pages["seller"] and "Margem" not in pages["seller"]
    # The person in charge changes the rest without touching or seeing either.
    worker = login(app)
    page = worker.get(f"/projetos/{ids['portal']}/editar").text
    assert "Valor acordado" not in page and "Hospital Discreto" not in page
    form = project_form(ids["worker"], name="Portal novo", lead_id=ids["worker"], organisation_id="", value="1", version=2)
    assert worker.post(f"/projetos/{ids['portal']}/editar", data=form).status_code == 302
    with app.app_context():
        project = db.session.get(Project, ids["portal"])
        assert (project.name, project.value_cents, project.organisation_id) == ("Portal novo", 150000, ids["customer"])
        assert [person.id for person in project.members] == [ids["worker"]]
    # The customer's page only lists projects the reader can open.
    assert "Portal novo" in admin.get(f"/organizacoes/{ids['customer']}").text
    assert "Portal novo" not in login(app, "seller").get(f"/organizacoes/{ids['customer']}").text


# ── Plan ──

def test_project_from_creation_to_closing(work):
    app, ids = work
    client = login(app, "mate")
    assert "Novo" not in client.get("/projetos/").text.split("Filtrar")[-1]
    project_id = create(client, ids["other"], lead_id=ids["mate"], starts_on="2026-03-01", ends_on="2026-05-01", budget_hours="40", description="Texto")
    with app.app_context():
        project = db.session.get(Project, project_id)
        assert {person.id for person in project.members} == {ids["mate"], ids["other"]}, "The person in charge always takes part."
        db.session.add(TaskEntry(user_id=ids["mate"], project_id=project_id, date=DAY, title="X", hours=41))
        db.session.commit()
    page = login(app, "other").get(f"/projetos/{project_id}").text
    assert '<dd class="is-late">41h00 de 40h00</dd>' in page and "Horas por pessoa" not in page
    response = client.post(f"/projetos/{project_id}/editar", data=project_form(ids["mate"], ids["other"], name="Novo", status="concluido", lead_id=ids["mate"], version=1))
    assert response.status_code == 302
    assert "Novo</a>" not in client.get("/projetos/").text and "Novo</a>" in client.get("/projetos/?estado=concluido").text
    # Finished projects take no more work.
    assert ">Novo</option>" not in client.get("/tarefas/nova").text and ">Novo</option>" not in client.get("/a-fazer/nova").text
    assert "Estado: Ativo → passou a Concluído" in words(client.get(f"/projetos/{project_id}").text)


@pytest.mark.parametrize("wrong, field", [({"name": ""}, "name"), ({"name": "x" * 121}, "name"), ({"name": "PORTAL"}, "name"), ({"status": "parado"}, "status"), ({"lead_id": "9999"}, "lead_id"),
                                          ({"starts_on": "2026-05-02", "ends_on": "2026-05-01"}, "ends_on"), ({"starts_on": "ontem"}, "starts_on"), ({"budget_hours": "0"}, "budget_hours"),
                                          ({"budget_hours": "muitas"}, "budget_hours"), ({"members": ["9999"]}, "members"), ({"members": ["1 OR 1"]}, "members"), ({"description": "x" * 4001}, "description")])
def test_invalid_project_is_refused_and_keeps_what_was_typed(work, wrong, field):
    app, ids = work
    form = {**project_form(ids["worker"], description="Texto escrito"), **wrong}
    response = login(app).post("/projetos/novo", data=form)
    assert response.status_code == 400 and "field-error" in response.text
    assert field == "description" or "Texto escrito" in response.text
    if field != "members":
        assert f'value="{ids["worker"]}" checked' in response.text
    with app.app_context():
        assert Project.query.count() == 1


def test_a_hidden_project_with_the_same_name_is_not_revealed(work):
    app, ids = work
    create(login(app, "other"), ids["other"], name="Portal")
    assert "Já existe um projeto com este nome." in login(app).post("/projetos/novo", data=project_form(name="portal")).text


def test_two_people_editing_a_project_do_not_overwrite_each_other(work):
    app, ids = work
    client, address = login(app), f"/projetos/{ids['portal']}/editar"
    form = project_form(ids["worker"], ids["mate"], name="Portal", lead_id=ids["worker"], version=1)
    assert client.post(address, data={**form, "description": "Primeira"}).status_code == 302
    response = client.post(address, data={**form, "description": "Segunda", "members": [str(ids["worker"])]})
    assert response.status_code == 409 and "Segunda" in response.text and "Primeira" in response.text
    assert "Valor guardado: Worker, mate" in words(response.text)


def test_removing_someone_frees_their_open_tasks(work):
    app, ids = work
    with app.app_context():
        for title, status, done in (("Aberta", "emcurso", None), ("Feita", "feito", datetime(2026, 3, 1, tzinfo=timezone.utc))):
            db.session.add(Task(project_id=ids["portal"], title=title, status=status, done_at=done, assignee_id=ids["mate"], created_by_id=ids["worker"]))
        db.session.commit()
    form = project_form(ids["worker"], name="Portal", lead_id=ids["worker"], version=1)
    response = login(app).post(f"/projetos/{ids['portal']}/editar", data=form, follow_redirects=True)
    assert "1 tarefas ficaram sem pessoa." in response.text
    with app.app_context():
        assert {task.title: task.assignee_id for task in Task.query} == {"Aberta": None, "Feita": ids["mate"]}
    assert login(app, "mate").get(f"/projetos/{ids['portal']}").status_code == 403


def test_only_an_unused_project_can_be_deleted(work):
    app, ids = work
    client = login(app)
    empty = create(client, ids["worker"], name="Engano", lead_id=ids["worker"])
    assert "Apagar este projeto?" in client.get(f"/projetos/{empty}").text
    with app.app_context():
        db.session.add(TaskEntry(user_id=ids["worker"], project_id=ids["portal"], date=DAY, title="X", hours=1))
        db.session.commit()
    assert "Apagar este projeto?" not in client.get(f"/projetos/{ids['portal']}").text
    assert client.post(f"/projetos/{ids['portal']}/apagar", data={"version": 1}).status_code == 409
    assert client.post(f"/projetos/{empty}/apagar", data={"version": 7}).status_code == 409
    assert client.post(f"/projetos/{empty}/apagar", data={"version": version(app, Project, empty)}).status_code == 302
    with app.app_context():
        assert [project.name for project in Project.query] == ["Portal"]


def test_merging_duplicates_moves_everything(work):
    app, ids = work
    with app.app_context():
        other = add_project("Portal BSA", ids["other"], budget_hours=50, value_cents=5)
        ids["duplicate"] = other.id
        milestone = Milestone(project_id=other.id, title="Entrega", due_on=DAY)
        db.session.add_all([milestone, TaskEntry(user_id=ids["other"], project_id=other.id, date=DAY, title="X", hours=2),
                            Expense(kind="empresa", description="Licença", category="software", project_id=other.id, spent_on=DAY, total_cents=1230, vat_rate="23", vat_cents=230,
                                    person_id=ids["finance"], status="aprovada"),
                            Budget(project_id=other.id, first_on=DAY, last_on=DAY, amount_cents=100)])
        db.session.flush()
        db.session.add(Task(project_id=other.id, milestone_id=milestone.id, title="Rever", created_by_id=ids["other"]))
        db.session.commit()
    admin, address = login(app, "admin"), f"/projetos/{ids['portal']}/juntar"
    assert admin.post(address, data={"other_id": ids["duplicate"], "version": 1}).status_code == 400
    assert admin.post(address, data={"other_id": ids["portal"], "confirmed": "1", "version": 1}).status_code == 400
    assert admin.post(address, data={"other_id": ids["duplicate"], "confirmed": "1", "version": 1}).status_code == 302
    with app.app_context():
        kept = Project.query.one()
        assert (kept.id, kept.name, kept.budget_hours, kept.value_cents) == (ids["portal"], "Portal", 50, 100000)
        assert {person.id for person in kept.members} == {ids["worker"], ids["mate"], ids["other"]}
        assert all(item.project_id == kept.id for model in (Task, Milestone, TaskEntry, Expense, Budget) for item in model.query)
        assert db.session.execute(text("SELECT count(*) FROM project_member")).scalar() == 3
    page = words(admin.get(f"/projetos/{ids['portal']}").text)
    assert "Admin juntou outro projeto" in page and "Pessoas: Worker, mate → passou a Other, Worker, mate" in page


def test_opposite_project_merges_at_once_do_not_deadlock(work):
    from test_todo import together
    app, ids = work
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
        other = add_project("Duplicado", ids["other"])
        db.session.commit()
        other_id = other.id
    first, second = login(app, "admin"), login(app, "admin")
    statuses = together([
        lambda: first.post(f"/projetos/{ids['portal']}/juntar", data={"other_id": other_id, "confirmed": "1", "version": 1}),
        lambda: second.post(f"/projetos/{other_id}/juntar", data={"other_id": ids["portal"], "confirmed": "1", "version": 1}),
    ])
    assert statuses[0] == 302 and statuses[1] in (400, 404, 409)
    with app.app_context():
        assert Project.query.count() == 1


# ── Milestones and templates ──

def test_milestones_are_planned_finished_and_removed(work):
    app, ids = work
    client, address = login(app), f"/projetos/{ids['portal']}/marcos/novo"
    assert client.post(address, data={"title": "", "due_on": "2026-04-01"}).status_code == 400
    assert client.post(address, data={"title": "Entrega", "due_on": ""}).status_code == 400
    assert client.post(address, data={"title": "Entrega", "due_on": "2026-03-05"}).location.endswith(f"/projetos/{ids['portal']}#marcos")
    with app.app_context():
        item = Milestone.query.one()
        db.session.add(Task(project_id=ids["portal"], milestone_id=item.id, title="Rever", created_by_id=ids["worker"]))
        db.session.commit()
        ids["milestone"] = item.id
    assert '<span class="is-late">05/03/2026</span>' in client.get(f"/projetos/{ids['portal']}").text
    base = f"/projetos/marcos/{ids['milestone']}"
    assert login(app, "mate").post(base + "/concluir", data={"version": 1}).status_code == 403
    assert client.post(base + "/concluir", data={"version": 1}).status_code == 302
    assert client.post(base + "/concluir", data={"version": 1}).status_code == 409
    assert "concluído em 10/03/2026" in client.get(f"/projetos/{ids['portal']}").text
    event = next(item for item in client.get("/calendario/eventos?start=2026-03-01&end=2026-04-01").json if item["kind"] == "marco")
    assert event["title"] == "Entrega – Portal" and event["linkUrl"] == f"/projetos/{ids['portal']}" and event["start"] == "2026-03-05"
    assert client.post(base + "/editar", data={"title": "Entrega final", "due_on": "2026-04-02", "version": 2}).status_code == 302
    assert client.post(base + "/apagar", data={"version": 3}).status_code == 302
    with app.app_context():
        assert Milestone.query.count() == 0 and Task.query.one().milestone_id is None


def test_template_is_copied_with_moved_dates(work):
    app, ids = work
    client = login(app)
    with app.app_context():
        project = db.session.get(Project, ids["portal"])
        project.starts_on = date(2026, 3, 2)  # A Monday.
        milestones = [Milestone(project_id=project.id, title="Arranque", due_on=date(2026, 3, 2)), Milestone(project_id=project.id, title="Entrega", due_on=date(2026, 3, 13), done_on=DAY)]
        db.session.add_all(milestones)
        db.session.flush()
        db.session.add_all([
            Task(project_id=project.id, title="Instalar", due_on=date(2026, 3, 4), assignee_id=ids["mate"], created_by_id=ids["worker"], status="emcurso", estimate_hours=3, milestone_id=milestones[1].id,
                 checklist=[ChecklistItem(title="Cabo", done=True), ChecklistItem(title="Rede")]),
            Task(project_id=project.id, title="Cópia", due_on=date(2026, 3, 9), repeats="semanal", repeat_day=9, created_by_id=ids["worker"]),
            # Last week's turn of the same repeating task is not part of the plan.
            Task(project_id=project.id, title="Cópia", due_on=date(2026, 3, 2), repeat_day=2, created_by_id=ids["worker"])])
        db.session.commit()
    page = client.get(f"/projetos/novo?de={ids['portal']}&estado=modelo").text
    assert '<option value="modelo" selected>' in page and 'value="2026-03-02"' in page
    template_id = create(client, ids["worker"], name="Modelo de instalação", status="modelo", starts_on="2026-03-02", de=ids["portal"])
    page = client.get(f"/projetos/{template_id}").text
    assert "Dia 3" in page and "Dia 12" in page and "02/03/2026 –" in page
    # A template is not work: not in the lists, the calendar, the workload or the timer.
    for address in ("/projetos/", "/a-fazer/?pessoa=todas", "/tarefas/nova", "/projetos/carga"):
        assert "Modelo de instalação" not in client.get(address).text, address
    assert sum(item["kind"] == "marco" for item in client.get("/calendario/eventos?start=2026-03-01&end=2026-04-01").json) == 2
    assert "Modelo de instalação" in client.get("/projetos/?estado=modelo").text and "Começar por um modelo:" in client.get("/projetos/novo").text

    # Thursday 2 April 2026: 31 days later. Days that fall on a weekend or holiday move to the next working day.
    new_id = create(client, ids["worker"], name="Hospital novo", starts_on="2026-04-02", de=template_id)
    with app.app_context():
        tasks = {task.title: task for task in Task.query.filter_by(project_id=new_id)}
        assert set(tasks) == {"Instalar", "Cópia"}
        copy = tasks["Instalar"]
        assert (copy.due_on, copy.status, copy.assignee_id, copy.estimate_hours, copy.milestone.title) == (date(2026, 4, 6), "porfazer", None, 3, "Entrega")
        assert [(item.title, item.done) for item in copy.checklist] == [("Cabo", False), ("Rede", False)]
        assert (tasks["Cópia"].repeats, tasks["Cópia"].repeat_day, tasks["Cópia"].due_on) == ("semanal", 9, date(2026, 4, 9))
        assert [(item.title, item.due_on, item.done_on) for item in db.session.get(Project, new_id).milestones] == [("Arranque", date(2026, 4, 2), None), ("Entrega", date(2026, 4, 13), None)]
        template_task = Task.query.filter_by(project_id=template_id, title="Instalar").one().id
    assert client.post(f"/a-fazer/{template_task}/temporizador").status_code == 409


# ── Results and workload ──

def test_result_compares_hours_and_expenses_with_the_agreed_value(work):
    app, ids = work
    with app.app_context():
        db.session.get(Project, ids["portal"]).budget_hours = 10
        db.session.add(TaskEntry(user_id=ids["mate"], project_id=ids["portal"], date=DAY, title="X", hours=8))
        for cents, vat, status in ((12300, 2300, "aprovada"), (6150, 1150, "pendente")):
            db.session.add(Expense(kind="empresa", description="Licença", category="software", project_id=ids["portal"], spent_on=DAY, total_cents=cents, vat_rate="23", vat_cents=vat, person_id=ids["finance"], status=status))
        db.session.commit()
    page = words(login(app, "finance").get("/projetos/resultados").text.replace("\N{NO-BREAK SPACE}", " "))
    assert "Portal 8h00 de 10h00 1 000,00 € 100,00 € 900,00 € 112,50 €" in page
    # Finance reads the numbers without entering a project they are not part of.
    assert f"/projetos/{ids['portal']}\"" not in login(app, "finance").get("/projetos/resultados").text
    assert login(app).get("/projetos/resultados").status_code == 403 and login(app, "seller").get("/projetos/resultados").status_code == 403
    page = words(login(app, "admin").get(f"/projetos/{ids['portal']}").text)
    assert "Por hora trabalhada 112,50" in page and "Horas por pessoa mate 8h00" in page


def test_workload_spreads_hours_over_the_days_each_person_works(work):
    app, ids = work
    with app.app_context():
        mate = db.session.get(User, ids["mate"])
        # Away on 12 and 13 March. Tuesday 10 and Wednesday 11 are left this week.
        db.session.add(LeaveRequest(user_id=mate.id, kind="ferias", start_date=date(2026, 3, 12), end_date=date(2026, 3, 13), status="aprovado"))
        db.session.add(LeaveRequest(user_id=mate.id, kind="teletrabalho", start_date=date(2026, 3, 16), end_date=date(2026, 3, 20), status="aprovado"))
        spread = Task(project_id=ids["portal"], title="A", due_on=date(2026, 3, 17), estimate_hours=10, assignee_id=mate.id, created_by_id=mate.id)
        db.session.add_all([spread, Task(title="B", due_on=date(2026, 3, 1), estimate_hours=20, assignee_id=mate.id, created_by_id=mate.id),
                            Task(title="C", estimate_hours=5, assignee_id=mate.id, created_by_id=mate.id), Task(title="D", assignee_id=mate.id, created_by_id=mate.id)])
        db.session.flush()
        db.session.add(TaskEntry(user_id=mate.id, task_id=spread.id, date=DAY, title="A", hours=2))
        db.session.commit()
        _weeks, rows = projects.workload([mate], DAY)
        row = rows[0]
        # 8 hours left over four days, two in each week, plus 20 hours that are late.
        assert [round(cell.hours, 2) for cell in row.cells[:3]] == [24, 4, 0] and [cell.capacity for cell in row.cells[:2]] == [16, 40]
        assert (row.cells[0].level, row.cells[1].level, row.undated, row.tasks, row.without) == ("over", "", 5, 4, 1)
    # A project lead sees the people of their projects, and nobody else does.
    assert "mate" in words(login(app).get("/projetos/carga").text)
    seen = words(login(app, "mate").get("/projetos/carga").text)
    assert "mate" in seen and "Worker" not in seen
    assert "Other" in words(login(app, "admin").get("/projetos/carga").text)


def test_workload_weights_a_half_day_by_the_hours_left_before_the_deadline(work):
    app, ids = work
    friday, monday = date(2026, 3, 13), date(2026, 3, 16)
    with app.app_context():
        mate = db.session.get(User, ids["mate"])
        db.session.add(LeaveRequest(user_id=mate.id, kind="ferias", start_date=friday, end_date=friday, half="tarde", status="aprovado"))
        db.session.add(Task(title="Entrega", due_on=monday, estimate_hours=12, assignee_id=mate.id, created_by_id=mate.id))
        db.session.commit()
        _, rows = projects.workload([mate], friday)
        current, following = rows[0].cells[:2]
        assert (current.hours, current.capacity, current.level) == (4, 4, "")
        assert (following.hours, following.capacity, following.level) == (8, 40, "")
        # When both halves are taken and the task is due today, it still needs attention.
        db.session.add(LeaveRequest(user_id=mate.id, kind="ferias", start_date=friday, end_date=friday, half="manha", status="aprovado"))
        Task.query.filter_by(assignee_id=mate.id).one().due_on = friday
        db.session.commit()
        _, rows = projects.workload([mate], friday)
        current, following = rows[0].cells[:2]
        assert (current.hours, current.capacity, current.level, following.hours) == (12, 0, "over", 0)


def test_timeline_covers_short_long_and_open_projects(work):
    app, ids = work
    with app.app_context():
        for name, first, last in (("Curto", date(2026, 3, 1), date(2026, 3, 1)), ("Longo", date(2001, 1, 1), date(2099, 1, 1)), ("Sem fim", date(2026, 2, 1), None), ("Só fim", None, date(2026, 6, 1)), ("Sem datas", None, None)):
            add_project(name, ids["worker"], starts_on=first, ends_on=last)
        db.session.commit()
        found = projects.timeline(Project.query.all(), DAY)
        assert {row.project.name for row in found.rows} == {"Curto", "Longo", "Sem fim", "Só fim"}
        assert all(0 <= row.left <= 100 and 0 < row.width <= 100 for row in found.rows) and len(found.months) <= 13
    assert login(app).get("/projetos/?vista=cronograma").status_code == 200


# ── Names typed before projects existed ──

def test_upgrade_turns_typed_names_into_projects(database_url):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": database_url})
    with app.app_context():
        upgrade(revision="0008_finance")
        run = lambda sql, **values: db.session.execute(text(sql), values)
        for number, name in ((1, "Ana"), (2, "Rui"), (3, "Finanças")):
            run('INSERT INTO "user" (id, name, email, password_hash, is_admin, active, vacation_days, color, created_at, session_token, working_weekdays) '
                "VALUES (:id, :name, :email, 'x', false, true, 22, '#112233', '2026-01-01 00:00:00', :token, '0,1,2,3,4')", id=number, name=name, email=f"{number}@example.invalid", token=str(number) * 64)
        for number, (user, project) in enumerate(((1, "Portal"), (2, "portal "), (1, "Portal"), (2, "Investigação"), (1, "INVESTIGACAO"), (2, "Investigação"), (1, ""), (1, None)), 1):
            run("INSERT INTO task_entry (id, user_id, date, project, title, description, hours, created_at) VALUES (:id, :user, '2026-01-05', :project, 'X', '', 1, '2026-01-05 00:00:00')", id=number, user=user, project=project)
        for number, (user, kind, project) in enumerate(((3, "empresa", "Portal"), (2, "reembolso", "Feira")), 1):
            run("INSERT INTO expense (id, kind, person_id, description, supplier, category, project, spent_on, total_cents, vat_rate, vat_cents, status, decision_note, created_at) "
                "VALUES (:id, :kind, :user, 'X', '', 'software', :project, '2026-01-05', 100, '23', 19, 'aprovada', '', '2026-01-05 00:00:00')", id=number, user=user, kind=kind, project=project)
        # Records that point to an expense must survive too.
        run("INSERT INTO bank_line (id, booked_on, description, amount_cents, fingerprint, expense_id, imported_by_id, imported_at) VALUES (1, '2026-01-06', 'X', -100, 'f', 1, 3, '2026-01-06 00:00:00')")
        run("INSERT INTO budget (id, project, first_on, last_on, amount_cents) VALUES (1, 'Só no orçamento', '2026-01-01', '2026-12-31', 100)")
        run("INSERT INTO budget (id, category, first_on, last_on, amount_cents) VALUES (2, 'software', '2026-01-01', '2026-12-31', 100)")
        db.session.commit()
        upgrade()
        found = {project.name: ([person.name for person in project.members], project.status) for project in Project.query}
        assert found == {"Portal": (["Ana", "Rui"], "ativo"), "Investigação": (["Ana", "Rui"], "ativo"), "Feira": (["Rui"], "ativo"), "Só no orçamento": ([], "ativo")}
        assert [entry.project.name if entry.project else None for entry in TaskEntry.query.order_by(TaskEntry.id)] == ["Portal"] * 3 + ["Investigação"] * 3 + [None] * 2
        assert [expense.project.name for expense in Expense.query.order_by(Expense.id)] == ["Portal", "Feira"]
        assert [(budget.project.name if budget.project else None, budget.category) for budget in Budget.query.order_by(Budget.id)] == [("Só no orçamento", None), (None, "software")]
        # What was typed is untouched, which is how an update proves that it kept every record.
        assert [row for row, in run("SELECT project FROM task_entry ORDER BY id")] == ["Portal", "portal ", "Portal", "Investigação", "INVESTIGACAO", "Investigação", "", None]
        db.session.remove()
        db.engine.dispose()


def test_changing_only_the_people_is_noticed_by_whoever_saves_next(work):
    app, ids = work
    path, same = f"/projetos/{ids['portal']}/editar", {"name": "Portal", "lead_id": ids["worker"], "value": "1000", "version": 1}
    assert login(app).post(path, data=project_form(ids["worker"], ids["other"], **same)).status_code == 302
    assert login(app, "admin").post(path, data=project_form(ids["worker"], ids["seller"], **same)).status_code == 409
    with app.app_context():
        assert {person.id for person in db.session.get(Project, ids["portal"]).members} == {ids["worker"], ids["other"]}


def test_simultaneous_membership_changes_do_not_mix(work):
    app, ids = work
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    clients, barrier, statuses = [login(app), login(app, "admin")], threading.Barrier(2), []
    forms = [project_form(ids["worker"], ids["other"], name="Portal", lead_id=ids["worker"], version=1), project_form(ids["worker"], ids["mate"], ids["seller"], name="Portal", lead_id=ids["worker"], version=1)]

    def send(client, form):
        barrier.wait()
        statuses.append(client.post(f"/projetos/{ids['portal']}/editar", data=form).status_code)

    threads = [threading.Thread(target=send, args=pair) for pair in zip(clients, forms)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses) == [302, 409]
    with app.app_context():
        assert {person.id for person in db.session.get(Project, ids["portal"]).members} in ({ids["worker"], ids["other"]}, {ids["worker"], ids["mate"], ids["seller"]})


def test_copy_plan_clamps_extreme_date_shifts(work):
    app, ids = work
    with app.app_context():
        source = db.session.get(Project, ids["portal"])
        source.starts_on = date(1900, 1, 1)
        db.session.add(Milestone(project_id=source.id, title="Marco", due_on=date(2026, 3, 10)))
        db.session.add(Task(project_id=source.id, title="Tarefa", due_on=date(2026, 3, 10), created_by_id=ids["worker"]))
        db.session.commit()
    new_id = create(login(app), ids["worker"], name="Projeto extremo", starts_on="9990-01-01", de=ids["portal"])
    with app.app_context():
        copied = db.session.get(Project, new_id)
        assert copied.milestones[0].due_on <= date(9999, 1, 5) and Task.query.filter_by(project_id=new_id).one().due_on <= date(9999, 1, 5)


def test_project_member_removal_and_task_assignment_do_not_deadlock(work):
    app, ids = work
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
        task = Task(project_id=ids["portal"], title="Tarefa concorrente", assignee_id=ids["mate"], created_by_id=ids["worker"])
        db.session.add(task)
        db.session.commit()
        task_id = task.id
    clients, barrier, statuses, errors = [login(app), login(app, "admin")], threading.Barrier(2), [], []

    def run(fn):
        try:
            barrier.wait(timeout=10)
            statuses.append(fn())
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=(lambda: clients[0].post(
            f"/projetos/{ids['portal']}/editar", data=project_form(ids["worker"], name="Portal", lead_id=ids["worker"], version=1)).status_code,)),
        threading.Thread(target=run, args=(lambda: clients[1].post(
            f"/a-fazer/{task_id}/editar", data={"title": "Tarefa concorrente", "project_id": ids["portal"], "assignee_id": ids["other"],
                                                "status": "porfazer", "priority": "normal", "version": 1}).status_code,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert errors == [] and sorted(statuses) in ([302, 302], [302, 409])


def test_project_merge_vs_expense_reassign_returns_conflict_not_500_and_history_eager_loads_actors(work):
    from sqlalchemy import event as sa_event
    from app.models import Expense, RecordChange, User

    app, ids = work
    admin = login(app, "admin")
    # 1. Eager-loaded RecordChange.actor keeps /projetos/<id> queries constant as more distinct actors appear.
    with app.app_context():
        engine = db.engine
        db.session.add(RecordChange(kind="project", record_id=ids["portal"], title="Portal", action="alterou", changes={"name": ["A", "Portal"]}, actor_id=ids["admin"]))
        db.session.commit()
    assert admin.get(f"/projetos/{ids['portal']}").status_code == 200

    def count_queries():
        seen = []
        listener = lambda *a: seen.append(a[2])  # noqa: E731
        sa_event.listen(engine, "before_cursor_execute", listener)
        try:
            assert admin.get(f"/projetos/{ids['portal']}").status_code == 200
        finally:
            sa_event.remove(engine, "before_cursor_execute", listener)
        return len(seen)

    before = count_queries()
    with app.app_context():
        for i in range(4):
            actor = User(name=f"Hist Actor {i}", email=f"hactor{i}@example.invalid")
            actor.set_password("synthetic-password-123")
            db.session.add(actor)
            db.session.flush()
            db.session.add(RecordChange(kind="project", record_id=ids["portal"], title="Portal", action="alterou", changes={"name": ["A", "Portal"]}, actor_id=actor.id))
        db.session.commit()
    assert count_queries() == before

    # 2. On PostgreSQL, reassigning an expense to a project being concurrently merged away returns 302 or 409, never 500.
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            return
        other = add_project("Projeto Duplicado", ids["admin"])
        exp = Expense(kind=Expense.COMPANY, person_id=ids["admin"], description="Despesa Race", category="software",
                      project_id=ids["portal"], spent_on=date(2026, 3, 1), due_on=date(2026, 3, 20), total_cents=1000, vat_rate="0", vat_cents=0, status=Expense.APPROVED)
        db.session.add(exp)
        db.session.commit()
        other_id, exp_id = other.id, exp.id
    clients, barrier, statuses, errors = [login(app, "admin"), login(app, "admin")], threading.Barrier(2), [], []

    def run(fn):
        try:
            barrier.wait(timeout=10)
            statuses.append(fn())
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=(lambda: clients[0].post(
            f"/projetos/{ids['portal']}/juntar", data={"other_id": other_id, "confirmed": "1", "version": 1}).status_code,)),
        threading.Thread(target=run, args=(lambda: clients[1].post(
            f"/despesas/empresa/{exp_id}/editar", data={"description": "Despesa Race", "category": "software", "project_id": other_id,
                                                        "total": "10", "vat_rate": "0", "spent_on": "2026-03-01", "due_on": "2026-03-20", "version": 1}).status_code,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert errors == [] and all(code in (302, 400, 409) for code in statuses)


def test_project_merge_keeps_zero_value_and_inherited_lead_milestone_notices(work):
    from datetime import timedelta
    from app.models import Milestone, Notification

    app, ids = work
    worker, admin = login(app), login(app, "admin")
    with app.app_context():
        keep = add_project("Projeto Zero", ids["worker"], value_cents=0, lead_id=None)
        other = add_project("Projeto Origem", ids["worker"], value_cents=50000, lead_id=ids["worker"])
        ms = Milestone(project_id=other.id, title="Entrega", due_on=DAY + timedelta(days=3))
        db.session.add(ms)
        db.session.commit()
        keep_id, other_id, ms_id = keep.id, other.id, ms.id
    assert worker.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"milestone:{ms_id}:")).count() == 1
    assert admin.post(f"/projetos/{keep_id}/juntar", data={"other_id": other_id, "confirmed": "1", "version": 1}).status_code == 302
    with app.app_context():
        merged = db.session.get(Project, keep_id)
        assert merged.value_cents == 0 and merged.lead_id == ids["worker"]
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"milestone:{ms_id}:")).count() == 1


def test_project_merge_and_editing_source_expense_or_budget_do_not_deadlock(work):
    from app.models import Budget, Expense

    app, ids = work
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
        other = add_project("Projeto Origem Race", ids["admin"])
        exp = Expense(kind=Expense.COMPANY, person_id=ids["admin"], description="Despesa Origem", category="software",
                      project_id=other.id, spent_on=date(2026, 3, 1), due_on=date(2026, 3, 20), total_cents=1000, vat_rate="0", vat_cents=0, status=Expense.APPROVED)
        budget = Budget(project_id=other.id, first_on=date(2026, 1, 1), last_on=date(2026, 12, 31), amount_cents=50000)
        db.session.add_all([exp, budget])
        db.session.commit()
        other_id, exp_id, budget_id = other.id, exp.id, budget.id
    clients, barrier, statuses, errors = [login(app, "admin"), login(app, "admin"), login(app, "admin")], threading.Barrier(3), [], []

    def run(fn):
        try:
            barrier.wait(timeout=10)
            statuses.append(fn())
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=(lambda: clients[0].post(
            f"/projetos/{ids['portal']}/juntar", data={"other_id": other_id, "confirmed": "1", "version": 1}).status_code,)),
        threading.Thread(target=run, args=(lambda: clients[1].post(
            f"/despesas/empresa/{exp_id}/editar", data={"description": "Despesa Origem Edit", "category": "software", "project_id": ids["portal"],
                                                        "total": "10", "vat_rate": "0", "spent_on": "2026-03-01", "due_on": "2026-03-20", "version": 1}).status_code,)),
        threading.Thread(target=run, args=(lambda: clients[2].post(
            f"/financas/orcamentos/{budget_id}/editar", data={"scope": "projeto", "project_id": other_id, "first_on": "2026-01-01",
                                                              "last_on": "2026-12-31", "amount": "600", "version": 1}).status_code,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert errors == [] and all(code in (302, 400, 409) for code in statuses)


def test_todo_index_ignores_non_ascii_and_oversized_pessoa_query(work):
    app, _ids = work
    worker = login(app)
    assert worker.get("/a-fazer/?pessoa=\u00b2").status_code == 200
    assert worker.get("/a-fazer/?pessoa=" + "9" * 5000).status_code == 200


def test_closing_project_and_rescheduling_milestone_or_task_settle_stale_notices(work):
    from datetime import timedelta
    from app.models import Milestone, Notification, Task

    app, ids = work
    worker, admin = login(app), login(app, "admin")
    with app.app_context():
        ms1_due = DAY + timedelta(days=2)
        ms2_due = DAY + timedelta(days=3)
        task_due = DAY - timedelta(days=2)
        p1 = add_project("Projeto Fechar", ids["worker"], lead_id=ids["worker"])
        p2 = add_project("Projeto Remarcar", ids["worker"], lead_id=ids["worker"])
        ms1 = Milestone(project_id=p1.id, title="Marco Fechar", due_on=ms1_due)
        ms2 = Milestone(project_id=p2.id, title="Marco Adiar", due_on=ms2_due)
        task = Task(title="Tarefa Adiar", assignee_id=ids["worker"], created_by_id=ids["worker"], due_on=task_due, status=Task.TODO, priority="normal")
        db.session.add_all([ms1, ms2, task])
        db.session.commit()
        p1_id, ms1_id, ms2_id, task_id = p1.id, ms1.id, ms2.id, task.id
    assert worker.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], key=f"milestone:{ms1_id}:{ms1_due}", read_at=None).count() == 1
        assert Notification.query.filter_by(user_id=ids["worker"], key=f"milestone:{ms2_id}:{ms2_due}", read_at=None).count() == 1
        assert Notification.query.filter_by(user_id=ids["worker"], key=f"task-due:{task_id}:{task_due}", read_at=None).count() == 1
    # Closing p1 settles its milestone notice.
    assert admin.post(f"/projetos/{p1_id}/editar", data={
        "name": "Projeto Fechar", "status": Project.CLOSED, "lead_id": str(ids["worker"]), "members": [str(ids["worker"])], "version": "1",
    }).status_code == 302
    # Rescheduling ms2 within the 7-day window settles its superseded date key.
    assert admin.post(f"/projetos/marcos/{ms2_id}/editar", data={
        "title": "Marco Adiar", "due_on": (DAY + timedelta(days=5)).isoformat(), "version": "1",
    }).status_code == 302
    # Rescheduling an overdue task to another overdue date settles its superseded date key.
    assert worker.post(f"/a-fazer/{task_id}/editar", data={
        "title": "Tarefa Adiar", "assignee_id": str(ids["worker"]), "status": Task.TODO, "priority": "normal",
        "due_on": (DAY - timedelta(days=1)).isoformat(), "version": "1",
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], key=f"milestone:{ms1_id}:{ms1_due}", read_at=None).count() == 0
        assert Notification.query.filter_by(user_id=ids["worker"], key=f"milestone:{ms2_id}:{ms2_due}", read_at=None).count() == 0
        assert Notification.query.filter_by(user_id=ids["worker"], key=f"task-due:{task_id}:{task_due}", read_at=None).count() == 0
    # Merging an open project with milestones into an already-closed project also settles the merged milestone notices.
    with app.app_context():
        ms3_due = DAY + timedelta(days=4)
        p3 = add_project("Projeto Origem Aberto", ids["worker"], lead_id=ids["worker"])
        ms3 = Milestone(project_id=p3.id, title="Marco Origem", due_on=ms3_due)
        db.session.add(ms3)
        db.session.get(User, ids["worker"]).notified_on = None
        db.session.commit()
        p3_id, ms3_id = p3.id, ms3.id
    assert worker.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], key=f"milestone:{ms3_id}:{ms3_due}", read_at=None).count() == 1
        p1_ver = db.session.get(Project, p1_id).version
    assert admin.post(f"/projetos/{p1_id}/juntar", data={"other_id": str(p3_id), "confirmed": "1", "version": str(p1_ver)}).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], key=f"milestone:{ms3_id}:{ms3_due}", read_at=None).count() == 0


def test_template_task_mentions_are_suppressed_and_hidden_on_conversion(work):
    from app.models import Notification, Task, TaskMention
    from app.services import todo as todo_service

    app, ids = work
    worker, admin = login(app), login(app, "admin")
    with app.app_context():
        project = add_project("Projeto Modelo Menções", ids["worker"], ids["mate"], lead_id=ids["worker"])
        task = Task(project_id=project.id, title="Passo Modelo", assignee_id=ids["worker"], created_by_id=ids["worker"], status=Task.TODO, priority="normal")
        db.session.add(task)
        db.session.commit()
        project_id, task_id = project.id, task.id
    # Mentioning mate while active creates an unseen mention; converting the project to a template hides it.
    assert worker.post(f"/a-fazer/{task_id}/comentarios", data={"body": "Olha @Mate antes do modelo"}).status_code == 302
    with app.app_context():
        mate_user = db.session.get(User, ids["mate"])
        assert len(todo_service.unseen(mate_user)) == 1
    assert admin.post(f"/projetos/{project_id}/editar", data={
        "name": "Projeto Modelo Menções", "status": Project.TEMPLATE, "lead_id": str(ids["worker"]), "members": [str(ids["worker"]), str(ids["mate"])], "version": "1",
    }).status_code == 302
    with app.app_context():
        mate_user = db.session.get(User, ids["mate"])
        assert todo_service.unseen(mate_user) == []
    # Commenting with @Mate after conversion creates neither a TaskMention nor a mention notification.
    assert worker.post(f"/a-fazer/{task_id}/comentarios", data={"body": "Novo @Mate no modelo"}).status_code == 302
    with app.app_context():
        assert TaskMention.query.filter_by(user_id=ids["mate"]).count() == 1
        assert Notification.query.filter_by(user_id=ids["mate"]).filter(Notification.key.startswith(f"mention:{task_id}:")).count() == 0


def test_inactive_user_is_not_added_to_project_via_task_move_or_project_copy(work):
    from app.models import Task

    app, ids = work
    admin = login(app, "admin")
    with app.app_context():
        source = add_project("Origem Com Inativo", ids["worker"], ids["mate"], lead_id=ids["worker"])
        target = add_project("Destino Ativo", ids["worker"], lead_id=ids["worker"])
        task = Task(title="Tarefa De Inativo", assignee_id=ids["mate"], created_by_id=ids["admin"], status=Task.TODO, priority="normal")
        db.session.add(task)
        db.session.get(User, ids["mate"]).active = False
        db.session.commit()
        source_id, target_id, task_id = source.id, target.id, task.id
    # Moving a task whose assignee is inactive into another project must not silently add them as a member.
    res = admin.post(f"/a-fazer/{task_id}/editar", data={
        "title": "Tarefa De Inativo", "project_id": str(target_id), "assignee_id": str(ids["mate"]), "status": Task.TODO, "priority": "normal", "version": "1",
    })
    assert res.status_code == 400 and "já não tem conta ativa" in res.text
    with app.app_context():
        assert ids["mate"] not in [member.id for member in db.session.get(Project, target_id).members]
    # Copying a project with an inactive member only offers active members on the new project.
    copy_page = admin.get(f"/projetos/novo?de={source_id}")
    assert copy_page.status_code == 200 and f'value="{ids["mate"]}"' not in copy_page.text
    refused = admin.post(f"/projetos/novo?de={source_id}", data={
        "name": "Copia Sem Inativo", "status": Project.ACTIVE, "lead_id": str(ids["worker"]), "members": [str(ids["worker"]), str(ids["mate"])],
    })
    assert refused.status_code == 400
    created = admin.post(f"/projetos/novo?de={source_id}", data={
        "name": "Copia Sem Inativo", "status": Project.ACTIVE, "lead_id": str(ids["worker"]), "members": [str(ids["worker"])],
    })
    assert created.status_code == 302
    with app.app_context():
        copied = Project.query.filter_by(name="Copia Sem Inativo").one()
        assert [member.id for member in copied.members] == [ids["worker"]]
