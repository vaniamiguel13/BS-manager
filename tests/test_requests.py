"""Remote-work visibility, leave recorded by administrators and attendance correction requests."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from threading import Barrier

import pytest
from flask_migrate import downgrade, upgrade
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import create_app, db
from app.models import AttendanceAudit, AttendanceRequest, LeaveAudit, LeaveRequest, User, WorkSession
from app.services import attendance, attendance_requests
from app.utils import today

from test_resilience import build, login

UTC = timezone.utc
FEED = "/calendario/eventos?start=2026-10-01&end=2026-11-01"


@pytest.fixture
def staff(database_url):
    app, ids = build(database_url)
    yield app, ids
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def add(app, *records):
    with app.app_context():
        db.session.add_all(records)
        db.session.commit()
        return [record.id for record in records]


def leave(user_id, kind, start, end, status="aprovado", reason="Private reason"):
    return LeaveRequest(user_id=user_id, kind=kind, start_date=start, end_date=end, status=status, reason=reason)


def worked(app, user_id, start=datetime(2026, 10, 5, 8, tzinfo=UTC), hours=14):
    return add(app, WorkSession(user_id=user_id, start=start, end=start + timedelta(hours=hours), note="Office"))[0]


def ask(client, session_id=None, **values):
    data = {"start": "2026-10-05T09:00", "end": "2026-10-05T18:00", "note": "Office", "reason": "Forgot to clock out",
            "version": 1, **values}
    return client.post(f"/picagens/{session_id}/pedir" if session_id else "/picagens/pedir", data=data)


def decide(client, request_id, decision="aprovar", version=1, note=""):
    return client.post(f"/picagens/pedidos/{request_id}/rever",
                       data={"decision": decision, "version": version, "review_note": note})


# Remote work

def test_colleagues_see_remote_work_but_no_other_leave_type(staff):
    app, ids = staff
    day = date(2026, 10, 12)
    add(app, leave(ids["worker"], "teletrabalho", day, day),
        leave(ids["worker"], "formacao", day + timedelta(1), day + timedelta(1)),
        leave(ids["worker"], "teletrabalho", day + timedelta(2), day + timedelta(2), status="pendente"))
    titles = [event["title"] for event in login(app, "other").get(FEED).json if event.get("kind") == "ausencia"]
    assert sorted(titles) == ["Worker – Indisponível", "Worker – Teletrabalho"]
    assert "Private reason" not in login(app, "other").get(FEED).text


def test_dashboard_lists_remote_colleagues_as_working(staff):
    app, ids = staff
    day = today()
    add(app, leave(ids["worker"], "teletrabalho", day, day + timedelta(20)),
        leave(ids["admin"], "teletrabalho", day, day),
        leave(ids["admin"], "baixa", day, day),
        leave(ids["other"], "teletrabalho", day + timedelta(3), day + timedelta(3)))
    page = login(app, "other").get("/").text
    out, remote = page.split("Fora hoje")[1].split("Em teletrabalho hoje")
    assert "Admin" in out and "Indisponível" in out and "Worker" not in out
    assert "Worker" in remote and "Admin" not in remote.split("</section>")[0]
    assert "Ausências a seguir" not in page  # Future remote work is not an absence.


def test_sick_leave_can_coincide_with_remote_work_but_not_with_another_absence(staff):
    app, ids = staff
    add(app, leave(ids["worker"], "teletrabalho", date(2026, 10, 1), date(2026, 10, 30)))
    client = login(app)
    values = {"kind": "baixa", "start_date": "2026-10-12", "end_date": "2026-10-13"}
    assert client.post("/ferias/pedir", data=values).status_code == 302
    assert client.post("/ferias/pedir", data={**values, "kind": "ferias"}).status_code == 409
    assert client.post("/ferias/pedir", data={**values, "kind": "teletrabalho"}).status_code == 409


@pytest.mark.parametrize("kind", ["baixa", "teletrabalho"])
def test_database_still_rejects_overlaps_within_each_group(staff, kind):
    app, ids = staff
    day = date(2026, 10, 12)
    other = "ferias" if kind == "baixa" else "teletrabalho"
    add(app, leave(ids["worker"], kind, day, day), leave(ids["worker"], "falta" if kind == "teletrabalho" else "teletrabalho", day, day))
    with pytest.raises(IntegrityError):
        add(app, leave(ids["worker"], other, day, day, status="pendente"))


# Leave recorded by an administrator

def test_admin_records_approved_leave_for_an_employee(staff):
    app, ids = staff
    admin = login(app, "admin")
    page = admin.get(f"/ferias/?user={ids['worker']}").text
    assert "Registar e aprovar" in page and f'name="user_id" value="{ids["worker"]}"' in page
    response = admin.post("/ferias/pedir", data={"user_id": ids["worker"], "kind": "baixa", "start_date": "2026-10-12",
                                                 "end_date": "2026-10-13", "reason": "Called in sick"})
    assert response.status_code == 302 and f"user={ids['worker']}" in response.location
    with app.app_context():
        record = LeaveRequest.query.one()
        assert (record.user_id, record.status, record.reviewer_id) == (ids["worker"], "aprovado", ids["admin"])
        assert [(row.action, row.actor_id) for row in LeaveAudit.query.order_by(LeaveAudit.id)] == [
            ("request", ids["admin"]), ("aprovar", ids["admin"])]
    assert "Called in sick" in login(app).get(f"/ferias/{record.id}/historico").text


def test_admin_estimate_and_balance_use_the_chosen_employee(staff):
    app, ids = staff
    with app.app_context():
        db.session.get(User, ids["worker"]).vacation_days = 1
        db.session.commit()
    admin = login(app, "admin")
    values = {"user_id": ids["worker"], "kind": "ferias", "start_date": "2026-10-12"}
    assert admin.post("/ferias/prever", data=values).json["years"][0]["available"] == 1
    response = admin.post("/ferias/pedir", data={**values, "end_date": "2026-10-13", "reason": "Kept text"})
    assert response.status_code == 409
    assert "Kept text" in response.text and f'name="user_id" value="{ids["worker"]}"' in response.text
    with app.app_context():
        assert LeaveRequest.query.count() == LeaveAudit.query.count() == 0


def test_employees_can_only_request_leave_for_themselves(staff):
    app, ids = staff
    client = login(app)
    client.post("/ferias/pedir", data={"user_id": ids["other"], "kind": "baixa", "start_date": "2026-10-12"})
    with app.app_context():
        record = LeaveRequest.query.one()
        assert (record.user_id, record.status) == (ids["worker"], "pendente")


def test_admin_requests_for_themselves_still_wait_for_a_decision(staff):
    app, ids = staff
    login(app, "admin").post("/ferias/pedir", data={"user_id": ids["admin"], "kind": "ferias", "start_date": "2026-10-12"})
    with app.app_context():
        assert LeaveRequest.query.one().status == "pendente"


# Attendance correction requests

def test_approved_request_corrects_the_record_with_history(staff):
    app, ids = staff
    session_id = worked(app, ids["worker"])
    client, admin = login(app), login(app, "admin")
    assert "Pedir correção" in client.get("/picagens/?mes=2026-10").text
    assert 'value="2026-10-05T09:00:00"' in client.get(f"/picagens/{session_id}/pedir").text
    assert ask(client, session_id).status_code == 302
    page = client.get("/picagens/?mes=2026-10").text
    assert "Correção pedida" in page and "Forgot to clock out" in page
    with app.app_context():
        assert db.session.get(WorkSession, session_id).hours == 14  # Unchanged until someone approves it.
        request_id = AttendanceRequest.query.one().id
    assert "Picagens (1)" in admin.get("/").text
    review = admin.get("/picagens/").text
    assert "05/10/2026 09:00 – 23:00" in review and "05/10/2026 09:00 – 18:00" in review
    assert decide(admin, request_id, note="Confirmed").status_code == 302
    with app.app_context():
        record, audit = db.session.get(WorkSession, session_id), AttendanceAudit.query.one()
        assert record.hours == 9 and record.edited_by_id == ids["admin"]
        assert (audit.actor_id, audit.action, audit.reason) == (ids["admin"], "correct", "Pedido do colaborador: Forgot to clock out")
    page = client.get("/picagens/?mes=2026-10").text
    assert "Aprovado" in page and "Decisão de Admin" in page and "Confirmed" in page
    assert decide(admin, request_id, version=2).status_code == 409


def test_missing_record_is_created_only_on_approval(staff):
    app, ids = staff
    assert ask(login(app), note="Remote").status_code == 302
    with app.app_context():
        assert WorkSession.query.count() == 0
        request_id = AttendanceRequest.query.one().id
    assert decide(login(app, "admin"), request_id).status_code == 302
    with app.app_context():
        record = WorkSession.query.one()
        assert (record.user_id, record.hours, record.note) == (ids["worker"], 9, "Remote")
        assert AttendanceRequest.query.one().session_id == record.id and AttendanceAudit.query.one().action == "manual"


def test_rejected_and_withdrawn_requests_change_nothing_and_can_be_repeated(staff):
    app, ids = staff
    session_id = worked(app, ids["worker"])
    client, admin = login(app), login(app, "admin")
    for finish in (lambda i: decide(admin, i, "rejeitar", note="Not agreed"),
                   lambda i: client.post(f"/picagens/pedidos/{i}/cancelar", data={"version": 1})):
        assert ask(client, session_id).status_code == 302
        assert ask(client, session_id).status_code == 409  # One pending request per record.
        with app.app_context():
            pending = AttendanceRequest.query.filter_by(status="pendente").one().id
        assert finish(pending).status_code == 302
    with app.app_context():
        assert sorted(row.status for row in AttendanceRequest.query) == ["cancelado", "rejeitado"]
        assert db.session.get(WorkSession, session_id).hours == 14 and AttendanceAudit.query.count() == 0


def test_request_cannot_be_approved_after_the_record_changed(staff):
    app, ids = staff
    session_id = worked(app, ids["worker"])
    assert ask(login(app), session_id).status_code == 302
    with app.app_context():
        record = db.session.get(WorkSession, session_id)
        attendance.correct(ids["admin"], ids["worker"], record.start, record.start + timedelta(hours=8), "", "Direct",
                           session_id=session_id, version=1)
        db.session.commit()
        request_id = AttendanceRequest.query.one().id
    admin = login(app, "admin")
    assert 'value="aprovar"' not in admin.get("/picagens/").text
    response = decide(admin, request_id)
    assert response.status_code == 409 and "já não pode ser aprovado" in response.text
    assert decide(admin, request_id, "rejeitar").status_code == 302
    with app.app_context():
        assert db.session.get(WorkSession, session_id).hours == 8


def test_overlap_is_refused_when_asking_and_when_approving(staff):
    app, ids = staff
    client = login(app)
    assert ask(client).status_code == 302
    assert ask(client, start="2026-10-05T17:00", end="2026-10-05T19:00").status_code == 409  # Another pending request.
    worked(app, ids["worker"])
    with app.app_context():
        request_id = AttendanceRequest.query.one().id
    response = decide(login(app, "admin"), request_id)
    assert response.status_code == 409 and "sobrepõe-se a outra picagem" in response.text
    assert ask(client, start="2026-10-05T22:00", end="2026-10-05T23:30").status_code == 409
    with app.app_context():
        assert WorkSession.query.count() == AttendanceRequest.query.count() == 1


@pytest.mark.parametrize("values,message", [
    ({"end": ""}, "Indique a hora de saída."),
    ({"end": "2026-10-05T08:00"}, "posterior à entrada"),
    ({"end": "2099-10-05T18:00"}, "não pode ser no futuro"),
    ({"reason": " "}, "Indique o motivo do pedido"),
    ({"reason": "x" * 401}, "Indique o motivo do pedido"),
    ({"end": "2026-10-05T23:00:00"}, "Altere a entrada"),
    ({"start": "2026-10-25T01:30", "end": "2026-10-25T09:00"}, "ocorre duas vezes"),
])
def test_unusable_requests_are_explained_and_keep_what_was_typed(staff, values, message):
    app, ids = staff
    response = ask(login(app), worked(app, ids["worker"]), **{"reason": "Typed reason", **values})
    assert response.status_code == 400 and message in response.text
    assert values.get("reason", "Typed reason") in response.text
    with app.app_context():
        assert AttendanceRequest.query.count() == 0


def test_requests_are_private_and_decided_by_administrators(staff):
    app, ids = staff
    session_id = worked(app, ids["worker"])
    client, other, admin = login(app), login(app, "other"), login(app, "admin")
    assert ask(other, session_id).status_code == 403 and other.get(f"/picagens/{session_id}/pedir").status_code == 403
    ask(client, session_id)
    with app.app_context():
        request_id = AttendanceRequest.query.one().id
    assert decide(client, request_id).status_code == decide(other, request_id).status_code == 403
    assert other.post(f"/picagens/pedidos/{request_id}/cancelar", data={"version": 1}).status_code == 403
    assert "Forgot to clock out" not in other.get(f"/picagens/?mes=2026-10&user={ids['worker']}").text
    assert app.test_client().get("/picagens/pedir").status_code == 302
    # Administrators correct their own records directly.
    assert admin.get("/picagens/pedir").location.startswith("/picagens/nova")


def test_open_and_annulled_records_cannot_be_requested(staff):
    app, ids = staff
    open_id = add(app, WorkSession(user_id=ids["worker"], start=datetime(2026, 10, 5, 8, tzinfo=UTC)))[0]
    client = login(app)
    assert ask(client, open_id).status_code == 409
    with app.app_context():
        attendance.void(ids["admin"], db.session.get(WorkSession, open_id), 1, "Duplicate")
        db.session.commit()
    assert client.get(f"/picagens/{open_id}/pedir").status_code == 409


def test_late_clock_out_leads_to_the_request_form(staff):
    app, ids = staff
    start = datetime.now(UTC) - timedelta(hours=20)
    session_id = add(app, WorkSession(user_id=ids["worker"], start=start))[0]
    client = login(app)
    assert "indique a seguir a hora certa" in client.get("/").text
    response = client.post("/picagens/saida")
    assert response.status_code == 302 and response.location == f"/picagens/{session_id}/pedir"
    client.post("/picagens/entrada")
    assert client.post("/picagens/saida").location == "/"


def test_database_allows_one_pending_request_per_record(staff):
    app, ids = staff
    session_id = worked(app, ids["worker"])
    start = datetime(2026, 10, 5, 8, tzinfo=UTC)
    values = dict(user_id=ids["worker"], session_id=session_id, session_version=1, start=start,
                  end=start + timedelta(hours=1), reason="Direct")
    add(app, AttendanceRequest(**values, status="rejeitado"), AttendanceRequest(**values))
    with pytest.raises(IntegrityError):
        add(app, AttendanceRequest(**values))


def test_postgres_competing_decisions_apply_a_request_once(staff):
    app, ids = staff
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Row-lock concurrency is verified on PostgreSQL")
    ask(login(app))
    with app.app_context():
        request_id = AttendanceRequest.query.one().id
    barrier = Barrier(2)

    def approve(_):
        with app.app_context():
            proposal = db.session.get(AttendanceRequest, request_id)
            barrier.wait(timeout=10)
            try:
                attendance_requests.review(ids["admin"], proposal, "aprovar", "", 1)
                db.session.commit()
                return True
            except attendance.AttendanceError:
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve, range(2))) == [False, True]
    with app.app_context():
        assert WorkSession.query.count() == AttendanceAudit.query.count() == 1


# Migration

def test_upgrade_keeps_existing_leave_and_downgrade_refuses_to_lose_requests(database_url):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": database_url})
    day = date(2026, 10, 12)
    try:
        with app.app_context():
            upgrade(revision="0003_staff")
            # The models of today know columns that this older database does not have.
            db.session.execute(text("""INSERT INTO "user" (id, name, email, password_hash, is_admin, active, vacation_days, color, created_at, session_token)
                VALUES (1, 'Synthetic', 'synthetic@example.invalid', 'unused', false, true, 22, '#3b82f6', '2026-10-01', 'synthetic')"""))
            older = text("INSERT INTO leave_request (user_id, kind, start_date, end_date, reason, status, created_at) VALUES (1, :kind, :day, :day, '', 'pendente', '2026-10-01')")
            db.session.execute(older, {"kind": "teletrabalho", "day": day})
            db.session.commit()
            user_id = 1
            with pytest.raises(IntegrityError):
                db.session.execute(older, {"kind": "baixa", "day": day})
            db.session.rollback()
            upgrade()
            assert LeaveRequest.query.one().kind == "teletrabalho"
            db.session.commit()  # A migration waits for whoever is still reading the tables it changes.
            sick = add(app, leave(user_id, "baixa", day, day))[0]
            with pytest.raises(SystemExit):
                downgrade(revision="0003_staff")
            db.session.execute(text("DELETE FROM leave_request WHERE id = :id"), {"id": sick})
            start = datetime(2026, 10, 5, 8, tzinfo=UTC)
            db.session.add(AttendanceRequest(user_id=user_id, start=start, end=start + timedelta(hours=1), reason="Kept"))
            db.session.commit()
            with pytest.raises(SystemExit):
                downgrade(revision="0003_staff")
            db.session.execute(text("DELETE FROM attendance_request"))
            db.session.commit()
            downgrade(revision="0003_staff")
            with pytest.raises(IntegrityError):
                db.session.execute(older, {"kind": "baixa", "day": day})
            db.session.rollback()
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()
