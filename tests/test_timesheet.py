"""The weekly timesheet: hours per task and day, saved together."""
from datetime import date

from app import db
from app.models import Task, TaskEntry

from conftest import add_project
from test_projects import DAY, words, work  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_todo import add_task, concurrent, together  # noqa: F401

WEEK = "/tarefas/semana?semana=2026-03-09"


def cells(index, task="", project="", title="", before=None, **typed):
    """One line of the form. typed maps d0 (Monday) to d6 to what was written; before holds what the page showed."""
    line = {f"task-{index}": task, f"project-{index}": project, f"title-{index}": title}
    for day in range(7):
        shown = (before or {}).get(day, "")
        line |= {f"o-{index}-{day}": shown, f"h-{index}-{day}": typed.get(f"d{day}", shown)}
    return line


def send(client, *lines, address=WEEK, **options):
    return client.post(address, data={"linhas": len(lines), **{name: value for line in lines for name, value in line.items()}}, **options)


def recorded(app):
    with app.app_context():
        return [(item.user_id, item.date.day, item.title, item.project_id, item.task_id, round(item.hours, 2)) for item in TaskEntry.query.order_by(TaskEntry.date, TaskEntry.id)]


def test_week_is_written_changed_and_emptied(work):  # noqa: F811
    app, ids = work
    task_id = add_task(app, ids["worker"], title="Rever", project_id=ids["portal"], assignee_id=ids["worker"], status="emcurso")
    client = login(app)
    page = client.get(WEEK).text
    assert "Rever" in page and ">Portal</option>" in page, "Tasks under way are ready to fill in."
    response = send(client, cells(0, task=task_id, d0="1:30", d1="2,25"), cells(1, project=ids["portal"], title="Reunião", d1="45 min"), cells(2, title="Email", d6="0,5"), follow_redirects=True)
    assert "Semana guardada." in response.text
    worker, portal = ids["worker"], ids["portal"]
    assert recorded(app) == [(worker, 9, "Rever", portal, task_id, 1.5), (worker, 10, "Rever", portal, task_id, 2.25), (worker, 10, "Reunião", portal, None, 0.75), (worker, 15, "Email", None, None, 0.5)]
    assert "Total 1h30 3h00 0h00 0h00 0h00 0h00 0h30 5h00" in words(response.text)
    # Opening and saving without typing changes nothing.
    assert "Nada mudou nesta semana." in send(client, cells(0, task=task_id, before={0: "1:30", 1: "2:15"}), follow_redirects=True).text
    assert send(client, cells(0, task=task_id, before={0: "1:30", 1: "2:15"}, d0="", d1="3")).status_code == 302
    assert (worker, 10, "Rever", portal, task_id, 3) in recorded(app) and len(recorded(app)) == 3
    # The lines of the previous week come back empty when asked for.
    assert "Reunião" not in client.get("/tarefas/semana?semana=2026-03-16").text
    page = client.get("/tarefas/semana?semana=2026-03-18&linhas=anteriores").text
    assert "Reunião" in page and "Email" in page and "0h45" not in page


def test_emptying_a_cell_keeps_a_described_record(work):  # noqa: F811
    app, ids = work
    with app.app_context():
        db.session.add(TaskEntry(user_id=ids["worker"], date=DAY, title="Reunião", description="Notas que não quero perder", hours=1))
        db.session.commit()
    assert send(login(app), cells(0, title="Reunião", before={1: "1"}, d1="")).status_code == 302
    assert recorded(app) == [(ids["worker"], 10, "Reunião", None, None, 0)]


def test_one_wrong_cell_saves_nothing_and_keeps_what_was_typed(work):  # noqa: F811
    app, ids = work
    client = login(app)
    for wrong in ("abc", "25", "1:75", "-1", "nan", "1e3"):
        response = send(client, cells(0, title="Email", d0="1:15", d1=wrong))
        assert response.status_code == 400 and "Use 1:30 ou 1,5, até 24." in response.text and 'value="1:15"' in response.text and f'value="{wrong}"' in response.text
    response = send(client, cells(0, title="Email", d1="abc"), cells(1))
    assert "Linha nova" not in response.text and 'name="title-1"' in response.text, "The line left empty comes back once."
    assert "Indique o título da tarefa." in send(client, cells(0, d0="1")).text
    assert send(client, cells(0, title="x" * 201, d0="1")).status_code == 400
    assert recorded(app) == []
    assert client.get("/tarefas/semana?semana=ontem").status_code == 200 and client.get("/tarefas/semana?semana=9999-12-31").status_code == 400
    assert client.post(WEEK, data={"linhas": "muitas"}).status_code == 302


def test_hours_changed_elsewhere_are_not_overwritten(work):  # noqa: F811
    app, ids = work
    with app.app_context():
        db.session.add(TaskEntry(user_id=ids["worker"], date=DAY, title="Email", hours=2))
        db.session.commit()
    response = send(login(app), cells(0, title="Email", before={1: "1"}, d1="3"))
    assert response.status_code == 400 and "Estas horas mudaram entretanto." in response.text
    assert recorded(app)[0][-1] == 2
    # A cell that was not touched never conflicts.
    assert send(login(app), cells(0, title="Email", before={1: "1"}, d2="3")).status_code == 302
    assert [row[-1] for row in recorded(app)] == [2, 3]


def test_a_day_with_several_records_is_changed_in_the_work_log(work):  # noqa: F811
    app, ids = work
    with app.app_context():
        db.session.add_all([TaskEntry(user_id=ids["worker"], date=DAY, title="Email", hours=hours) for hours in (1, 2)])
        db.session.commit()
    client = login(app)
    assert 'data-hours="3"' in client.get(WEEK).text
    send(client, cells(0, title="Email", before={1: "3"}, d1="9"))
    assert [row[-1] for row in recorded(app)] == [1, 2]


def test_hidden_tasks_and_projects_cannot_be_used_or_revealed(work):  # noqa: F811
    app, ids = work
    secret = add_task(app, ids["worker"], title="Despedir alguém", project_id=ids["portal"])
    client = login(app, "other")
    for line in (cells(0, task=secret, d0="1"), cells(0, project=ids["portal"], title="X", d0="1"), cells(0, task=secret)):
        response = send(client, line)
        assert response.status_code == 400 and "Escolha um projeto da lista" in response.text
        assert "Despedir alguém" not in response.text and "Portal" not in response.text
    assert recorded(app) == []


def test_old_lines_stay_editable_after_leaving_a_project(work):  # noqa: F811
    app, ids = work
    with app.app_context():
        closed = add_project("Encerrado", status="concluido")
        db.session.add(TaskEntry(user_id=ids["other"], date=DAY, title="Rever", project_id=closed.id, hours=1))
        db.session.commit()
        ids["closed"] = closed.id
    assert send(login(app, "other"), cells(0, project=ids["closed"], title="Rever", before={1: "1"}, d1="1:30")).status_code == 302
    assert recorded(app)[0][-1] == 1.5


def test_only_administrators_fill_in_for_someone_else(work):  # noqa: F811
    app, ids = work
    address = f"{WEEK}&user={ids['other']}"
    assert send(login(app), cells(0, title="Email", d0="1"), address=address).status_code == 302
    assert send(login(app, "admin"), cells(0, title="Email", d0="2"), address=address).location.endswith(f"user={ids['other']}")
    assert [(row[0], row[-1]) for row in recorded(app)] == [(ids["worker"], 1), (ids["other"], 2)]
    assert 'name="user"' not in login(app).get(address).text and 'name="user"' in login(app, "admin").get(address).text


def test_a_deleted_task_leaves_its_line_editable(work):  # noqa: F811
    app, ids = work
    task_id = add_task(app, ids["worker"], title="Rever")
    client = login(app)
    send(client, cells(0, task=task_id, d1="1"))
    client.post(f"/a-fazer/{task_id}/apagar", data={"version": 1})
    # The page was opened before the task went away.
    assert send(client, cells(0, task=task_id, title="Rever", before={1: "1"}, d1="2")).status_code == 302
    assert recorded(app) == [(ids["worker"], 10, "Rever", None, None, 2)]
    with app.app_context():
        assert Task.query.count() == 0


def test_two_windows_saving_the_same_week_do_not_duplicate(concurrent):  # noqa: F811
    app, _ids = concurrent
    clients = [login(app), login(app)]
    assert together([lambda client=client: send(client, cells(0, title="Email", d0="1")) for client in clients]) == [302, 400]
    assert [row[-1] for row in recorded(app)] == [1]


def test_week_of_the_clock_change_and_new_year(work):  # noqa: F811
    app, ids = work
    client = login(app)
    assert send(client, cells(0, title="Email", d6="1"), address="/tarefas/semana?semana=2026-03-29").status_code == 302
    assert send(client, cells(0, title="Email", d4="1"), address="/tarefas/semana?semana=2025-12-31").status_code == 302
    with app.app_context():
        assert [item.date for item in TaskEntry.query.order_by(TaskEntry.date)] == [date(2026, 1, 2), date(2026, 3, 29)]


def test_template_tasks_and_duplicate_grid_lines_are_refused(work):  # noqa: F811
    app, ids = work
    with app.app_context():
        template = add_project("Modelo base", ids["worker"], status="modelo")
        db.session.flush()
        template_task = Task(project_id=template.id, title="Passo modelo", created_by_id=ids["worker"])
        db.session.add(template_task)
        db.session.commit()
        template_task_id = template_task.id
    client = login(app)
    # Neither the single-entry form nor the weekly grid accepts logging worked hours on a project template task.
    assert client.get(f"/tarefas/nova?tarefa={template_task_id}").status_code == 409
    assert client.post(f"/tarefas/nova?tarefa={template_task_id}", data={"title": "Passo modelo", "date": "2026-03-10", "hours": "1"}).status_code == 409
    response = send(client, cells(0, task=template_task_id, d0="1"))
    assert response.status_code == 400 and "Escolha um projeto da lista" in response.text
    # Two identical lines in one weekly submission are rejected instead of creating duplicate entries.
    dup = send(client, cells(0, project=ids["portal"], title="Reunião", d0="1"), cells(1, project=ids["portal"], title="Reunião", d0="2"))
    assert dup.status_code == 400 and "Esta tarefa aparece repetida na grelha." in dup.text
    assert recorded(app) == []


def test_existing_hours_do_not_reveal_or_extend_a_task_after_removal(work):  # noqa: F811
    from app.models import User

    app, ids = work
    task_id = add_task(app, ids["worker"], title="Original", project_id=ids["portal"])
    client = login(app, "mate")
    assert send(client, cells(0, task=task_id, d1="1")).status_code == 302
    with app.app_context():
        entry = TaskEntry.query.one()
        key = entry.id
        entry.task.project.members = [db.session.get(User, ids["worker"])]
        entry.task.title = "Novo título reservado"
        db.session.commit()
    for path in (WEEK, f"/tarefas/{key}/editar", f"/tarefas/nova?de={key}"):
        page = client.get(path)
        assert page.status_code == 200 and "Original" in page.text and "Novo título reservado" not in page.text
        assert f"/a-fazer/{task_id}" not in page.text
    # Copying from an older entry must not link the new record to the inaccessible task.
    assert client.post(f"/tarefas/nova?de={key}", data={"date": "2026-03-11", "hours": "1", "title": "Cópia"}).status_code == 302
    with app.app_context():
        copied = TaskEntry.query.filter_by(title="Cópia").one()
        assert copied.task_id is None
        db.session.delete(copied)
        db.session.commit()
    # Pulling lines from the previous week omits inaccessible tasks.
    next_week = client.get("/tarefas/semana?semana=2026-03-16&linhas=anteriores").text
    assert "Novo título reservado" not in next_week and "Original" not in next_week
    # Existing hours remain editable, while adding hours on a new day is rejected.
    assert send(client, cells(0, task=task_id, before={1: "1"}, d1="1:30")).status_code == 302
    refused = send(client, cells(0, task=task_id, before={1: "1:30"}, d2="2"))
    assert refused.status_code == 400 and "Já não tem acesso a esta tarefa." in refused.text and "Novo título reservado" not in refused.text
    assert recorded(app) == [(ids["mate"], 10, "Original", ids["portal"], task_id, 1.5)]


def test_previous_week_omits_standalone_lines_from_closed_or_inaccessible_projects(work):  # noqa: F811
    from app.models import Project, User

    app, ids = work
    client = login(app, "mate")
    assert send(client, cells(0, project=ids["portal"], title="Análise semanal", d1="2")).status_code == 302
    with app.app_context():
        project = db.session.get(Project, ids["portal"])
        project.status = Project.CLOSED
        db.session.commit()
    assert "Análise semanal" not in client.get("/tarefas/semana?semana=2026-03-16&linhas=anteriores").text
    with app.app_context():
        project = db.session.get(Project, ids["portal"])
        project.status = Project.ACTIVE
        project.members = [db.session.get(User, ids["worker"])]
        db.session.commit()
    assert "Análise semanal" not in client.get("/tarefas/semana?semana=2026-03-16&linhas=anteriores").text


def test_week_validates_and_saves_the_last_line_after_two_hundred_tasks(work):  # noqa: F811
    app, ids = work
    worker = ids["worker"]
    with app.app_context():
        tasks = [Task(title=f"Rever {i:03}", status=Task.DOING, created_by_id=worker, assignee_id=worker) for i in range(200)]
        db.session.add_all(tasks)
        db.session.flush()
        lines = [cells(i, task=task.id, title=task.title, d0="1" if not i else "") for i, task in enumerate(tasks)]
        first = tasks[0].id
        db.session.commit()
    client = login(app)
    page = client.get(WEEK).text
    assert 'name="linhas" value="201"' in page and 'name="title-200"' in page

    def invalid_week(rows):
        from sqlalchemy import event

        reads = []

        def observe(_conn, _cursor, statement, *_args):
            if statement.startswith("SELECT"):
                reads.append(1)

        with app.app_context():
            engine = db.engine
        event.listen(engine, "before_cursor_execute", observe)
        try:
            response = send(client, *rows, cells(len(rows), title="Extra", d1="25"))
        finally:
            event.remove(engine, "before_cursor_execute", observe)
        assert response.status_code == 400 and "Use 1:30 ou 1,5, até 24." in response.text
        assert recorded(app) == []
        return len(reads)

    assert invalid_week(lines[:1]) == invalid_week(lines)
    assert send(client, *lines, cells(200, title="Extra", d1="1:30")).status_code == 302
    assert recorded(app) == [(worker, 9, "Rever 000", None, first, 1), (worker, 10, "Extra", None, None, 1.5)]


def test_another_entry_in_the_same_cell_blocks_a_stale_edit_of_the_week(work):  # noqa: F811
    app, ids = work
    client = login(app)
    assert send(client, cells(0, title="Email", d1="1")).status_code == 302
    assert 'name="h-0-1" value="1"' in client.get(WEEK).text
    with app.app_context():
        db.session.add(TaskEntry(user_id=ids["worker"], date=DAY, title="Email", hours=2))
        db.session.commit()
    response = send(client, cells(0, title="Email", before={1: "1"}, d1="4", d2="1:30"))
    assert response.status_code == 400
    assert "Estas horas mudaram entretanto." in response.text and 'data-hours="3"' in response.text
    assert 'name="h-0-2" value="1:30"' in response.text
    assert [row[-1] for row in recorded(app)] == [1, 2]
    client.set_cookie("bs_language", "en")
    cleared = send(client, cells(0, title="Email", before={1: "1"}, d1=""))
    assert cleared.status_code == 400
    assert "These hours changed meanwhile. Several records on this day. Open the work log to change them." in cleared.text
    # The refreshed form links to the two records and has no input for that cell.
    line = cells(0, title="Email", d2="1:30")
    del line["h-0-1"], line["o-0-1"]
    assert send(client, line).status_code == 302
    assert [row[-1] for row in recorded(app)] == [1, 2, 1.5]


def test_correcting_a_new_week_line_keeps_its_project_and_hours(work):  # noqa: F811
    app, ids = work
    client = login(app)
    portal = ids["portal"]
    response = send(client, cells(0, project=portal, d0="1:30"))
    assert response.status_code == 400
    assert "Indique o título da tarefa." in response.text
    assert 'name="linhas" value="1"' in response.text
    row = response.text.split('class="week-new"')[1].split("</tr>")[0]
    assert '<input name="title-0"' in row and 'aria-invalid="true"' in row
    assert f'<option value="{portal}" selected' in row
    assert 'name="h-0-0" value="1:30"' in row
    assert recorded(app) == []
    response = send(client, cells(0, title="Contacto", project=portal, d0="1:30", d1="25"))
    assert response.status_code == 400 and 'name="title-0" value="Contacto"' in response.text
    assert recorded(app) == []
    assert send(client, cells(0, title="Contacto", project=portal, d0="1:30", d1="2")).status_code == 302
    assert recorded(app) == [(ids["worker"], day, "Contacto", portal, None, hours) for day, hours in ((9, 1.5), (10, 2))]
