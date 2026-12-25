"""Regression tests for long-open pages, expired sessions, unusable input and failures."""
import re
import time
from datetime import datetime, time as clock, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import text
from werkzeug.security import generate_password_hash

from app import create_app, db
from app.holidays import holidays
from app.models import Event, LeaveAllowance, LeaveRequest, TaskEntry, User, WorkSession
from app.services import leave
from app.utils import today

from conftest import prepare_database

PASSWORD = "synthetic-password-12345"
PASSWORD_HASH = generate_password_hash(PASSWORD)
UTC = timezone.utc


def build(database_url, **overrides):
    app = create_app({"TESTING": True, "WTF_CSRF_ENABLED": False, "SQLALCHEMY_DATABASE_URI": database_url, **overrides})
    with app.app_context():
        prepare_database()
        people = [User(name=name.title(), email=name + "@example.invalid", is_admin=name == "admin")
                  for name in ("admin", "worker", "other")]
        for user in people:
            user.password_hash = PASSWORD_HASH
        db.session.add_all(people)
        db.session.commit()
        return app, {user.name.lower(): user.id for user in people}


@pytest.fixture
def staff(database_url):
    app, ids = build(database_url)
    yield app, ids
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def protected(database_url):
    """The same accounts with real CSRF protection."""
    app, ids = build(database_url, WTF_CSRF_ENABLED=True)
    yield app, ids
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def token(page):
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)


def login(app, name="worker", **extra):
    client = app.test_client()
    data = {"email": name + "@example.invalid", "password": PASSWORD, **extra}
    if app.config["WTF_CSRF_ENABLED"]:
        data["csrf_token"] = token(client.get("/login"))
    assert client.post("/login", data=data).status_code == 302
    return client


def next_working_day(days=1):
    day = today() + timedelta(days=days)
    while day.weekday() > 4 or day in holidays(day.year):
        day += timedelta(days=1)
    return day


# ── Sessions and forms ──

def test_dashboard_left_open_all_day_can_still_clock_out(protected, monkeypatch):
    app, ids = protected
    client = login(app)
    opened = token(client.get("/"))
    assert client.post("/picagens/entrada", data={"csrf_token": opened}).status_code == 302
    now = time.time()
    monkeypatch.setattr(time, "time", lambda: now + 10 * 3600)
    assert client.post("/picagens/saida", data={"csrf_token": opened}).status_code == 302
    with app.app_context():
        assert WorkSession.query.filter_by(user_id=ids["worker"]).one().end is not None


def test_out_of_date_form_explains_itself_and_links_back(protected):
    app, _ids = protected
    client = login(app)
    response = client.post("/tarefas/nova", data={"csrf_token": "stale", "title": "x"})
    assert response.status_code == 400
    assert "o pedido não foi guardado" in response.text and 'href="/tarefas/nova"' in response.text
    # A sign-in page whose session cookie is gone offers a fresh form instead of an error page.
    guest = app.test_client()
    response = guest.post("/login", data={"csrf_token": "stale", "email": "worker@example.invalid", "password": PASSWORD})
    assert response.status_code == 400 and "A página de início de sessão expirou" in response.text
    assert guest.post("/login", data={"csrf_token": token(response), "email": "worker@example.invalid",
                                      "password": PASSWORD}).status_code == 302


@pytest.mark.parametrize("address,landing", [
    ("/picagens/entrada", "/picagens/"), ("/ferias/pedir", "/ferias/"), ("/tarefas/nova", "/tarefas/nova"),
])
def test_signing_in_after_an_expired_form_opens_a_real_page(staff, address, landing):
    app, _ids = staff
    client = app.test_client()
    response = client.post(address, data={})
    assert response.status_code == 302
    assert parse_qs(urlsplit(response.location).query)["next"] == [landing]
    assert "o último pedido não foi guardado" in client.get(response.location).text
    response = client.post(response.location, data={"email": "worker@example.invalid", "password": PASSWORD})
    assert response.location == landing and client.get(landing).status_code == 200


def test_sign_in_ignores_a_post_only_return_address(staff):
    app, _ids = staff
    response = app.test_client().post("/login?next=/picagens/entrada",
                                      data={"email": "worker@example.invalid", "password": PASSWORD})
    assert response.location == "/"


# ── Input the database or the calendar cannot use ──

@pytest.mark.parametrize("address", [
    "/tarefas/99999999999999999999/editar", "/tarefas/?user=99999999999999999999",
    "/picagens/?user=99999999999999999999", "/ferias/?user=99999999999999999999",
])
def test_oversized_numbers_are_not_server_errors(staff, address):
    app, _ids = staff
    assert login(app, "admin").get(address).status_code in (200, 400, 404)


def test_nul_characters_are_not_server_errors(staff):
    app, _ids = staff
    client = login(app)
    assert client.get("/tarefas/?projeto=%00").status_code in (200, 400)
    assert client.post("/tarefas/nova", data={"date": "2026-12-01", "title": "a\0b", "hours": "1"}).status_code in (302, 400)
    assert client.get("/").status_code == 200


def test_leave_with_a_two_digit_year_is_rejected(staff):
    app, _ids = staff
    client = login(app)
    data = {"kind": "formacao", "start_date": "0026-07-01", "end_date": "0026-07-03"}
    response = client.post("/ferias/pedir", data=data)
    assert response.status_code == 400 and "quatro algarismos" in response.text
    assert client.post("/ferias/prever", data=data).status_code == 400
    with app.app_context():
        assert LeaveRequest.query.count() == 0


@pytest.mark.parametrize("end", ["", "2099-01-05T18:00"])
def test_attendance_cannot_be_recorded_in_the_future(staff, end):
    app, ids = staff
    response = login(app, "admin").post("/picagens/nova", data={
        "user_id": ids["worker"], "start": "2099-01-05T09:00", "end": end, "reason": "Typing mistake"})
    assert response.status_code == 400 and "não pode ser no futuro" in response.text
    # The mistake no longer blocks the employee's own clock.
    assert "Entrada registada" in login(app).post("/picagens/entrada", follow_redirects=True).text


# ── Failures ──

def test_error_page_renders_without_a_database(staff):
    app, _ids = staff
    session = login(app).get_cookie("session").value
    broken = create_app({"SECRET_KEY": app.config["SECRET_KEY"],
                         "SQLALCHEMY_DATABASE_URI": "postgresql+psycopg://nobody:none@127.0.0.1:1/none"})
    client = broken.test_client()
    client.set_cookie("session", session)
    response = client.get("/")
    assert response.status_code == 503
    assert "temporariamente indisponível" in response.text and "Traceback" not in response.text


def test_dropped_database_connections_are_replaced(staff):
    app, _ids = staff
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("PostgreSQL connections")
        client = login(app)
        db.session.remove()
        database = db.engine.url
        killer = db.create_engine(database, isolation_level="AUTOCOMMIT")
        with db.engine.connect() as pooled:
            pid = pooled.execute(text("SELECT pg_backend_pid()")).scalar()
        with killer.connect() as connection:
            connection.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
        killer.dispose()
    assert client.get("/").status_code == 200


# ── Response policy ──

def test_static_files_are_cacheable_and_pages_are_not(staff):
    app, _ids = staff
    client = login(app)
    page = client.get("/")
    assert page.headers["Cache-Control"] == "no-store"
    address = re.search(r'href="(/static/style\.css\?v=[0-9a-f]+)"', page.text).group(1)
    versioned = client.get(address)
    assert "immutable" in versioned.headers["Cache-Control"]
    assert "Set-Cookie" not in versioned.headers and "Cookie" not in versioned.headers.get("Vary", "")
    for stale in ("/static/style.css", "/static/style.css?v=000000000000"):
        assert client.get(stale).headers["Cache-Control"] == "no-cache"
    # The page shown for a missing file carries the account name, so it is never cacheable.
    missing = client.get("/static/brand/missing.woff2")
    assert missing.status_code == 404 and "Worker" in missing.text
    assert missing.headers["Cache-Control"] == "no-store" and "Cookie" in missing.headers["Vary"]


def test_only_the_page_inline_script_may_run(staff):
    app, _ids = staff
    client = login(app, "admin")
    nonces = set()
    for address in ("/", "/tarefas/", "/ferias/", "/calendario/", "/calendario/evento/novo", "/admin/utilizadores/novo"):
        response = client.get(address)
        policy = re.search(r"script-src ([^;]+);", response.headers["Content-Security-Policy"]).group(1)
        nonce = re.search(r"'nonce-([^']+)'", policy).group(1)
        assert "unsafe-inline" not in policy
        inline = [tag for tag in re.findall(r"<script([^>]*)>", response.text) if "src=" not in tag and "json" not in tag]
        assert inline and all(f'nonce="{nonce}"' in tag for tag in inline)
        assert not re.search(r"<[^>]+\son[a-z]+=", response.text), address
        nonces.add(nonce)
    assert len(nonces) == 6


# ── Workflow continuity ──

def test_former_employees_leave_the_team_availability(staff):
    app, ids = staff
    day = next_working_day()
    with app.app_context():
        record = leave.create(ids["other"], "ferias", day, day, "")
        leave.transition(db.session.get(User, ids["admin"]), record, "aprovar")
        db.session.commit()
    client = login(app)
    feed = f"/calendario/eventos?start={today()}&end={today() + timedelta(days=20)}"
    assert "Other" in client.get("/").text and "Other" in client.get(feed).text
    with app.app_context():
        db.session.get(User, ids["other"]).active = False
        db.session.commit()
    assert "Other" not in client.get("/").text and "Other" not in client.get(feed).text


def test_editing_a_task_returns_to_the_list_it_came_from(staff):
    app, ids = staff
    with app.app_context():
        task = TaskEntry(user_id=ids["worker"], date=datetime(2026, 3, 10).date(), title="Task", hours=1)
        db.session.add(task)
        db.session.commit()
        task_id = task.id
    client = login(app, "admin")
    origin = "/tarefas/?mes=2026-03&projeto=A"
    page = client.get(f"/tarefas/{task_id}/editar", query_string={"next": origin}).text
    assert page.count("/tarefas/?mes=2026-03&amp;projeto=A") == 2  # Hidden return address and Cancel.
    data = {"user_id": ids["worker"], "date": "2026-03-11", "title": "Task", "project_id": "", "hours": "1", "next": origin}
    assert client.post(f"/tarefas/{task_id}/editar", data=data).location == origin
    # An entry moved to another month opens where it can be seen.
    moved = client.post(f"/tarefas/{task_id}/editar", data={**data, "date": "2026-04-02"}).location
    assert parse_qs(urlsplit(moved).query)["mes"] == ["2026-04"]
    # Rejected input keeps the return address; a foreign one is never followed.
    assert 'name="next" value="/tarefas/?mes=2026-03' in client.post(f"/tarefas/{task_id}/editar", data={**data, "title": ""}).text
    assert client.post(f"/tarefas/{task_id}/editar", data={**data, "next": "//evil.invalid"}).location.startswith("/tarefas/")


def test_new_records_name_the_right_person(staff):
    app, ids = staff
    client = login(app, "admin")
    selected = lambda page: re.findall(r'<option value="(\d+)" selected>', page)
    assert selected(client.get("/tarefas/nova").text) == [str(ids["admin"])]
    assert selected(client.get(f"/tarefas/nova?user={ids['worker']}").text) == [str(ids["worker"])]
    # A manual clock entry has no safe default: the employee must be chosen.
    page = client.get("/picagens/nova").text
    assert selected(page) == [] and '<option value="">Escolha um colaborador</option>' in page


def test_time_fields_ask_for_seconds_only_when_the_record_has_them(staff):
    app, ids = staff
    with app.app_context():
        record = WorkSession(user_id=ids["worker"], start=datetime(2026, 3, 10, 9, 0, 11, tzinfo=UTC),
                             end=datetime(2026, 3, 10, 12, 0, tzinfo=UTC))
        db.session.add(record)
        db.session.commit()
        record_id = record.id
    client = login(app, "admin")
    steps = lambda page: re.findall(r'type="datetime-local" step="(\d+)"', page)
    assert steps(client.get("/picagens/nova").text) == ["60", "60"]
    assert steps(client.get(f"/picagens/{record_id}/editar").text) == ["1", "60"]
    assert "mes=2026-03" in client.get(f"/picagens/{record_id}/historico").text


def test_forgotten_clock_out_is_pointed_out(staff):
    app, ids = staff
    with app.app_context():
        db.session.add(WorkSession(user_id=ids["worker"], start=datetime.now(UTC) - timedelta(hours=13)))
        db.session.add(WorkSession(user_id=ids["other"], start=datetime.now(UTC) - timedelta(hours=1)))
        db.session.commit()
    assert "há mais de 12 horas" in login(app).get("/").text
    assert "há mais de 12 horas" not in login(app, "other").get("/").text
    admin = login(app, "admin")
    directory = admin.get("/admin/utilizadores").text
    assert directory.count("A trabalhar desde") == 2 and directory.count("is-late") == 1
    response = admin.post(f"/admin/utilizadores/{ids['worker']}", follow_redirects=True, data={
        "name": "Worker", "email": "worker@example.invalid", "vacation_days": "22"})
    assert "ainda tem uma picagem em aberto" in response.text


def test_dashboard_lists_team_events_for_the_week(staff):
    app, ids = staff
    midnight = datetime.combine(today(), clock.min)
    with app.app_context():
        for title, start, end, all_day in (
                ("Ongoing trip", midnight - timedelta(days=2), midnight, True),
                ("Tomorrow meeting", midnight + timedelta(days=1, hours=15), None, False),
                ("Ended at midnight", midnight - timedelta(hours=2), midnight, False),
                ("Next month", midnight + timedelta(days=30), None, False)):
            db.session.add(Event(title=title, start=start, end=end, all_day=all_day, created_by_id=ids["admin"]))
        db.session.commit()
    page = login(app).get("/").text
    assert "Ongoing trip" in page and "Tomorrow meeting" in page
    assert "Ended at midnight" not in page and "Next month" not in page


def test_year_specific_allowance_can_be_removed(staff):
    app, ids = staff
    admin, address = login(app, "admin"), f"/admin/utilizadores/{ids['worker']}"
    form = {"name": "Worker", "email": "worker@example.invalid", "active": "1", "vacation_days": "0"}
    year = next_working_day(400).year
    assert admin.post(address, data={**form, "allowance_year": str(year), "allowance_days": "5"}).status_code == 302
    with app.app_context():
        day = next_working_day(400)
        leave.create(ids["worker"], "ferias", day, day, "")
        db.session.commit()
    # Reserved days still need cover once the specific allowance is gone.
    assert admin.post(address, data={**form, "remove_allowance": str(year)}).status_code == 400
    assert admin.post(address, data={**form, "vacation_days": "22", "remove_allowance": str(year)}).status_code == 302
    with app.app_context():
        assert LeaveAllowance.query.count() == 0


def test_rejected_calendar_dialog_shows_the_message_beside_the_form(staff):
    app, _ids = staff
    response = login(app).post("/calendario/evento", data={
        "title": "Kept title", "start": "2026-03-10T10:00", "end": "2026-03-10T09:00"})
    assert response.status_code == 400
    assert "O fim tem de ser posterior ao início." in response.text and 'value="Kept title"' in response.text
    assert 'id="event-dialog"' not in response.text


def test_concurrent_unique_and_foreign_key_integrity_errors_return_conflict_not_500(staff):
    from sqlalchemy.exc import IntegrityError

    app, _ids = staff
    app.config["PROPAGATE_EXCEPTIONS"] = False

    class _FakeOrig(Exception):
        def __init__(self, sqlstate, message=""):
            super().__init__(message)
            self.sqlstate = sqlstate

    @app.route("/_test_conflict/<kind>")
    def _test_conflict(kind):
        if kind == "unique":
            raise IntegrityError("INSERT", {}, _FakeOrig("23505", "duplicate key"))
        if kind == "fk":
            raise IntegrityError("UPDATE", {}, _FakeOrig("23503", "foreign key violation"))
        raise IntegrityError("INSERT", {}, _FakeOrig("23514", "check constraint violated"))

    client = login(app)
    for kind in ("unique", "fk"):
        res = client.get(f"/_test_conflict/{kind}")
        assert res.status_code == 409 and "alterado entretanto" in res.text
    res = client.get("/_test_conflict/check")
    assert res.status_code == 500
