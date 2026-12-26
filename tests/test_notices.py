"""Notifications: who is told about what, when they count as read, and what each person chooses."""
from datetime import date, datetime

from sqlalchemy import event

from app import db
from app.models import Event, Expense, FollowUp, Notification, Organisation, Preference, Task, User
from app.services import coming, notices

from test_customers import version
from test_events import create as create_event, event_form
from test_expenses import claim, decide
from test_people import concurrent, team  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_team_leads import ask
from test_todo import add_task, new_task, task_form, together


def told(app, user_id, unread=True):
    """What waits for this person, oldest first: (kind, text with its values)."""
    with app.app_context():
        found = Notification.query.filter_by(user_id=user_id).order_by(Notification.id)
        return [(item.kind, item.text.format(**item.values)) for item in (found.filter_by(read_at=None) if unread else found)]


# ── Who is told ──

def test_a_request_goes_to_the_lead_and_its_answer_to_the_person(team):  # noqa: F811
    app, ids = team
    leave_id = ask(app, ids, "mate", reason="Viagem combinada")
    assert ("decidir", "Mate pediu uma ausência: 16/03/2026 – 17/03/2026") in told(app, ids["worker"])
    for name in ("admin", "other", "hr", "finance", "mate"):
        assert not any(kind == "decidir" for kind, _text in told(app, ids[name])), name
    # An administrator decides first, so the lead no longer has to.
    assert login(app, "admin").post(f"/ferias/{leave_id}/rever", data={"decision": "aprovar", "version": 1}).status_code == 302
    assert not any(kind == "decidir" for kind, _text in told(app, ids["worker"]))
    assert ("decisao", "A sua ausência foi aprovada: 16/03/2026 – 17/03/2026") in told(app, ids["mate"])


def test_medical_leave_is_told_to_administrators_without_its_kind(team):  # noqa: F811
    app, ids = team
    ask(app, ids, "mate", "baixa", reason="Consulta de cardiologia")
    assert told(app, ids["worker"]) == []
    assert told(app, ids["admin"]) == [("decidir", "Mate pediu uma ausência: 16/03/2026 – 17/03/2026")]
    with app.app_context():
        assert not any(word in str((item.text, item.values, item.place)) for item in Notification.query for word in ("baixa", "médica", "cardiologia"))


def test_the_person_learns_that_their_hours_or_leave_changed(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    form = {"user_id": ids["mate"], "start": "2026-03-09T09:00", "end": "2026-03-09T17:00", "note": "", "reason": "Esqueceu-se"}
    assert admin.post("/picagens/nova", data=form).status_code == 302
    assert admin.post("/ferias/pedir", data={"user_id": ids["mate"], "kind": "baixa", "start_date": "2026-03-12", "end_date": "2026-03-12"}).status_code == 302
    assert told(app, ids["mate"]) == [("decisao", "Foi registada uma picagem sua: 09/03/2026"), ("decisao", "Foi registada uma ausência sua: 12/03/2026")]
    # What someone does for themselves is not news to them.
    ask(app, ids, "admin")
    assert not any(kind == "decisao" for kind, _text in told(app, ids["admin"]))


def test_a_correction_is_asked_answered_and_told_once(team):  # noqa: F811
    app, ids = team
    person = login(app, "mate")
    form = {"start": "2026-03-09T09:00", "end": "2026-03-09T17:00", "note": "", "reason": "Esqueci-me"}
    assert person.post("/picagens/pedir", data=form).status_code == 302
    assert ("decidir", "Mate pediu a correção de uma picagem: 09/03/2026") in told(app, ids["worker"])
    assert login(app).post("/picagens/pedidos/1/rever", data={"decision": "aprovar", "version": 1}).status_code == 302
    assert not any(kind == "decidir" for kind, _text in told(app, ids["worker"]))
    assert [text for kind, text in told(app, ids["mate"]) if kind == "decisao"] == ["A correção da picagem foi aprovada: 09/03/2026"]


def test_an_expense_is_told_to_finance_and_its_answer_to_the_person(team):  # noqa: F811
    app, ids = team
    expense_id = claim(login(app, "mate"), description="Comboio para Lisboa")
    asked = ("decidir", "Mate pediu um reembolso: Comboio para Lisboa")
    assert asked in told(app, ids["finance"]) and asked in told(app, ids["admin"])
    assert not any(asked in told(app, ids[name]) for name in ("worker", "other", "hr", "reader", "mate"))
    assert decide(app, login(app, "finance"), expense_id, "aprovar").status_code == 302
    assert asked not in told(app, ids["admin"]) and asked not in told(app, ids["finance"])
    assert ("decisao", "A sua despesa foi aprovada: Comboio para Lisboa") in told(app, ids["mate"])
    # Nobody decides about their own money, so nobody is asked to.
    claim(login(app, "finance"), description="Táxi")
    assert not any("Táxi" in text for _kind, text in told(app, ids["finance"]))


def test_tasks_mentions_and_invitations(team):  # noqa: F811
    app, ids = team
    client = login(app)
    task_id = new_task(client, title="Rever o guia", assignee_id=ids["mate"])
    new_task(client, title="Para mim", assignee_id=ids["worker"])
    assert told(app, ids["mate"]) == [("tarefa", "Worker deu-lhe uma tarefa: Rever o guia")]
    assert client.post(f"/a-fazer/{task_id}/comentarios", data={"body": "@Mate consegue hoje?"}).status_code == 302
    assert told(app, ids["mate"])[-1] == ("mencao", "Worker chamou por si em «Rever o guia»")
    event_id = create_event(app, client, title="Ponto de situação", guests=[ids["mate"], ids["other"]])
    assert told(app, ids["other"]) == [("evento", "Convite de Worker: Ponto de situação")]
    assert login(app, "other").post(f"/calendario/evento/{event_id}/resposta", data={"reply": "sim", "version": version(app, Event, event_id)}).status_code == 302
    assert told(app, ids["other"]) == [] and told(app, ids["worker"]) == []
    # What is deleted leaves nothing to open.
    login(app, "admin").post(f"/a-fazer/{task_id}/apagar", data={"version": 1})
    with app.app_context():
        gone = db.session.get(Task, task_id) is None
        assert gone and not Notification.query.filter(Notification.key.startswith("task:")).count() and not Notification.query.filter_by(kind="mencao").count()


def test_what_no_longer_waits_for_someone_stops_waiting_to_be_read(team, monkeypatch):  # noqa: F811
    app, ids = team
    client = login(app)
    given, finished = (new_task(client, title=title, assignee_id=ids["mate"], due_on="2026-03-10") for title in ("Dada", "Acabada"))
    event_id = create_event(app, client, title="Reunião", guests=[ids["mate"]])
    login(app, "mate").get("/")
    assert len(told(app, ids["mate"])) == 5, "Two tasks, their dates and an invitation."
    client.post(f"/a-fazer/{given}/editar", data=task_form(title="Dada", assignee_id=ids["other"], due_on="2026-03-10", version=version(app, Task, given)))
    client.post(f"/a-fazer/{finished}/estado", data={"status": "feito", "version": version(app, Task, finished)})
    client.post(f"/calendario/evento/{event_id}/editar", data=event_form(guests=[ids["other"]], version=version(app, Event, event_id)))
    assert told(app, ids["mate"]) == []
    assert [text for _kind, text in told(app, ids["other"])] == ["Worker deu-lhe uma tarefa: Dada", "Convite de Worker: Reunião"]
    # A date that was dealt with elsewhere stops waiting on the next day.
    login(app, "finance").get("/")
    with app.app_context():
        db.session.add(Expense(kind="empresa", description="Renda", category="instalacoes", spent_on=date(2026, 3, 1), due_on=date(2026, 3, 12), total_cents=50000, vat_cents=0, vat_rate="0", status="aprovada", person_id=ids["finance"]))
        db.session.commit()
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 11, 9))
    login(app, "finance").get("/")
    assert ("prazo", "Conta a pagar até 12/03/2026: Renda") in told(app, ids["finance"])
    with app.app_context():
        Expense.query.one().paid_on = date(2026, 3, 11)
        db.session.commit()
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 12, 9))
    login(app, "finance").get("/")
    assert told(app, ids["finance"]) == []


def test_a_next_step_given_to_someone_else(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        organisation = Organisation(name="Clínica")
        db.session.add(organisation)
        db.session.flush()
        db.session.add(FollowUp(organisation_id=organisation.id, title="Ligar", due_on=date(2026, 3, 10), assignee_id=ids["admin"]))
        db.session.commit()
    finance = login(app, "finance")
    assert finance.post("/organizacoes/passos/1/editar", data={"title": "Ligar", "due_on": "2026-03-10", "assignee_id": ids["admin"], "version": 1}).status_code == 302
    login(app, "admin").get("/")
    waiting = lambda name: [text for kind, text in told(app, ids[name]) if "Clínica" in text]
    assert waiting("admin") == ["Próximo passo com Clínica: Ligar"], "Saving without giving it to someone else tells nobody."
    assert finance.post("/organizacoes/passos/1/editar", data={"title": "Ligar", "due_on": "2026-03-10", "assignee_id": ids["finance"], "version": 1}).status_code == 302
    assert waiting("admin") == [] == waiting("finance"), "They took it themselves."
    admin = login(app, "admin")
    assert admin.post("/organizacoes/passos/1/editar", data={"title": "Ligar", "due_on": "2026-03-10", "assignee_id": ids["admin"], "version": 2}).status_code == 302
    assert finance.post("/organizacoes/passos/1/editar", data={"title": "Ligar", "due_on": "2026-03-11", "assignee_id": ids["finance"], "version": 3}).status_code == 302
    assert admin.post("/organizacoes/passos/1/editar", data={"title": "Ligar", "due_on": "2026-03-11", "assignee_id": ids["finance"], "version": 4}).status_code == 302
    assert waiting("finance") == []
    finance.post("/organizacoes/passos/1/editar", data={"title": "Ligar", "due_on": "2026-03-11", "assignee_id": ids["admin"], "version": 4})
    assert waiting("admin") == ["Finance deu-lhe um próximo passo com Clínica: Ligar"]
    admin.post("/organizacoes/passos/1/concluir", data={"version": 5})
    assert waiting("admin") == []


# ── Reading ──

def test_opening_the_page_reads_the_notification(team):  # noqa: F811
    app, ids = team
    task_id = new_task(login(app), title="Rever o guia", assignee_id=ids["mate"])
    person, colleague = login(app, "mate"), login(app, "other")
    home = person.get("/").text
    assert "Notificações: 1 por ler" in home and "por ler" not in colleague.get("/").text
    page = person.get("/notificacoes/").text
    assert "Worker deu-lhe uma tarefa: Rever o guia" in page and f'href="/a-fazer/{task_id}"' in page and "Por ler" in page
    assert "Rever o guia" not in colleague.get("/notificacoes/").text
    assert "por ler" not in person.get(f"/a-fazer/{task_id}").text
    page = person.get("/notificacoes/").text
    assert "Rever o guia" in page and "Por ler" not in page and "Marcar tudo como lido" not in page


def test_marking_all_as_read_only_touches_your_own(team):  # noqa: F811
    app, ids = team
    client = login(app)
    for name in ("mate", "other"):
        new_task(client, title="Rever o guia", assignee_id=ids[name])
    assert login(app, "mate").post("/notificacoes/lidas").status_code == 302
    assert told(app, ids["mate"]) == [] and len(told(app, ids["mate"], unread=False)) == 1 and len(told(app, ids["other"])) == 1


def test_a_notification_is_written_in_the_language_of_the_reader(team):  # noqa: F811
    app, ids = team
    new_task(login(app), title="Rever o guia", assignee_id=ids["mate"])
    person = login(app, "mate")
    person.set_cookie("bs_language", "en")
    page = person.get("/notificacoes/").text
    assert "Worker gave you a task: Rever o guia" in page and "Tasks given to me" in page and "deu-lhe" not in page


def test_a_title_cannot_break_the_text_or_the_page(team):  # noqa: F811
    app, ids = team
    new_task(login(app), title="{name} <b>100%</b> {0}", assignee_id=ids["mate"])
    page = login(app, "mate").get("/notificacoes/").text
    assert "Worker deu-lhe uma tarefa: {name} &lt;b&gt;100%&lt;/b&gt; {0}" in page


# ── What each person wants ──

def test_a_kind_can_be_turned_off_and_on_again(team):  # noqa: F811
    app, ids = team
    person, client = login(app, "mate"), login(app)
    kinds = dict.fromkeys(Notification.KINDS, "1")
    assert person.post("/notificacoes/escolher", data={kind: "1" for kind in kinds if kind != "tarefa"}).status_code == 302
    new_task(client, title="Rever o guia", assignee_id=ids["mate"])
    assert told(app, ids["mate"]) == []
    page = person.get("/notificacoes/escolher").text
    assert page.split("<main")[1].split("</main>")[0].count(" checked") == len(kinds) - 1
    # It is a choice about notifications only: the task is where it always was.
    assert "Rever o guia" in person.get("/a-fazer/").text
    person.post("/notificacoes/escolher", data=kinds)
    new_task(client, title="Outra", assignee_id=ids["mate"])
    assert told(app, ids["mate"]) == [("tarefa", "Worker deu-lhe uma tarefa: Outra")]
    with app.app_context():
        assert Preference.query.count() == 0, "The default is not stored."


# ── Dates ──

def test_dates_are_looked_for_once_a_day_and_told_once(team, monkeypatch):  # noqa: F811
    app, ids = team
    task_id = add_task(app, ids["worker"], title="Entregar", assignee_id=ids["other"], due_on=date(2026, 3, 11))
    person = login(app, "other")
    person.get("/")
    assert told(app, ids["other"]) == []
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 11, 9))
    assert "Tarefa para 11/03/2026: Entregar" in person.get("/notificacoes/").text
    person.post("/notificacoes/lidas")
    for day in (11, 12, 13):
        monkeypatch.setattr("app.utils.now", lambda day=day: datetime(2026, 3, day, 9))
        person.get("/")
        assert told(app, ids["other"]) == [], "The same date is not told again."
    with app.app_context():
        db.session.get(Task, task_id).due_on = date(2026, 3, 14)
        db.session.commit()
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 14, 9))
    person.get("/")
    assert told(app, ids["other"]) == [("prazo", "Tarefa para 14/03/2026: Entregar")]


def test_dates_of_an_area_are_only_for_people_who_have_it(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        db.session.add(Expense(kind="empresa", description="Renda", category="instalacoes", spent_on=date(2026, 3, 1), due_on=date(2026, 3, 12), total_cents=50000, vat_cents=0, vat_rate="0",
                               status="aprovada", person_id=ids["finance"]))
        db.session.commit()
    for name in ("worker", "mate", "other", "hr", "reader", "finance", "admin"):
        login(app, name).get("/")
    bill, contract = ("prazo", "Conta a pagar até 12/03/2026: Renda"), ("prazo", "Fim do contrato")
    assert [name for name in ids if bill in told(app, ids[name])] == ["admin", "finance"]
    assert sorted(name for name in ids if contract in told(app, ids[name])) == ["admin", "hr", "reader"]


def test_what_was_told_goes_with_the_access(team):  # noqa: F811
    from app.models import AreaAccess, Organisation
    app, ids = team
    with app.app_context():
        db.session.add(AreaAccess(user_id=ids["reader"], area="comercial", level=AreaAccess.VIEW))
        org = Organisation(name="Clínica Secreta")
        db.session.add(org)
        db.session.commit()
        org_id = org.id
    assert login(app, "admin").post(f"/organizacoes/{org_id}/passos/novo", data={"title": "Ligar ao diretor", "due_on": "2026-03-20", "assignee_id": ids["reader"]}).status_code == 302
    login(app, "reader").get("/")
    task_id = new_task(login(app), title="Fica", assignee_id=ids["reader"])
    seen = told(app, ids["reader"])
    assert ("prazo", "Fim do contrato") in seen and any("Clínica Secreta" in text for _kind, text in seen)
    form = {"name": "Reader", "email": "reader@example.invalid", "active": "1", "vacation_days": "22", "color": "#3b82f6", "areas_present": "1"}
    assert login(app, "admin").post(f"/admin/utilizadores/{ids['reader']}", data=form).status_code == 302
    reader = login(app, "reader")
    page = reader.get("/notificacoes/").text
    assert "Fim do contrato" not in page and "Clínica Secreta" not in page and "Fica" in page and task_id


def test_changing_business_areas_keeps_authorised_review_notices(team):  # noqa: F811
    from test_reports import account

    app, ids = team
    admin = login(app, "admin")
    address = f"/admin/utilizadores/{ids['worker']}"
    data = account(name="Worker", email="worker@example.invalid", area_financas="editar")
    assert admin.post(address, data=data).status_code == 302
    ask(app, ids, "mate")
    assert login(app).post("/notificacoes/lidas").status_code == 302
    form = {"start": "2026-03-09T09:00", "end": "2026-03-09T17:00", "reason": "Correction example"}
    assert login(app, "mate").post("/picagens/pedir", data=form).status_code == 302
    claim(login(app, "mate"), description="Comboio para Lisboa")

    def reviews(unread):
        return [text for kind, text in told(app, ids["worker"], unread=unread) if kind == "decidir"]

    original = reviews(False)
    assert len(original) == 3 and reviews(True) == original[1:]
    assert admin.post(address, data=data | {"area_comercial": "ver"}).status_code == 302
    assert reviews(False) == original and reviews(True) == original[1:]
    assert admin.post(address, data=data | {"area_financas": "ver"}).status_code == 302
    assert reviews(False) == original[:2] and reviews(True) == original[1:2]


def test_old_notifications_are_removed(team, monkeypatch):  # noqa: F811
    app, ids = team
    new_task(login(app), title="Antiga", assignee_id=ids["mate"])
    with app.app_context():
        item = Notification.query.filter_by(user_id=ids["mate"]).one()
        item.created_at = item.created_at.replace(year=2024)
        db.session.commit()
    login(app, "mate").get("/")
    assert told(app, ids["mate"], unread=False) == []


# ── Simultaneous requests ──

def test_two_first_pages_of_the_day_at_once_tell_each_date_once(concurrent):  # noqa: F811
    app, ids = concurrent
    for title in ("Uma", "Duas", "Três"):
        add_task(app, ids["worker"], title=title, assignee_id=ids["other"], due_on=date(2026, 3, 10))
    clients = [login(app, "other") for _ in range(4)]
    assert together([lambda client=client: client.get("/") for client in clients]) == [200] * 4
    assert len(told(app, ids["other"], unread=False)) == 3


def test_a_request_and_the_page_of_the_reader_at_once(concurrent):  # noqa: F811
    app, ids = concurrent
    with app.app_context():
        assert db.session.get(User, ids["mate"]).record.manager_id == ids["worker"]
    lead, person = login(app), login(app, "mate")
    form = {"kind": "ferias", "start_date": "2026-03-16", "end_date": "2026-03-17"}
    assert together([lambda: person.post("/ferias/pedir", data=form), lambda: lead.get("/notificacoes/"), lambda: lead.post("/notificacoes/lidas")]) == [200, 302, 302]
    assert len([kind for kind, _text in told(app, ids["worker"], unread=False) if kind == "decidir"]) == 1


def test_pending_reviews_follow_a_new_team_lead_without_moving_medical_leave(team):  # noqa: F811
    from test_people import record_form
    app, ids = team
    ask(app, ids, "mate")
    ask(app, ids, "mate", kind="baixa", start=date(2026, 3, 19), end=date(2026, 3, 19))
    form = {"start": "2026-03-09T09:00", "end": "2026-03-09T17:00", "reason": "Correction example"}
    assert login(app, "mate").post("/picagens/pedir", data=form).status_code == 302

    def requests(name, unread=True):
        return {text for kind, text in told(app, ids[name], unread=unread) if kind == "decidir"}

    expected = requests("worker")
    medical = requests("admin")
    assert len(expected) == 2 and len(medical) == 1
    assert login(app).post("/notificacoes/lidas").status_code == 302
    response = login(app, "hr").post(f"/equipa/{ids['mate']}/ficha", data=record_form(manager_id=ids["other"], version=1))
    assert response.status_code == 302
    assert requests("worker", unread=False) == set()
    assert requests("other") == expected and requests("admin") == medical


def test_pending_reviews_return_to_administrators_when_a_report_leaves(team):  # noqa: F811
    from test_reports import account
    app, ids = team
    ask(app, ids, "mate")
    expected = told(app, ids["worker"])
    assert len(expected) == 1
    assert login(app, "admin").post(f"/admin/utilizadores/{ids['mate']}", data=account(active="")).status_code == 302
    assert told(app, ids["worker"], unread=False) == []
    assert [item for item in told(app, ids["admin"]) if item[0] == "decidir"] == expected


def test_review_notices_follow_manager_activation_and_respect_opt_out(team):  # noqa: F811
    from test_reports import account
    app, ids = team
    ask(app, ids, "mate")
    expected = told(app, ids["worker"])
    assert len(expected) == 1
    admin = login(app, "admin")
    address = f"/admin/utilizadores/{ids['worker']}"
    data = account(name="Worker", email="worker@example.invalid")
    assert admin.post(address, data=data | {"active": ""}).status_code == 302
    assert told(app, ids["worker"], unread=False) == []
    assert [item for item in told(app, ids["admin"]) if item[0] == "decidir"] == expected
    assert admin.post(address, data=data).status_code == 302
    assert told(app, ids["worker"]) == expected
    assert not any(kind == "decidir" for kind, _ in told(app, ids["admin"], unread=False))
    assert admin.post("/notificacoes/escolher", data={"tarefa": "1"}).status_code == 302
    assert admin.post(address, data=data | {"active": ""}).status_code == 302
    assert not any(kind == "decidir" for kind, _ in told(app, ids["admin"], unread=False))
    assert "Pedidos por aprovar" in admin.get("/ferias/").text


def test_removing_project_access_template_conversion_and_milestones_clear_stale_notices(team):  # noqa: F811
    from app.models import Milestone, Project, Task

    app, ids = team
    admin, worker = login(app, "admin"), login(app)
    with app.app_context():
        project = Project(name="Projeto Secreto", status=Project.ACTIVE, lead_id=ids["worker"],
                          members=[db.session.get(User, ids["worker"]), db.session.get(User, ids["mate"])])
        db.session.add(project)
        db.session.flush()
        milestone = Milestone(project_id=project.id, title="Entrega", due_on=date(2026, 3, 12))
        db.session.add(milestone)
        db.session.commit()
        project_id, milestone_id = project.id, milestone.id
    # Assign task, mention Mate, and trigger daily due/milestone reminders.
    task_id = new_task(worker, title="Passo reservado", project_id=project_id, assignee_id=ids["mate"], due_on="2026-03-10")
    assert worker.post(f"/a-fazer/{task_id}/comentarios", data={"body": "Olha @Mate e @Admin"}).status_code == 302
    assert login(app, "mate").get("/").status_code == 200
    assert worker.get("/").status_code == 200
    assert any("Passo reservado" in text for _kind, text in told(app, ids["mate"], unread=False))
    assert any("Entrega" in text for _kind, text in told(app, ids["worker"], unread=False))
    # Removing Mate from the project clears Mate's task/mention notices while preserving Admin's mention.
    assert worker.post(f"/projetos/{project_id}/editar", data={"name": "Projeto Secreto", "status": Project.ACTIVE, "lead_id": ids["worker"], "members": [ids["worker"]], "version": 1}).status_code == 302
    assert told(app, ids["mate"], unread=False) == []
    assert any("Passo reservado" in text for _kind, text in told(app, ids["admin"], unread=False))
    # Finishing the milestone settles its reminder; converting the project to a template clears remaining notices.
    assert worker.post(f"/projetos/marcos/{milestone_id}/concluir", data={"version": 1}).status_code == 302
    assert not any("Entrega" in text for _kind, text in told(app, ids["worker"]))
    assert worker.post(f"/projetos/{project_id}/editar", data={"name": "Projeto Secreto", "status": Project.TEMPLATE, "lead_id": ids["worker"], "members": [ids["worker"]], "version": 2}).status_code == 302
    assert not any("Passo reservado" in text for _kind, text in told(app, ids["admin"], unread=False))
    # Reassigning a projectless task away from Mate also clears Mate's notices.
    solo_id = new_task(worker, title="Solo reservado", assignee_id=ids["mate"], due_on="2026-03-10")
    assert worker.post(f"/a-fazer/{solo_id}/comentarios", data={"body": "Ver @Mate"}).status_code == 302
    assert any("Solo reservado" in text for _kind, text in told(app, ids["mate"], unread=False))
    assert worker.post(f"/a-fazer/{solo_id}/editar", data={"title": "Solo reservado", "status": Task.TODO, "priority": "normal", "assignee_id": ids["other"], "version": 1}).status_code == 302
    assert not any("Solo reservado" in text for _kind, text in told(app, ids["mate"], unread=False))


def test_settling_or_removing_business_and_people_records_clears_their_date_notices(team):  # noqa: F811
    from app.models import (Charge, Equipment, EquipmentLoan, Expense, FollowUp, Grant, GrantDeadline, Invoice,
                            Organisation, OrganisationFile, Plan, StaffChecklist, StaffStep, StoredFile, Subscription,
                            SubscriptionChange, Training)

    app, ids = team
    admin, hr = login(app, "admin"), login(app, "hr")
    with app.app_context():
        org = Organisation(name="Hospital Norte", kind="cliente")
        plan = Plan(name="Plano Base", monthly_cents=10000)
        grant = Grant(name="Bolsa Norte", funder="FCT", starts_on=date(2026, 1, 1), ends_on=date(2026, 12, 31))
        equip = Equipment(kind="portatil", name="Portátil X", serial="SN-X")
        db.session.add_all([org, plan, grant, equip])
        db.session.flush()
        stored = StoredFile(name="contrato.pdf", content_type="application/pdf", data=b"%PDF-1.4\n", size=9, uploaded_by_id=ids["admin"])
        db.session.add(stored)
        db.session.flush()
        org_file = OrganisationFile(organisation_id=org.id, kind="contrato", file_id=stored.id, expires_on=date(2026, 3, 20))
        step = FollowUp(organisation_id=org.id, title="Confirmar proposta", due_on=date(2026, 3, 10), assignee_id=ids["admin"])
        sub = Subscription(organisation_id=org.id, term_months=12, notice_days=30, payment_days=15, charged_until=date(2026, 3, 10))
        db.session.add_all([org_file, step, sub])
        db.session.flush()
        db.session.add(SubscriptionChange(subscription_id=sub.id, action=SubscriptionChange.START, effective_on=date(2025, 4, 1),
                                          plan_id=plan.id, quantity=1, unit_cents=10000, discount_points=0, interval="mensal",
                                          amount_cents=10000, actor_id=ids["admin"]))
        charge = Charge(subscription_id=sub.id, period_start=date(2026, 2, 1), period_end=date(2026, 2, 28), due_on=date(2026, 2, 16), amount_cents=10000)
        inv = Invoice(number="FT 2026/1", organisation_id=org.id, issued_on=date(2026, 2, 1), due_on=date(2026, 2, 20),
                      net_cents=10000, vat_rate="23", vat_cents=2300, total_cents=12300)
        bill = Expense(kind=Expense.COMPANY, person_id=ids["admin"], description="Alojamento", category="software",
                       spent_on=date(2026, 3, 1), due_on=date(2026, 3, 12), total_cents=5000, vat_rate="23", vat_cents=935, status=Expense.APPROVED)
        deadline = GrantDeadline(grant_id=grant.id, title="Relatório intercalar", due_on=date(2026, 3, 15))
        training = Training(user_id=ids["mate"], title="Segurança Clínica", provider="IPQ", done_on=date(2025, 3, 1), expires_on=date(2026, 4, 1))
        checklist = StaffChecklist(user_id=ids["mate"], kind=StaffChecklist.JOINING, due_on=date(2026, 3, 1), created_by_id=ids["hr"],
                                   steps=[StaffStep(title="Entregar chave")])
        db.session.get(User, ids["other"]).active = False
        loan = EquipmentLoan(equipment_id=equip.id, user_id=ids["other"], from_on=date(2026, 1, 1))
        db.session.add_all([charge, inv, bill, deadline, training, checklist, loan])
        db.session.commit()
        ids |= {"org": org.id, "file": org_file.id, "sub": sub.id, "charge": charge.id, "inv": inv.id, "bill": bill.id,
                "deadline": deadline.id, "training": training.id, "step": checklist.steps[0].id, "equip": equip.id, "loan": loan.id}
    assert admin.get("/").status_code == 200 and hr.get("/").status_code == 200 and login(app, "mate").get("/").status_code == 200

    def unread(name, fragment):
        return any(fragment in text for _kind, text in told(app, ids[name]))

    def overdue():
        return {text for _kind, text in told(app, ids["admin"]) if "subscrição de Hospital Norte" in text}

    # The first visit also creates the outstanding monthly charges from April 2025 through January 2026.
    outstanding = overdue()
    february = "Por receber desde 16/02/2026: subscrição de Hospital Norte"
    assert len(outstanding) == 11 and february in outstanding
    assert unread("admin", "contrato.pdf") and unread("admin", "renova em")
    assert unread("admin", "FT 2026/1") and unread("admin", "Alojamento") and unread("admin", "Relatório intercalar")
    assert unread("mate", "Segurança Clínica") and unread("hr", "Segurança Clínica") and unread("hr", "Lista de entrada") and unread("hr", "Portátil X")

    assert admin.post(f"/organizacoes/ficheiros/{ids['file']}/apagar").status_code == 302
    assert admin.post(f"/subscricoes/{ids['sub']}/renovacao?data=2026-04-01", data={"version": 1}).status_code == 302
    assert admin.post(f"/subscricoes/pagamentos/{ids['charge']}/recebido", data={"version": 1}).status_code == 302
    assert admin.post(f"/faturas/{ids['inv']}/anular", data={"version": 1}).status_code == 302
    assert admin.post(f"/despesas/{ids['bill']}/pagamento", data={"version": 1, "paid_on": "2026-03-10"}).status_code == 302
    assert admin.post(f"/financas/prazos/{ids['deadline']}/concluir", data={"version": 1}).status_code == 302
    assert hr.post(f"/equipa/formacao/{ids['training']}/apagar", data={"version": 1}).status_code == 302
    assert hr.post(f"/equipa/passos/{ids['step']}", data={"done": "1"}).status_code == 302
    assert hr.post(f"/equipamento/{ids['equip']}/receber", data={"loan_id": ids["loan"], "until_on": "2026-03-10"}).status_code == 302

    assert overdue() == outstanding - {february}
    for who, fragment in (("admin", "contrato.pdf"), ("admin", "renova em"),
                          ("admin", "FT 2026/1"), ("admin", "Alojamento"), ("admin", "Relatório intercalar"),
                          ("mate", "Segurança Clínica"), ("hr", "Segurança Clínica"), ("hr", "Lista de entrada"), ("hr", "Portátil X")):
        assert not unread(who, fragment), (who, fragment)


def test_admin_demotion_and_project_merge_clear_inaccessible_or_stale_notices(team):  # noqa: F811
    from test_reports import account
    from app.models import Milestone, Project

    app, ids = team
    admin, worker = login(app, "admin"), login(app)
    with app.app_context():
        second_admin = User(name="Boss Two", email="boss2@example.invalid", is_admin=True)
        second_admin.set_password("synthetic-password-123")
        db.session.add(second_admin)
        db.session.flush()
        second_id = second_admin.id
        member_project = Project(name="Projeto Comum", status=Project.ACTIVE, lead_id=ids["worker"],
                                 members=[db.session.get(User, ids["worker"]), second_admin])
        private_project = Project(name="Projeto Privado", status=Project.ACTIVE, lead_id=ids["worker"],
                                  members=[db.session.get(User, ids["worker"])])
        template = Project(name="Modelo Base", status=Project.TEMPLATE, lead_id=ids["admin"],
                           members=[db.session.get(User, ids["admin"])])
        other_project = Project(name="Projeto Antigo", status=Project.ACTIVE, lead_id=ids["mate"],
                                members=[db.session.get(User, ids["mate"])])
        db.session.add_all([member_project, private_project, template, other_project])
        db.session.flush()
        milestone = Milestone(project_id=other_project.id, title="Marco Antigo", due_on=date(2026, 3, 12))
        db.session.add(milestone)
        db.session.commit()
        member_pid, private_pid, template_id, other_pid = member_project.id, private_project.id, template.id, other_project.id

    # Mention Boss Two on both a project they belong to and one they do not belong to.
    t_member = new_task(worker, title="Tarefa Comum", project_id=member_pid, assignee_id=ids["worker"])
    t_private = new_task(worker, title="Tarefa Privada", project_id=private_pid, assignee_id=ids["worker"])
    t_other = new_task(login(app, "mate"), title="Tarefa Antiga", project_id=other_pid, assignee_id=ids["mate"], due_on="2026-03-10")
    assert worker.post(f"/a-fazer/{t_member}/comentarios", data={"body": "Ver @Boss Two"}).status_code == 302
    assert worker.post(f"/a-fazer/{t_private}/comentarios", data={"body": "Ver @Boss Two"}).status_code == 302
    assert login(app, "mate").get("/").status_code == 200
    assert any("Tarefa Privada" in text for _k, text in told(app, second_id, unread=False))
    assert any("Tarefa Comum" in text for _k, text in told(app, second_id, unread=False))
    assert any("Marco Antigo" in text for _k, text in told(app, ids["mate"], unread=False))

    # Demoting Boss Two removes the mention on the non-member project while keeping the member project mention.
    assert admin.post(f"/admin/utilizadores/{second_id}", data=account(name="Boss Two", email="boss2@example.invalid", is_admin="")).status_code == 302
    assert not any("Tarefa Privada" in text for _k, text in told(app, second_id, unread=False))
    assert any("Tarefa Comum" in text for _k, text in told(app, second_id, unread=False))

    # Merging Projeto Antigo into Modelo Base clears Mate's milestone and task notices.
    assert admin.post(f"/projetos/{template_id}/juntar", data={"other_id": other_pid, "confirmed": "1", "version": 1}).status_code == 302
    assert not any("Marco Antigo" in text or "Tarefa Antiga" in text for _k, text in told(app, ids["mate"], unread=False))


def test_announcement_deletion_preserves_training_notices_and_people_document_settlements(team):  # noqa: F811
    from app.models import Announcement, Document, DocumentEdition, StaffRecord, Training
    from test_people import record_form

    app, ids = team
    hr, mate = login(app, "hr"), login(app, "mate")
    with app.app_context():
        other = db.session.get(User, ids["other"])
        other.active = False
        record = StaffRecord.query.filter_by(user_id=ids["mate"]).first()
        record.manager_id = other.id
        record.contract = "certo"
        record.starts_on = date(2025, 1, 1)
        record.contract_ends_on = date(2026, 4, 1)
        record.probation_ends_on = date(2026, 3, 20)
        training = Training(user_id=ids["mate"], title="Boas Práticas", provider="IPQ", done_on=date(2025, 3, 1), expires_on=date(2026, 4, 1))
        announcement = Announcement(title="Aviso geral", body="Texto", starts_on=date(2026, 3, 1), ends_on=date(2026, 3, 20), created_by_id=ids["hr"])
        doc = Document(title="Manual interno", needs_reading=True)
        db.session.add_all([training, announcement, doc])
        db.session.flush()
        db.session.add(DocumentEdition(document_id=doc.id, number=1, body="Texto obrigatório", published_by_id=ids["hr"]))
        db.session.commit()
        ann_id, doc_id, rec_ver = announcement.id, doc.id, record.version

    assert hr.get("/").status_code == 200 and mate.get("/").status_code == 200
    assert any("Boas Práticas" in text for _k, text in told(app, ids["mate"]))
    assert any("Manual interno" in text for _k, text in told(app, ids["mate"]))
    assert any("Fim do contrato" in text for _k, text in told(app, ids["hr"]))
    assert any("período experimental" in text for _k, text in told(app, ids["hr"]))
    assert any("não tem conta ativa" in text for _k, text in told(app, ids["hr"]))

    # Deleting an announcement with the same numeric ID must not erase training/certificate notices.
    assert hr.post(f"/equipa/avisos/{ann_id}/apagar", data={"version": 1}).status_code == 302
    assert any("Boas Práticas" in text for _k, text in told(app, ids["mate"]))
    assert any("Boas Práticas" in text for _k, text in told(app, ids["hr"]))

    # Confirming a document with next=/ settles the reader's unread document notice immediately.
    assert mate.post(f"/documentos/{doc_id}/confirmar", data={"edition": 1, "next": "/"}).status_code == 302
    assert not any("Manual interno" in text for _k, text in told(app, ids["mate"]))

    # Updating manager, contract end and probation settles the resolved HR notices.
    assert hr.post(f"/equipa/{ids['mate']}/ficha", data=record_form(
        manager_id=ids["worker"], contract="semtermo", starts_on="2025-01-01", contract_ends_on="", probation_ends_on="", version=rec_ver,
    )).status_code == 302
    assert not any("Fim do contrato" in text or "período experimental" in text or "não tem conta ativa" in text for _k, text in told(app, ids["hr"]))


def test_confirming_month_and_postponing_or_renewing_deadlines_settle_notices_immediately(team):  # noqa: F811
    from datetime import timezone
    from app.models import FollowUp, Grant, GrantDeadline, Invoice, Milestone, Organisation, Project, Training, WorkSession

    app, ids = team
    admin, mate, hr, finance = login(app, "admin"), login(app, "mate"), login(app, "hr"), login(app, "finance")
    with app.app_context():
        # Month confirmation + reopened notice for February 2026 (today in fixture is 2026-03-10).
        db.session.add(WorkSession(user_id=ids["mate"], start=datetime(2026, 2, 10, 9, tzinfo=timezone.utc), end=datetime(2026, 2, 10, 17, tzinfo=timezone.utc)))
        # Expiring certificate that will be renewed by a newer entry of the same course.
        tr = Training(user_id=ids["mate"], title="ISO 13485", provider="APCER", done_on=date(2025, 3, 1), expires_on=date(2026, 4, 1))
        # Grant deadline, company bill, overdue invoice, milestone, follow-up, task due today.
        grant = Grant(name="PRR", funder="ANI", starts_on=date(2026, 1, 1), ends_on=date(2027, 12, 31))
        org = Organisation(name="Hospital Norte")
        proj = Project(name="Projeto Alfa", status=Project.ACTIVE, lead_id=ids["admin"], members=[db.session.get(User, ids["admin"]), db.session.get(User, ids["mate"])])
        db.session.add_all([tr, grant, org, proj])
        db.session.flush()
        deadline = GrantDeadline(grant_id=grant.id, title="Relatório intercalar", due_on=date(2026, 3, 25))
        bill = Expense(kind=Expense.COMPANY, description="Aluguer servidor", category="software", spent_on=date(2026, 3, 1), due_on=date(2026, 3, 12), total_cents=10000, vat_cents=0, vat_rate="0", status=Expense.APPROVED, person_id=ids["finance"])
        inv = Invoice(number="FT 2026/99", organisation_id=org.id, issued_on=date(2026, 2, 1), due_on=date(2026, 3, 5), net_cents=10000, vat_rate="0", vat_cents=0, total_cents=10000, paid_cents=0)
        ms = Milestone(project_id=proj.id, title="Entrega v1", due_on=date(2026, 3, 14))
        step = FollowUp(organisation_id=org.id, title="Confirmar proposta", due_on=date(2026, 3, 10), assignee_id=ids["admin"])
        task = Task(title="Rever contrato", project_id=proj.id, assignee_id=ids["mate"], created_by_id=ids["admin"], due_on=date(2026, 3, 10))
        db.session.add_all([deadline, bill, inv, ms, step, task])
        db.session.commit()
        deadline_id, bill_id, inv_id, ms_id, step_id, task_id, org_id, proj_id = deadline.id, bill.id, inv.id, ms.id, step.id, task.id, org.id, proj.id

    # Trigger daily notices for all actors.
    for client in (admin, mate, hr, finance):
        assert client.get("/").status_code == 200
    assert any("02/2026" in text for _k, text in told(app, ids["mate"]))
    assert any("ISO 13485" in text for _k, text in told(app, ids["mate"])) and any("ISO 13485" in text for _k, text in told(app, ids["hr"]))
    assert any("Relatório intercalar" in text for _k, text in told(app, ids["finance"]))
    assert any("Aluguer servidor" in text for _k, text in told(app, ids["finance"]))
    assert any("FT 2026/99" in text for _k, text in told(app, ids["finance"]))
    assert any("Entrega v1" in text for _k, text in told(app, ids["admin"]))
    assert any("Confirmar proposta" in text for _k, text in told(app, ids["admin"]))
    assert any("Rever contrato" in text for _k, text in told(app, ids["mate"]))

    # Confirm -> reopen -> confirm again: both month: and reopened: notices settle immediately.
    assert mate.post("/picagens/folha/confirmar", data={"mes": "2026-02"}).status_code == 302
    assert not any("02/2026" in text for _k, text in told(app, ids["mate"]))
    assert admin.post("/picagens/folha/reabrir", data={"mes": "2026-02", "user": ids["mate"], "version": 1}).status_code == 302
    assert any("02/2026" in text for _k, text in told(app, ids["mate"]))
    assert mate.post("/picagens/folha/confirmar", data={"mes": "2026-02", "version": 2}).status_code == 302
    assert not any("02/2026" in text for _k, text in told(app, ids["mate"]))

    # Renewing the certificate settles the superseded expiring training/certificate notices.
    assert mate.post(f"/equipa/{ids['mate']}/formacao/nova", data={"title": "ISO 13485", "provider": "APCER", "done_on": "2026-03-09", "expires_on": "2027-03-09"}).status_code == 302
    assert not any("ISO 13485" in text for _k, text in told(app, ids["mate"]))
    assert not any("ISO 13485" in text for _k, text in told(app, ids["hr"]))

    # Postponing deadline, bill, invoice, milestone, follow-up and task settles each notice right away.
    assert finance.post(f"/financas/prazos/{deadline_id}/editar", data={"title": "Relatório intercalar", "due_on": "2026-06-01", "version": 1}).status_code == 302
    assert not any("Relatório intercalar" in text for _k, text in told(app, ids["finance"]))
    assert finance.post(f"/despesas/empresa/{bill_id}/editar", data={"description": "Aluguer servidor", "supplier": "", "category": "software", "spent_on": "2026-03-01", "due_on": "2026-04-20", "total": "100,00", "vat_rate": "0", "version": 1}).status_code == 302
    assert not any("Aluguer servidor" in text for _k, text in told(app, ids["finance"]))
    assert finance.post(f"/faturas/{inv_id}/editar", data={"number": "FT 2026/99", "organisation_id": org_id, "issued_on": "2026-02-01", "due_on": "2026-03-31", "net": "100,00", "vat_rate": "0", "version": 1}).status_code == 302
    assert not any("FT 2026/99" in text for _k, text in told(app, ids["finance"]))
    assert admin.post(f"/projetos/marcos/{ms_id}/editar", data={"title": "Entrega v1", "due_on": "2026-04-20", "version": 1}).status_code == 302
    assert not any("Entrega v1" in text for _k, text in told(app, ids["admin"]))
    assert admin.post(f"/organizacoes/passos/{step_id}/editar", data={"title": "Confirmar proposta", "due_on": "2026-03-25", "assignee_id": ids["admin"], "version": 1}).status_code == 302
    assert not any("Confirmar proposta" in text for _k, text in told(app, ids["admin"]))
    assert mate.post(f"/a-fazer/{task_id}/editar", data={"title": "Rever contrato", "project_id": proj_id, "assignee_id": ids["mate"], "status": "porfazer", "priority": "normal", "due_on": "2026-03-25", "version": 1}).status_code == 302
    assert not any("Rever contrato" in text for _k, text in told(app, ids["mate"]))


def test_group_invites_and_daily_reminders_batch_preferences_and_writes(team):  # noqa: F811
    app, ids = team
    day = date(2026, 3, 10)
    tasks = [add_task(app, ids["worker"], title=f"Tarefa {i}", assignee_id=ids["other"], due_on=day) for i in range(5)]
    add_task(app, ids["worker"], assignee_id=ids["mate"], due_on=day)
    with app.app_context():
        mate, worker, other, reader = (db.session.get(User, ids[name]) for name in ("mate", "worker", "other", "reader"))
        reader.active = False
        notices.choose(mate, Preference.QUIET, [Notification.EVENT, Notification.DATE])
        notices.choose(other, Preference.QUIET, [Notification.TASK])
        db.session.flush()
        reads, writes = [], []

        def observe(_conn, _cursor, statement, *_args):
            if "FROM user_preference" in statement:
                reads.append(1)
            if "INSERT INTO notification" in statement:
                writes.append(1)

        event.listen(db.engine, "before_cursor_execute", observe)
        try:
            notices.tell([mate, worker, other, worker, reader, None], Notification.EVENT, "event:1", "Reunião", "calendar.show_event", {"event_id": 1})
            coming.look(other, day)
        finally:
            event.remove(db.engine, "before_cursor_execute", observe)
        coming.look(mate, day)
        assert sorted(db.session.scalars(db.select(Notification.user_id).filter_by(kind=Notification.EVENT))) == sorted([ids["worker"], ids["other"]])
        dated = Notification.query.filter_by(kind=Notification.DATE).all()
        assert {item.place["task_id"] for item in dated} == set(tasks)
        assert all(item.user_id == ids["other"] for item in dated)
        assert (len(reads), len(writes)) == (2, 2)


def test_unread_badge_builds_only_links_for_the_current_page(team, monkeypatch):  # noqa: F811
    app, ids = team
    author, reader = login(app), login(app, "mate")
    first = new_task(author, title="Primeira", assignee_id=ids["mate"])
    second = new_task(author, title="Segunda", assignee_id=ids["mate"])
    create_event(app, author, title="Reunião", guests=[ids["mate"]])
    built, address = [], notices.address

    def track(item):
        built.append(item.endpoint)
        return address(item)

    monkeypatch.setattr(notices, "address", track)
    assert "Notificações: 3 por ler" in reader.get("/perfil").text
    assert built == []
    assert "Notificações: 2 por ler" in reader.get(f"/a-fazer/{first}").text
    assert built and set(built) == {"todo.show"}
    assert "Notificações: 1 por ler" in reader.get(f"/a-fazer/{second}").text
    assert told(app, ids["mate"]) == [("evento", "Convite de Worker: Reunião")]
