"""Assigned tasks: access, status, repetition, comments, checklist and timer."""
import threading
from datetime import date, datetime, timedelta, timezone

import pytest

from app import db
from app.models import ChecklistItem, Project, RecordChange, Task, TaskComment, TaskEntry, TaskMention, Timer, User
from app.services import todo

from test_customers import version
from test_projects import DAY, words, work  # noqa: F401
from test_resilience import login, staff  # noqa: F401


def task_form(**values):
    return {"title": "Rever", "project_id": "", "assignee_id": "", "due_on": "", "status": "porfazer", "priority": "normal", "estimate": "", "repeats": "", "description": "", **{name: str(value) for name, value in values.items()}}


def add_task(app, creator, **values):
    with app.app_context():
        task = Task(**{"title": "Rever", "created_by_id": creator, **values})
        db.session.add(task)
        db.session.commit()
        return task.id


def new_task(client, **values):
    response = client.post("/a-fazer/nova", data=task_form(**values))
    assert response.status_code == 302, response.text
    return int(response.location.split("/")[-1].split("#")[0])


# ── Access ──

def test_task_access_follows_the_project_or_the_people_on_it(work):  # noqa: F811
    app, ids = work
    inside = add_task(app, ids["worker"], title="Do projeto", project_id=ids["portal"])
    outside = add_task(app, ids["worker"], title="Avulsa", assignee_id=ids["other"])
    for name, sees_inside, sees_outside in (("worker", True, True), ("mate", True, False), ("other", False, True), ("finance", False, False), ("admin", True, True)):
        client = login(app, name)
        listed = client.get("/a-fazer/?pessoa=todas").text
        for task_id, title, seen in ((inside, "Do projeto", sees_inside), (outside, "Avulsa", sees_outside)):
            assert (title in listed) == seen, (name, title)
            assert client.get(f"/a-fazer/{task_id}").status_code == (200 if seen else 403)
            if not seen:
                for path, data in (("editar", task_form()), ("estado", {"status": "feito", "version": 1}), ("comentarios", {"body": "X"}), ("pontos", {"title": "X"}), ("temporizador", {}), ("apagar", {"version": 1})):
                    assert client.post(f"/a-fazer/{task_id}/{path}", data=data).status_code == 403, (name, path)
        # Looking at someone else's list only shows what the reader may open anyway.
        assert ("Avulsa" in client.get(f"/a-fazer/?pessoa={ids['other']}").text) == (name in ("other", "admin"))
    assert login(app).get("/a-fazer/9999").status_code == 404 and login(app).get("/a-fazer/?pessoa=abc&projeto=x&prioridade=y").status_code == 200


def test_parts_of_a_hidden_task_cannot_be_reached_by_number(work):  # noqa: F811
    app, ids = work
    task_id = add_task(app, ids["worker"], project_id=ids["portal"], checklist=[ChecklistItem(title="Passo")])
    with app.app_context():
        db.session.add(TaskComment(task_id=task_id, author_id=ids["worker"], body="Segredo"))
        db.session.commit()
    outsider, mate = login(app, "other"), login(app, "mate")
    for path in ("/a-fazer/pontos/1", "/a-fazer/pontos/1/apagar", "/a-fazer/comentarios/1/apagar"):
        assert outsider.post(path, data={"done": "1"}).status_code == 403
    assert mate.post("/a-fazer/comentarios/1/apagar").status_code == 403, "Only the author or an administrator removes a comment."
    assert mate.post("/a-fazer/pontos/1", data={"done": "1"}).status_code == 302
    with app.app_context():
        assert db.session.get(ChecklistItem, 1).done is True and TaskComment.query.count() == 1
    assert login(app, "admin").post("/a-fazer/comentarios/1/apagar").status_code == 302


def test_only_the_lead_brings_new_people_in_by_giving_them_a_task(work):  # noqa: F811
    app, ids = work
    form = {"project_id": ids["portal"], "assignee_id": ids["other"]}
    response = login(app, "mate").post("/a-fazer/nova", data=task_form(**form))
    assert response.status_code == 400 and "Other não faz parte deste projeto." in response.text
    response = login(app).post("/a-fazer/nova", data=task_form(**form), follow_redirects=True)
    assert "Other passou a fazer parte do projeto." in response.text
    assert login(app, "other").get(f"/projetos/{ids['portal']}").status_code == 200
    # Without a project a task can go to anyone.
    task_id = new_task(login(app, "mate"), assignee_id=ids["finance"])
    assert login(app, "finance").get(f"/a-fazer/{task_id}").status_code == 200


@pytest.mark.parametrize("wrong", [{"title": " "}, {"title": "x" * 201}, {"due_on": "2026-02-30"}, {"status": "talvez"}, {"priority": ""}, {"repeats": "diaria"}, {"repeats": "nunca", "due_on": "2026-03-10"},
                                   {"estimate": "1:99"}, {"estimate": "-1"}, {"estimate": "nan"}, {"assignee_id": "9999"}, {"project_id": "9999"}, {"description": "x" * 4001}])
def test_invalid_task_is_refused(work, wrong):  # noqa: F811
    app, _ids = work
    response = login(app).post("/a-fazer/nova", data=task_form(**wrong))
    assert response.status_code == 400 and "field-error" in response.text
    with app.app_context():
        assert Task.query.count() == 0


def test_a_project_the_person_is_not_in_is_not_accepted(work):  # noqa: F811
    app, ids = work
    assert login(app, "other").post("/a-fazer/nova", data=task_form(project_id=ids["portal"])).status_code == 400


# ── Status and repetition ──

def test_status_moves_and_conflicts(work):  # noqa: F811
    app, ids = work
    task_id = add_task(app, ids["worker"], project_id=ids["portal"], due_on=date(2026, 3, 9))
    client, address = login(app), f"/a-fazer/{task_id}/estado"
    assert client.post(address, data={"status": "perdida", "version": 1}).status_code == 400
    assert client.post(address, data={"status": "feito", "version": 1, "next": "/a-fazer/"}).location == "/a-fazer/"
    assert client.post(address, data={"status": "emcurso", "version": 1}).status_code == 409
    assert client.post(address, data={"status": "feito", "version": 2, "next": "https://example.org/"}).location.endswith(f"/a-fazer/{task_id}")
    with app.app_context():
        assert db.session.get(Task, task_id).done_at is not None
    assert "Rever" in client.get("/a-fazer/?pessoa=todas&estado=feito").text
    assert client.post(address, data={"status": "espera", "version": version(app, Task, task_id)}).status_code == 302
    with app.app_context():
        task = db.session.get(Task, task_id)
        assert (task.status, task.done_at) == ("espera", None)
        assert [item.changes["status"] for item in RecordChange.query.filter_by(kind="task").order_by(RecordChange.id)] == [["porfazer", "feito"], ["feito", "espera"]]


@pytest.mark.parametrize("repeats, due_on, repeat_day, expected", [
    ("diaria", date(2026, 3, 10), 10, date(2026, 3, 11)),
    ("diaria", date(2026, 3, 13), 13, date(2026, 3, 16)),  # Friday to Monday.
    ("diaria", date(2026, 4, 2), 2, date(2026, 4, 6)),  # Over Good Friday and the weekend.
    ("semanal", date(2026, 3, 9), 9, date(2026, 3, 16)),
    ("semanal", date(2026, 3, 3), 3, date(2026, 3, 17)),  # A week late: today's turn is skipped, not created already late.
    ("quinzenal", date(2026, 3, 20), 20, date(2026, 4, 3)),
    ("mensal", date(2026, 2, 28), 31, date(2026, 3, 31)),  # The last day of the month comes back.
    ("mensal", date(2025, 11, 10), 10, date(2026, 4, 10)),
    ("trimestral", date(2026, 3, 31), 31, date(2026, 6, 30)),
    ("anual", date(2024, 2, 29), 29, date(2027, 2, 28)),
])
def test_next_date_of_a_repetition(repeats, due_on, repeat_day, expected):
    assert todo.next_date(Task(repeats=repeats, due_on=due_on, repeat_day=repeat_day), DAY) == expected


def test_finishing_a_repeating_task_creates_the_next_only_once(work):  # noqa: F811
    app, ids = work
    client = login(app)
    task_id = new_task(client, project_id=ids["portal"], assignee_id=ids["mate"], due_on="2026-03-31", repeats="mensal", estimate="1:30", priority="alta")
    with app.app_context():
        db.session.add(ChecklistItem(task_id=task_id, title="Passo", done=True))
        db.session.commit()
    response = client.post(f"/a-fazer/{task_id}/estado", data={"status": "feito", "version": 1}, follow_redirects=True)
    assert "A próxima ficou para 30/04/2026." in response.text
    with app.app_context():
        first, second = Task.query.order_by(Task.id)
        assert (first.repeats, second.repeats, second.repeat_day, second.status, second.assignee_id, second.estimate_hours, second.priority) == (None, "mensal", 31, "porfazer", ids["mate"], 1.5, "alta")
        assert [(item.title, item.done) for item in second.checklist] == [("Passo", False)]
        next_id = second.id
    for status in ("porfazer", "feito"):
        assert client.post(f"/a-fazer/{task_id}/estado", data={"status": status, "version": version(app, Task, task_id)}).status_code == 302
    with app.app_context():
        assert Task.query.count() == 2
    # Editing another field keeps the 31st, and a new date starts a new rhythm.
    form = task_form(project_id=ids["portal"], assignee_id=ids["mate"], repeats="mensal", title="Rever mais")
    assert client.post(f"/a-fazer/{next_id}/editar", data={**form, "due_on": "2026-04-30", "version": 1}).status_code == 302
    with app.app_context():
        assert db.session.get(Task, next_id).repeat_day == 31
    assert client.post(f"/a-fazer/{next_id}/editar", data={**form, "due_on": "2026-04-15", "version": 2}).status_code == 302
    with app.app_context():
        assert db.session.get(Task, next_id).repeat_day == 15


# ── Comments ──

@pytest.mark.parametrize("body, called", [
    ("@Ana Sousa vê isto", {"Ana Sousa"}), ("@ana sousa", {"Ana Sousa"}), ("@Ana", set()), ("(@Rui), obrigado", {"Rui Pão"}), ("@rui pao!", {"Rui Pão"}),
    ("ana@rui.pt", set()), ("@Ruivo", set()), ("Rui", set()), ("@Ana Sousa e @Ana Melo", {"Ana Sousa", "Ana Melo"}),
])
def test_who_a_comment_calls(body, called):
    people = [User(name=name) for name in ("Ana Sousa", "Ana Melo", "Rui Pão")]
    assert {person.name for person in todo.mentioned(body, people)} == called


def test_a_mention_waits_on_the_home_page_until_it_is_read(work):  # noqa: F811
    app, ids = work
    task_id = add_task(app, ids["worker"], title="Rever a proposta", project_id=ids["portal"])
    client, mate = login(app), login(app, "mate")
    response = client.post(f"/a-fazer/{task_id}/comentarios", data={"body": "@mate consegues ver? @other @Worker <script>x</script>"}, follow_redirects=True)
    assert "Comentário guardado. Avisámos mate." in response.text and "&lt;script&gt;x" in response.text and "<script>x" not in response.text
    with app.app_context():
        assert [item.user_id for item in TaskMention.query] == [ids["mate"]], "Neither the author nor someone who cannot open the task."
    assert "Comentários para si" in mate.get("/").text and "Comentários para si" not in client.get("/").text and "Comentários para si" not in login(app, "other").get("/").text
    assert mate.get(f"/a-fazer/{task_id}").status_code == 200
    assert "Comentários para si" not in mate.get("/").text
    for body in ("", "   ", "x" * 4001):
        assert "Escreva um comentário até 4000 caracteres." in client.post(f"/a-fazer/{task_id}/comentarios", data={"body": body}, follow_redirects=True).text


def test_someone_who_left_the_project_is_no_longer_called(work):  # noqa: F811
    app, ids = work
    task_id = add_task(app, ids["worker"], project_id=ids["portal"])
    login(app).post(f"/a-fazer/{task_id}/comentarios", data={"body": "@mate"})
    with app.app_context():
        db.session.get(Project, ids["portal"]).members = [db.session.get(User, ids["worker"])]
        db.session.commit()
    assert "Comentários para si" not in login(app, "mate").get("/").text


# ── Checklist ──

def test_checklist_accepts_a_pasted_list(work):  # noqa: F811
    app, ids = work
    task_id = add_task(app, ids["worker"])
    client, address = login(app), f"/a-fazer/{task_id}/pontos"
    assert client.post(address, data={"title": "- Um\r\n* Dois\n\n  • Três \n"}).status_code == 302
    with app.app_context():
        assert [item.title for item in ChecklistItem.query.order_by(ChecklistItem.id)] == ["Um", "Dois", "Três"]
    for title in ("", "\n - \n", "x" * 201, "\n".join("abc" for _number in range(98))):
        assert "Escreva um ponto por linha" in client.post(address, data={"title": title}, follow_redirects=True).text
    # Asking for the same state twice changes nothing, so two people ticking at once agree.
    for _again in range(2):
        assert client.post("/a-fazer/pontos/1", data={"done": "1"}).status_code == 302
    assert "1/3" in client.get("/a-fazer/?pessoa=todas").text
    assert client.post("/a-fazer/pontos/1/apagar").status_code == 302 and client.post("/a-fazer/pontos/1/apagar").status_code == 404


# ── Timer ──

def _clock(monkeypatch, moment):
    monkeypatch.setattr("app.services.todo.utc_now", lambda: moment)


def test_timer_adds_the_time_to_one_record_per_day(work, monkeypatch):  # noqa: F811
    app, ids = work
    first, second = add_task(app, ids["worker"], title="Primeira", project_id=ids["portal"]), add_task(app, ids["worker"], title="Segunda")
    client, start = login(app), datetime(2026, 3, 10, 9, tzinfo=timezone.utc)

    def begins(moment):
        with app.app_context():
            db.session.get(Timer, ids["worker"]).started_at = moment
            db.session.commit()

    assert "A contar o tempo em «Primeira»." in client.post(f"/a-fazer/{first}/temporizador", follow_redirects=True).text
    begins(start)
    with app.app_context():
        assert db.session.get(Task, first).status == "emcurso"
    assert "Primeira" in client.get("/calendario/").text and "Parar" in client.get("/calendario/").text
    # Starting another task stops this one.
    _clock(monkeypatch, start + timedelta(minutes=90))
    assert "1h30 registados em «Primeira»." in client.post(f"/a-fazer/{second}/temporizador", follow_redirects=True).text
    begins(start + timedelta(minutes=90))
    _clock(monkeypatch, start + timedelta(minutes=90, seconds=20))
    assert "Passou menos de um minuto" in client.post("/a-fazer/temporizador/parar", follow_redirects=True).text
    assert "O temporizador já estava parado." in client.post("/a-fazer/temporizador/parar", follow_redirects=True).text
    client.post(f"/a-fazer/{first}/temporizador")
    begins(start + timedelta(hours=3))
    _clock(monkeypatch, start + timedelta(hours=3, minutes=15))
    client.post("/a-fazer/temporizador/parar")
    with app.app_context():
        entry = TaskEntry.query.one()
        assert (entry.task_id, entry.project_id, entry.title, entry.date, round(entry.hours, 2), entry.user_id) == (first, ids["portal"], "Primeira", DAY, 1.75, ids["worker"])


def test_forgotten_timer_asks_for_the_right_hours(work, monkeypatch):  # noqa: F811
    app, ids = work
    task_id = add_task(app, ids["worker"])
    client = login(app)
    client.post(f"/a-fazer/{task_id}/temporizador")
    with app.app_context():
        db.session.get(Timer, ids["worker"]).started_at = datetime(2026, 3, 6, 16, tzinfo=timezone.utc)
        db.session.commit()
    _clock(monkeypatch, datetime(2026, 3, 9, 9, tzinfo=timezone.utc))
    response = client.post("/a-fazer/temporizador/parar", follow_redirects=True)
    assert "O temporizador esteve ligado 65h00. Confirme as horas." in response.text and 'name="hours"' in response.text
    with app.app_context():
        assert (TaskEntry.query.one().hours, TaskEntry.query.one().date) == (24, date(2026, 3, 6))


def test_timer_needs_an_open_task_and_blocks_its_deletion(work):  # noqa: F811
    app, ids = work
    finished = add_task(app, ids["worker"], status="feito", done_at=datetime(2026, 3, 1, tzinfo=timezone.utc))
    shared = add_task(app, ids["worker"], title="Partilhada", project_id=ids["portal"], checklist=[ChecklistItem(title="Passo")])
    client, mate = login(app), login(app, "mate")
    assert client.post(f"/a-fazer/{finished}/temporizador").status_code == 409
    assert mate.post(f"/a-fazer/{shared}/temporizador").status_code == 302
    assert mate.post(f"/a-fazer/{shared}/apagar", data={"version": 2}).status_code == 403, "Written by someone else, who also leads the project."
    assert "Alguém está a contar tempo nesta tarefa." in client.post(f"/a-fazer/{shared}/apagar", data={"version": 2}, follow_redirects=True).text
    with app.app_context():
        db.session.add_all([TaskEntry(user_id=ids["mate"], task_id=shared, project_id=ids["portal"], date=DAY, title="Partilhada", hours=2), TaskComment(task_id=shared, author_id=ids["worker"], body="@mate", mentions=[TaskMention(user_id=ids["mate"])])])
        db.session.delete(db.session.get(Timer, ids["mate"]))
        db.session.commit()
    assert client.post(f"/a-fazer/{shared}/apagar", data={"version": 1}).status_code == 409
    assert "Tarefa apagada." in client.post(f"/a-fazer/{shared}/apagar", data={"version": 2}, follow_redirects=True).text
    with app.app_context():
        entry = TaskEntry.query.one()
        assert (entry.task_id, entry.project_id, entry.title, entry.hours) == (None, ids["portal"], "Partilhada", 2)
        assert not ChecklistItem.query.count() and not TaskComment.query.count() and not TaskMention.query.count()


def test_deleting_an_account_keeps_the_work_of_others(work):  # noqa: F811
    """A person who only has a timer or a mention can still be deactivated, and a task never needs an assignee."""
    app, ids = work
    task_id = add_task(app, ids["worker"], assignee_id=ids["mate"], project_id=ids["portal"], due_on=DAY, repeats="semanal", repeat_day=10)
    with app.app_context():
        db.session.get(User, ids["mate"]).active = False
        db.session.commit()
    client = login(app)
    assert client.get(f"/a-fazer/{task_id}").status_code == 200 and "mate" in client.get(f"/a-fazer/{task_id}/editar").text
    client.post(f"/a-fazer/{task_id}/estado", data={"status": "feito", "version": 1})
    with app.app_context():
        assert Task.query.order_by(Task.id.desc()).first().assignee_id is None, "The next turn does not go to someone who left."


# ── Simultaneous requests ──

def together(calls):
    """Run the calls at the same moment and return their status codes."""
    barrier, statuses = threading.Barrier(len(calls)), []

    def run(call):
        barrier.wait()
        statuses.append(call().status_code)

    threads = [threading.Thread(target=run, args=(call,)) for call in calls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return sorted(statuses)


@pytest.fixture
def concurrent(work):  # noqa: F811
    with work[0].app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    return work


def test_a_repeating_task_finished_twice_at_once_has_one_next_turn(concurrent):
    app, ids = concurrent
    task_id = add_task(app, ids["worker"], project_id=ids["portal"], due_on=DAY, repeats="semanal", repeat_day=10)
    clients = [login(app), login(app, "mate")]
    assert together([lambda client=client: client.post(f"/a-fazer/{task_id}/estado", data={"status": "feito", "version": 1}) for client in clients]) == [302, 409]
    with app.app_context():
        assert Task.query.count() == 2


def test_two_timers_started_at_once_leave_one(concurrent):
    app, ids = concurrent
    tasks = [add_task(app, ids["worker"], title=title) for title in ("A", "B")]
    clients = [login(app), login(app)]
    assert together([lambda client=client, task_id=task_id: client.post(f"/a-fazer/{task_id}/temporizador") for client, task_id in zip(clients, tasks)]) == [302, 302]
    with app.app_context():
        assert Timer.query.count() == 1
        db.session.get(Timer, ids["worker"]).started_at = todo.utc_now() - timedelta(hours=1)
        db.session.commit()
    assert together([lambda client=client: client.post("/a-fazer/temporizador/parar") for client in clients]) == [302, 302]
    with app.app_context():
        assert TaskEntry.query.count() == 1 and round(TaskEntry.query.one().hours, 1) == 1


def test_template_tasks_do_not_notify_or_spawn_repeats(work):  # noqa: F811
    from app.models import Notification

    app, ids = work
    with app.app_context():
        worker = db.session.get(User, ids["worker"])
        mate = db.session.get(User, ids["mate"])
        template = Project(name="Modelo Base", status=Project.TEMPLATE, lead=worker, members=[worker, mate])
        db.session.add(template)
        db.session.commit()
        template_id = template.id
    client = login(app)
    res = client.post(f"/a-fazer/nova?projeto={template_id}", data={
        "title": "Passo de modelo", "project_id": str(template_id), "assignee_id": str(ids["mate"]),
        "status": Task.TODO, "priority": "normal", "due_on": DAY.isoformat(), "repeats": "semanal",
    })
    assert res.status_code == 302
    with app.app_context():
        task = Task.query.filter_by(project_id=template_id).one()
        task_id = task.id
        assert Notification.query.filter_by(user_id=ids["mate"], key=f"task:{task_id}").count() == 0
    assert client.post(f"/a-fazer/{task_id}/estado", data={"status": Task.DONE, "version": 1}).status_code == 302
    with app.app_context():
        assert Task.query.filter_by(project_id=template_id).count() == 1


@pytest.mark.parametrize("reason", ["membership", "assignment", "template"])
def test_a_timer_preserves_time_without_disclosing_a_task_that_is_no_longer_available(work, monkeypatch, reason):  # noqa: F811
    app, ids = work
    task_id = add_task(app, ids["worker"], project_id=None if reason == "assignment" else ids["portal"], assignee_id=ids["mate"])
    client = login(app, "mate")
    assert client.post(f"/a-fazer/{task_id}/temporizador", follow_redirects=True).status_code == 200
    start = datetime(2026, 3, 10, 9, tzinfo=timezone.utc)
    with app.app_context():
        task = db.session.get(Task, task_id)
        db.session.get(Timer, ids["mate"]).started_at = start
        if reason == "membership":
            task.project.members = [db.session.get(User, ids["worker"])]
        elif reason == "assignment":
            task.assignee_id = ids["worker"]
        else:
            task.project.status = Project.TEMPLATE
        task.title = "Novo título reservado"
        db.session.commit()
    _clock(monkeypatch, start + timedelta(minutes=45))
    page = client.get("/calendario/").text
    response = client.post("/a-fazer/temporizador/parar", follow_redirects=True)
    with app.app_context():
        entry = TaskEntry.query.one()
        assert "Parar" in page and "Temporizador ativo" in page
        assert "Novo título reservado" not in page + response.text + entry.title
        assert (entry.task_id, entry.project_id, entry.date, entry.hours) == (None, None, DAY, 0.75)
        assert not Timer.query.count()


def test_viewing_task_settles_mention_bell_and_max_year_repeat_does_not_500(work):  # noqa: F811
    from sqlalchemy import event
    from app.models import Notification

    app, ids = work
    worker, mate = login(app), login(app, "mate")
    task_id = add_task(app, ids["worker"], project_id=ids["portal"], assignee_id=ids["worker"])
    assert worker.post(f"/a-fazer/{task_id}/comentarios", data={"body": "Olha @Mate"}).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["mate"], read_at=None).filter(Notification.key.startswith(f"mention:{task_id}:")).count() == 1
    # Opening the task clears both TaskMention and the unread bell notification.
    assert mate.get(f"/a-fazer/{task_id}").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["mate"], read_at=None).filter(Notification.key.startswith(f"mention:{task_id}:")).count() == 0

    # Dashboard unseen mentions stay constant-query as more mentions arrive.
    def unseen_queries():
        seen = []
        def listener(*_args):
            seen.append(1)
        with app.app_context():
            engine = db.engine
            user = db.session.get(User, ids["mate"])
            event.listen(engine, "before_cursor_execute", listener)
            try:
                rows = todo.unseen(user)
                _ = [(c.author.name, c.task.title) for c in rows]
            finally:
                event.remove(engine, "before_cursor_execute", listener)
        return len(seen)

    t2 = add_task(app, ids["worker"], project_id=ids["portal"], assignee_id=ids["worker"])
    assert worker.post(f"/a-fazer/{t2}/comentarios", data={"body": "Primeiro @Mate"}).status_code == 302
    before = unseen_queries()
    for i in range(5):
        ti = add_task(app, ids["worker"], project_id=ids["portal"], assignee_id=ids["worker"], title=f"T{i}")
        assert worker.post(f"/a-fazer/{ti}/comentarios", data={"body": f"Aviso {i} @Mate"}).status_code == 302
    assert unseen_queries() == before

    # Finishing a repeating task whose next occurrence would exceed year 9998 does not crash.
    far_id = add_task(app, ids["worker"], project_id=ids["portal"], assignee_id=ids["worker"], due_on=date(9998, 12, 31), repeats="anual", repeat_day=31)
    assert worker.post(f"/a-fazer/{far_id}/estado", data={"status": Task.DONE, "version": 1}).status_code == 302
    with app.app_context():
        far = db.session.get(Task, far_id)
        assert far.status == Task.DONE and far.repeats is None

    # Task detail page stays constant-query as comments and mentions grow.
    def show_queries(path):
        assert worker.get(path).status_code == 200
        seen = []
        def listener(*_args):
            seen.append(1)
        with app.app_context():
            engine = db.engine
        event.listen(engine, "before_cursor_execute", listener)
        try:
            assert worker.get(path).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return len(seen)

    assert worker.post(f"/a-fazer/{t2}/comentarios", data={"body": "Nota inicial @Mate"}).status_code == 302
    before_show = show_queries(f"/a-fazer/{t2}")
    for i in range(5):
        assert worker.post(f"/a-fazer/{t2}/comentarios", data={"body": f"Extra {i} @Mate"}).status_code == 302
    assert show_queries(f"/a-fazer/{t2}") == before_show


@pytest.mark.parametrize("switch,elapsed,language", [(False, 1, "pt"), (True, 13, "pt"), (True, 1, "en")])
def test_stopping_a_timer_asks_to_review_a_capped_or_forgotten_entry(work, monkeypatch, switch, elapsed, language):  # noqa: F811
    app, ids = work
    client = login(app)
    first, second = (add_task(app, ids["worker"], title=name) for name in ("Rever", "Publicar"))
    start = datetime(2026, 3, 10, 9, tzinfo=timezone.utc)
    assert client.post(f"/a-fazer/{first}/temporizador").status_code == 302
    with app.app_context():
        db.session.get(Timer, ids["worker"]).started_at = start
        if elapsed == 1:
            db.session.add(TaskEntry(user_id=ids["worker"], task_id=first, date=DAY, title="Rever", hours=23.5))
        db.session.commit()
    client.set_cookie("bs_language", language)
    _clock(monkeypatch, start + timedelta(hours=elapsed))
    target = f"/a-fazer/{second}/temporizador" if switch else "/a-fazer/temporizador/parar"
    response = client.post(target, follow_redirects=True)
    with app.app_context():
        entry = TaskEntry.query.one()
        assert entry.task_id == first and entry.hours == (13 if elapsed == 13 else 24)
        timer = db.session.get(Timer, ids["worker"])
        assert (timer.task_id if timer else None) == (second if switch else None)
        assert response.request.path == f"/tarefas/{entry.id}/editar"
    assert f"{elapsed}h00 registados" not in response.text and f"{elapsed}h00 logged" not in response.text
    if elapsed == 13:
        assert "O temporizador esteve ligado 13h00. Confirme as horas." in response.text
    else:
        assert ("limite de 24 horas" if language == "pt" else "24-hour limit") in response.text
    if switch:
        assert ("A contar o tempo em «Publicar»." if language == "pt" else "Timing “Publicar”.") in response.text
        back = f"/a-fazer/{second}"
        assert f'name="next" value="{back}"' in response.text
        saved = client.post(response.request.path, data={"date": DAY.isoformat(), "title": "Rever", "hours": "8", "next": back})
        assert saved.status_code == 302 and saved.location == back
        with app.app_context():
            assert TaskEntry.query.one().hours == 8
            assert db.session.get(Timer, ids["worker"]).task_id == second


def test_task_cards_count_comments_and_checks_without_loading_their_text(work):  # noqa: F811
    app, ids = work
    with app.app_context():
        for number in range(8):
            db.session.add(Task(title=f"Entrega {number}", project_id=ids["portal"], assignee_id=ids["worker"], created_by_id=ids["worker"], due_on=DAY,
                                checklist=[ChecklistItem(title="Conferir", done=True), ChecklistItem(title="Rever")],
                                comments=[TaskComment(author_id=ids["worker"], body=f"Nota interna {i}") for i in range(3)]))
        db.session.commit()
    with app.app_context():
        user = db.session.get(User, ids["worker"])
        due = todo.due(user, DAY)
        assert all("comments" not in vars(task) and "checklist" not in vars(task) for task in due)
        assert [task.title for task in due] == [f"Entrega {n}" for n in range(6)]
        first = due[0].id
    client = login(app)
    for path, count in (("/", 6), ("/a-fazer/", 8), (f"/projetos/{ids['portal']}", 8)):
        page = words(client.get(path).text)
        assert page.count("Lista de pontos: 1/2") == page.count("Comentários: 3") == count
        assert "Nota interna" not in page
    assert "Nota interna 2" in client.get(f"/a-fazer/{first}").text
