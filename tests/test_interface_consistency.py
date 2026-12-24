import json
from datetime import date, datetime, time
from pathlib import Path

import pytest

from app import create_app, db
from app.attendance_time import local_to_utc
from app.models import Event, TaskEntry, User
from app.routes.calendar import _event_ink
from app.services import attendance

from conftest import prepare_database


PASSWORD = "synthetic-consistency-password"


@pytest.fixture
def ui_app(database_url):
    app = create_app({
        "TESTING": True,
        "WTF_CSRF_ENABLED": False,
        "SECRET_KEY": "synthetic-test-secret-key-with-32-characters",
        "SQLALCHEMY_DATABASE_URI": database_url,
        "APP_TIMEZONE": "Europe/Lisbon",
    })
    with app.app_context():
        prepare_database()
        users = {key: User(name=f"Synthetic {key}", email=f"{key}@example.invalid", is_admin=key == "admin")
                 for key in ("admin", "worker")}
        for user in users.values():
            user.set_password(PASSWORD)
        db.session.add_all(users.values())
        db.session.commit()
        ids = {key: user.id for key, user in users.items()}
    yield app, ids
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def login(app, key, language=None):
    client = app.test_client()
    if language:
        client.set_cookie("bs_language", language)
    assert client.post("/login", data={"email": f"{key}@example.invalid", "password": PASSWORD}).status_code == 302
    return client


def test_http_errors_use_the_workspace_layout(ui_app):
    app, _ = ui_app
    client = login(app, "worker")
    response = client.get("/tarefas/1/apagar")
    page = response.get_data(as_text=True)
    assert response.status_code == 405 and "POST" in response.headers["Allow"]
    assert "error-card" in page and "Pedido não suportado" in page and "Voltar ao início" in page
    too_large = client.post("/tarefas/nova", data={"title": "x" * 200_000})
    assert too_large.status_code == 413 and "Pedido demasiado grande" in too_large.get_data(as_text=True)
    english = login(app, "worker", "en").get("/nao-existe").get_data(as_text=True)
    assert "Page not found" in english and "The page you requested does not exist." in english


@pytest.mark.parametrize("language,start,fold,expected", [
    ("pt", "2026-03-29T01:30:00", "", "Entrada: 29/03/2026 01:30 não existe por causa da mudança de hora."),
    ("en", "2026-03-29T01:30:00", "", "Clock-in: 29/03/2026 01:30 does not exist because of the clock change."),
    ("pt", "2026-10-25T01:30:00", "", "Entrada: 25/10/2026 01:30 ocorre duas vezes por causa da mudança de hora."),
    ("en", "2026-10-25T01:30:00", "", "Clock-in: 25/10/2026 01:30 occurs twice because of the clock change."),
])
def test_clock_change_errors_name_the_field_and_time(ui_app, language, start, fold, expected):
    app, ids = ui_app
    client = login(app, "admin", language)
    response = client.post("/picagens/nova", data={"user_id": ids["worker"], "start": start, "start_fold": fold,
                                                   "end": "", "reason": "Synthetic correction"})
    page = response.get_data(as_text=True)
    assert response.status_code == 400
    assert expected in page
    # A repeated hour opens the clock-change choices so the administrator can pick one.
    assert ('<details class="form-details" open>' in page) == ("2026-10-25" in start)


@pytest.mark.parametrize("target,expected", [
    ("/tarefas/?mes=2026-03&user={worker}", "/tarefas/?mes=2026-03&user={worker}"),
    ("https://example.invalid/", "/tarefas/?mes=2026-03"),
    ("//example.invalid/", "/tarefas/?mes=2026-03"),
])
def test_task_delete_returns_to_the_listing_it_came_from(ui_app, target, expected):
    app, ids = ui_app
    with app.app_context():
        task = TaskEntry(user_id=ids["worker"], date=date(2026, 3, 10), title="Synthetic task", hours=1)
        db.session.add(task)
        db.session.commit()
        task_id = task.id
    response = login(app, "admin").post(f"/tarefas/{task_id}/apagar", data={"next": target.format(**ids)})
    assert response.status_code == 302 and response.headers["Location"] == expected.format(**ids)


def test_calendar_events_use_readable_text_and_plain_holiday_titles(ui_app):
    app, ids = ui_app
    assert _event_ink("#fde68a") == "#10231d" and _event_ink("#0f766e") == "#ffffff"
    assert _event_ink("#3b82f6") == "#10231d" and _event_ink("not-a-colour") is None
    with app.app_context():
        db.session.add(Event(title="Synthetic event", start=datetime(2026, 12, 10, 10), end=datetime(2026, 12, 10, 11),
                             all_day=False, created_by_id=ids["worker"]))
        db.session.commit()
    events = login(app, "worker").get("/calendario/eventos?start=2026-12-01&end=2027-01-01").json
    assert any(event["title"] == "Natal" for event in events)
    assert not any("🎉" in event["title"] for event in events)
    assert next(event for event in events if event["title"] == "Synthetic event")["textColor"] == "#ffffff"


def test_new_event_page_works_without_javascript(ui_app):
    app, _ = ui_app
    client = login(app, "worker")
    calendar = client.get("/calendario/").get_data(as_text=True)
    assert 'action="/calendario/evento/novo"' in calendar and "<noscript>" in calendar
    page = client.get("/calendario/evento/novo").get_data(as_text=True)
    assert "<h1>Novo evento</h1>" in page and "event-dialog" not in page
    invalid = client.post("/calendario/evento/novo", data={"title": "", "start": "2026-12-10T10:00"})
    assert invalid.status_code == 400 and "<h1>Novo evento</h1>" in invalid.get_data(as_text=True)
    created = client.post("/calendario/evento/novo", data={"title": "Synthetic no-JS event", "all_day": "1",
                                                           "start_date": "2026-12-10", "end_date": "2026-12-11"})
    assert created.status_code == 302 and created.headers["Location"] == "/calendario/?data=2026-12-10"
    with app.app_context():
        event = Event.query.filter_by(title="Synthetic no-JS event").one()
        assert event.all_day and event.start.date() == date(2026, 12, 10) and event.end.date() == date(2026, 12, 11)


def test_attendance_history_shows_names_and_local_times(ui_app):
    app, ids = ui_app
    with app.app_context():
        record = attendance.correct(ids["admin"], ids["worker"], local_to_utc(datetime.combine(date(2026, 7, 10), time(9)), fold=0),
                                    local_to_utc(datetime.combine(date(2026, 7, 10), time(12)), fold=0), "", "Synthetic record.")
        db.session.commit()
        record_id = record.id
    page = login(app, "admin").get(f"/picagens/{record_id}/historico").get_data(as_text=True)
    assert "Synthetic worker" in page and "Colaborador (ID)" not in page
    assert '<td title="2026-07-10T08:00:00+00:00">10/07/2026 09:00:00</td>' in page


def test_leave_page_uses_the_formal_register(ui_app):
    app, _ = ui_app
    page = login(app, "worker").get("/ferias/").get_data(as_text=True)
    for informal in ("Escolhe", "preenche apenas", "teus", "Podes", "começa pelas", "Só tu"):
        assert informal not in page, informal
    assert "Escolha as datas" in page


def test_new_consistency_strings_have_english_translations():
    root = Path(__file__).resolve().parents[1] / "app/translations"
    catalog = {**json.loads((root / "templates.en.json").read_text()), **json.loads((root / "messages.en.json").read_text())}
    for source in ("Pedido não suportado", "Erro {code}", "Algo correu mal", "Mudança de hora", "Editar picagem",
                   "Nova picagem", "Escolha as datas", "Reveja as datas",
                   "{label}: {time} não existe por causa da mudança de hora. Escolha outra hora."):
        assert catalog.get(source) and catalog[source] != source, source
