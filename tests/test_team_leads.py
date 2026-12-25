"""Team leads review the leave and attendance corrections of whoever answers to them, and never learn about medical leave."""
from datetime import date, datetime, timezone

import pytest

from app import db
from app.models import AttendanceAudit, AttendanceRequest, LeaveAudit, LeaveRequest, StaffRecord, User, WorkSession

from test_people import concurrent, team  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_todo import together


def ask(app, ids, name, kind="ferias", start=date(2026, 3, 16), end=date(2026, 3, 17), reason="", status=LeaveRequest.PENDING):
    """A leave request as if that person had sent it."""
    response = login(app, name).post("/ferias/pedir", data={"kind": kind, "start_date": start.isoformat(), "end_date": end.isoformat(), "reason": reason})
    assert response.status_code == 302, response.text
    with app.app_context():
        leave_id = LeaveRequest.query.order_by(LeaveRequest.id.desc()).first().id
    if status == LeaveRequest.APPROVED:
        assert login(app, "admin").post(f"/ferias/{leave_id}/rever", data={"decision": "aprovar", "version": 1}).status_code == 302
    return leave_id


def test_a_lead_decides_for_their_team_and_nobody_else(team):  # noqa: F811
    app, ids = team
    mine, others, own = ask(app, ids, "mate", reason="Viagem combinada"), ask(app, ids, "other", reason="Assunto do Other"), ask(app, ids, "worker")
    lead = login(app)
    page = lead.get("/ferias/").text
    assert "Viagem combinada" in page and "Assunto do Other" not in page and f"/ferias/{mine}/rever" in page
    for leave_id in (others, own):
        assert f"/ferias/{leave_id}/rever" not in page
        assert lead.post(f"/ferias/{leave_id}/rever", data={"decision": "aprovar", "version": 1}).status_code == 403
    for name in ("mate", "other", "hr", "finance"):
        assert login(app, name).post(f"/ferias/{mine}/rever", data={"decision": "aprovar", "version": 1}).status_code == 403, name
    home = lead.get("/").text
    assert "Pedidos por aprovar" in home and "Pedidos por aprovar" not in login(app, "other").get("/").text
    assert lead.post(f"/ferias/{mine}/rever", data={"decision": "aprovar", "version": 1, "review_note": "Bom descanso"}).status_code == 302
    with app.app_context():
        assert db.session.get(LeaveRequest, mine).status == LeaveRequest.APPROVED
        assert [(item.action, item.actor_id) for item in LeaveAudit.query.filter_by(leave_id=mine).order_by(LeaveAudit.id)] == [("request", ids["mate"]), ("aprovar", ids["worker"])]


def test_a_lead_only_reads_the_leave_of_their_team(team):  # noqa: F811
    app, ids = team
    approved = ask(app, ids, "mate", reason="Motivo guardado", status=LeaveRequest.APPROVED)
    ask(app, ids, "other", reason="Assunto do Other")
    lead = login(app)
    page = lead.get(f"/ferias/?user={ids['mate']}").text
    assert "Férias" in page and "Motivo guardado" not in page, "The reason is only shown while the lead has to decide."
    assert 'id="leave-request"' not in page and f"/ferias/{approved}/historico" not in page
    assert lead.get(f"/ferias/{approved}/historico").status_code == 403 == lead.post(f"/ferias/{approved}/cancelar", data={"version": 2}).status_code
    # Asking for someone else shows their own page, and a request for another person is for themselves.
    assert "Assunto do Other" not in lead.get(f"/ferias/?user={ids['other']}").text
    lead.post("/ferias/pedir", data={"user_id": ids["mate"], "kind": "ferias", "start_date": "2026-04-13", "end_date": "2026-04-13"})
    with app.app_context():
        assert LeaveRequest.query.filter_by(user_id=ids["mate"]).count() == 1


@pytest.mark.parametrize("status", (LeaveRequest.PENDING, LeaveRequest.APPROVED))
def test_medical_leave_stays_between_the_person_and_administrators(team, status):  # noqa: F811
    app, ids = team
    leave_id = ask(app, ids, "mate", "baixa", date(2026, 3, 10), date(2026, 3, 12), "Consulta de cardiologia", status)
    day = "start=2026-03-01&end=2026-03-31"
    for name in ("worker", "other", "hr", "finance"):
        client = login(app, name)
        for path in ("/", "/ferias/", f"/ferias/?user={ids['mate']}", f"/equipa/{ids['mate']}", f"/calendario/eventos?{day}", f"/picagens/?user={ids['mate']}", "/projetos/carga", "/calendario/"):
            response = client.get(path)
            shown = response.text if "eventos" in path or "ferias" not in path else response.text.split('id="leave-request"')[0] + response.text.split("</form>")[-1]
            assert "cardiologia" not in response.text and "Baixa médica" not in shown and "Baixa m\\u00e9dica" not in shown, (name, path)
        assert client.get(f"/ferias/{leave_id}/historico").status_code == 403
        assert client.post(f"/ferias/{leave_id}/rever", data={"decision": "aprovar", "version": 1}).status_code == 403
    lead = login(app)
    page = lead.get("/ferias/").text if status == LeaveRequest.PENDING else lead.get(f"/ferias/?user={ids['mate']}").text
    assert "Indisponível" in page and "10/03/2026" in page
    if status == LeaveRequest.PENDING:
        assert "Só um administrador vê os detalhes e decide este pedido." in page and "Férias e ausências (1)" not in lead.get("/").text
    assert "cardiologia" in login(app, "mate").get("/ferias/").text + login(app, "mate").get(f"/ferias/{leave_id}/historico").text


def test_the_calendar_shows_a_lead_the_pending_requests_of_their_team(team):  # noqa: F811
    app, ids = team
    ask(app, ids, "mate")
    titles = {name: [item["title"] for item in login(app, name).get("/calendario/eventos?start=2026-03-01&end=2026-03-31").get_json() if "Mate" in item["title"]] for name in ("worker", "other", "mate", "admin")}
    assert titles["other"] == [] and len(titles["worker"]) == len(titles["mate"]) == len(titles["admin"]) == 1
    assert "Férias" in titles["worker"][0]


def test_a_lead_decides_corrections_and_sees_the_records_of_their_team(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        for name in ("mate", "other"):
            db.session.add(WorkSession(user_id=ids[name], start=datetime(2026, 3, 9, 9, tzinfo=timezone.utc), end=datetime(2026, 3, 9, 12, tzinfo=timezone.utc), note=f"Nota do {name}"))
        db.session.commit()
    for name in ("mate", "other"):
        response = login(app, name).post("/picagens/pedir", data={"start": "2026-03-06T09:00", "end": "2026-03-06T17:00", "reason": f"Esqueci-me ({name})", "note": ""})
        assert response.status_code == 302, response.text
    with app.app_context():
        proposals = {item.user_id: item.id for item in AttendanceRequest.query}
    lead = login(app)
    page = lead.get("/picagens/").text
    assert "Esqueci-me (mate)" in page and "Esqueci-me (other)" not in page
    assert "Nota do mate" in lead.get(f"/picagens/?user={ids['mate']}").text and "Nota do other" not in lead.get(f"/picagens/?user={ids['other']}").text
    decide = lambda client, name: client.post(f"/picagens/pedidos/{proposals[ids[name]]}/rever", data={"decision": "aprovar", "version": 1})  # noqa: E731
    assert decide(lead, "other").status_code == 403 == decide(login(app, "hr"), "mate").status_code == decide(login(app, "mate"), "mate").status_code
    assert decide(lead, "mate").status_code == 302
    with app.app_context():
        assert db.session.get(AttendanceRequest, proposals[ids["mate"]]).status == AttendanceRequest.APPROVED
        assert AttendanceAudit.query.order_by(AttendanceAudit.id.desc()).first().actor_id == ids["worker"]
        assert WorkSession.query.filter_by(user_id=ids["mate"]).count() == 2


def test_leading_ends_with_the_record(team):  # noqa: F811
    app, ids = team
    leave_id = ask(app, ids, "mate")
    lead = login(app)
    assert "Pedidos por aprovar" in lead.get("/").text
    with app.app_context():
        StaffRecord.query.filter_by(user_id=ids["mate"]).one().manager_id = ids["other"]
        db.session.commit()
    assert "Pedidos por aprovar" not in lead.get("/").text
    assert lead.post(f"/ferias/{leave_id}/rever", data={"decision": "aprovar", "version": 1}).status_code == 403
    assert login(app, "other").post(f"/ferias/{leave_id}/rever", data={"decision": "rejeitar", "version": 1}).status_code == 302


def test_a_former_colleague_no_longer_makes_someone_a_lead(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        db.session.get(User, ids["mate"]).active = False
        db.session.commit()
    page = login(app).get("/ferias/").text
    assert "Pedidos por aprovar" not in login(app).get("/").text and f'value="{ids["mate"]}"' not in page


def test_lead_and_administrator_deciding_at_once_leave_one_decision(concurrent):  # noqa: F811
    app, ids = concurrent
    leave_id = ask(app, ids, "mate")
    clients = ((login(app), "aprovar"), (login(app, "admin"), "rejeitar"))
    assert together([lambda client=client, decision=decision: client.post(f"/ferias/{leave_id}/rever", data={"decision": decision, "version": 1}) for client, decision in clients]) == [302, 409]
    with app.app_context():
        assert LeaveAudit.query.filter_by(leave_id=leave_id).count() == 2


def test_departed_team_members_are_only_reviewable_by_administrators(team):  # noqa: F811
    app, ids = team
    leave_id = ask(app, ids, "mate", reason="Travel example")
    mate = login(app, "mate")
    assert mate.post("/picagens/pedir", data={"start": "2026-03-06T09:00", "end": "2026-03-06T17:00", "reason": "Correction example"}).status_code == 302
    with app.app_context():
        correction_id = AttendanceRequest.query.one().id
        db.session.add(WorkSession(user_id=ids["mate"], start=datetime(2026, 3, 9, 9, tzinfo=timezone.utc), end=datetime(2026, 3, 9, 12, tzinfo=timezone.utc), note="Shift example"))
        db.session.add(StaffRecord(user_id=ids["other"], manager_id=ids["worker"]))
        db.session.get(User, ids["mate"]).active = False
        db.session.commit()
    lead, admin = login(app), login(app, "admin")
    paths = {
        "/ferias/": "Travel example",
        "/picagens/": "Correction example",
        f"/picagens/exportar?user={ids['mate']}&mes=2026-03": "Shift example",
    }
    for path, text in paths.items():
        assert text in admin.get(path).text
    visible = [path for path, text in paths.items() if text in lead.get(path).text]
    decisions = (f"/ferias/{leave_id}/rever", f"/picagens/pedidos/{correction_id}/rever")
    data = {"decision": "rejeitar", "version": 1}
    answers = [lead.post(path, data=data).status_code for path in decisions]
    assert (visible, answers) == ([], [403, 403])
    assert [admin.post(path, data=data).status_code for path in decisions] == [302, 302]


@pytest.mark.parametrize("kind", ["leave", "attendance"])
def test_a_reviewer_who_lost_the_team_during_a_request_cannot_decide(concurrent, kind):  # noqa: F811
    from app.services import attendance, attendance_requests, leave

    app, ids = concurrent
    if kind == "leave":
        ask(app, ids, "mate")
    else:
        response = login(app, "mate").post("/picagens/pedir", data={"start": "2026-03-06T09:00", "end": "2026-03-06T17:00", "reason": "Correction example"})
        assert response.status_code == 302
    with app.app_context():
        lead = db.session.get(User, ids["worker"])
        proposal = (LeaveRequest if kind == "leave" else AttendanceRequest).query.one()
        assert lead.leads(proposal.user)
        # Another transaction changes the manager after the route checked permission.
        with app.app_context():
            db.session.get(User, ids["mate"]).record.manager_id = ids["other"]
            db.session.commit()
        if kind == "leave":
            with pytest.raises(leave.LeaveError) as error:
                leave.transition(lead, proposal, "aprovar", version=1)
            assert error.value.status == 403
        else:
            with pytest.raises(attendance.AttendanceError) as error:
                attendance_requests.review(lead.id, proposal, "aprovar", "", 1)
            assert error.value.status_code == 403
        db.session.rollback()
        assert proposal.status == "pendente"


def test_review_lock_allows_other_months_to_reference_the_same_reviewer(concurrent):  # noqa: F811
    from app.services import hours, leave

    app, ids = concurrent
    with app.app_context():
        admin = db.session.get(User, ids["admin"])
        day = date(2026, 2, 10)
        leave.create(ids["mate"], "falta", day, day, "", actor=admin)
        # A simultaneous close needs a foreign-key reference to this administrator.
        # It must not wait behind the reviewer's lock while holding another employee's row.
        with app.app_context():
            db.session.execute(db.text("SET LOCAL lock_timeout = '1s'"))
            hours.close(db.session.get(User, ids["other"]), day.replace(day=1), db.session.get(User, ids["admin"]), None)
            db.session.commit()
        db.session.rollback()
