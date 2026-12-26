"""Half days, days carried over, the yearly map, holidays, people away at once and proof of a medical leave."""
import io
from datetime import date, datetime

import pytest
from sqlalchemy.exc import DatabaseError, IntegrityError

from app import db
from app.models import CompanyHoliday, LeaveCarryover, LeaveDocument, LeaveRequest, RecordChange, StaffRecord, StoredFile, User
from app.services import projects

from test_customers import PDF
from test_hours import leave
from test_people import team  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_todo import together


def ask(client, start, end="", kind="ferias", **values):
    return client.post("/ferias/pedir", data={"kind": kind, "start_date": start, "end_date": end, **values})


def balance(app, user_id, year=2026):
    with app.app_context():
        return db.session.get(User, user_id).vacation_balance(year)


# ── Half days ──

def test_a_half_day_takes_half_a_day_from_the_balance(team):  # noqa: F811
    app, ids = team
    client = login(app)
    preview = client.post("/ferias/prever", data={"kind": "ferias", "start_date": "2026-03-16", "end_date": "", "half": "manha"}).json
    assert (preview["working_days"], preview["years"][0]["remaining"]) == (.5, 21.5)
    page = ask(client, "2026-03-16", half="manha").headers["Location"]
    text = client.get(page).text
    assert "Pedido submetido (0,5 dias de trabalho)" in text and "16/03/2026 · Só de manhã" in text and "<strong>21,5</strong>" in text
    assert "<strong>21,5</strong> dias" in client.get("/").text.replace("</strong><", "</strong> <").replace("21,5 dias</strong>", "21,5</strong> dias")
    assert balance(app, ids["worker"]) == 21.5
    # The afternoon is still free, but not the whole day nor the same morning.
    assert ask(client, "2026-03-16", half="manha").status_code == 409 and ask(client, "2026-03-15", "2026-03-17").status_code == 409
    assert ask(client, "2026-03-16", half="tarde", kind="falta").status_code == 302
    client.post("/language", data={"language": "en", "next": "/"})
    assert "<strong>21.5</strong>" in client.get("/ferias/?ano=2026").text


@pytest.mark.parametrize("values", [{"half": "noite"}, {"half": "manha", "end": "2026-03-17"}])
def test_a_half_day_is_part_of_one_day(team, values):  # noqa: F811
    app, _ids = team
    refused = ask(login(app), "2026-03-16", **values)
    assert refused.status_code == 400 and "Meio dia só pode ser pedido para um único dia." in refused.text


def test_the_database_keeps_mornings_and_afternoons_apart(team):  # noqa: F811
    app, ids = team
    day = date(2026, 3, 16)
    leave(app, ids["worker"], day, half="manha")
    leave(app, ids["worker"], day, half="tarde")
    for values in ({"half": "tarde"}, {}, {"last": date(2026, 3, 20)}):
        with pytest.raises((IntegrityError, DatabaseError)):
            leave(app, ids["worker"], day, **values)
    with pytest.raises(IntegrityError):
        leave(app, ids["other"], day, date(2026, 3, 17), half="manha")


def test_everyone_sees_which_half(team):  # noqa: F811
    app, ids = team
    leave(app, ids["mate"], date(2026, 3, 10), half="tarde", kind="baixa")
    client = login(app, "other")
    events = client.get("/calendario/eventos?start=2026-03-01&end=2026-04-01").json
    assert next(item["title"] for item in events if item["kind"] == "ausencia") == "Mate – Indisponível · Só de tarde"
    assert "Indisponível · Só de tarde" in client.get("/").text
    assert "10/03/2026 · Só de tarde" in client.get("/ferias/mapa").text


def test_workload_uses_each_persons_hours_and_half_days(team):  # noqa: F811
    app, ids = team
    leave(app, ids["mate"], date(2026, 3, 11), half="manha")
    leave(app, ids["mate"], date(2026, 3, 12))
    with app.app_context():
        mate = db.session.get(User, ids["mate"])
        mate.daily_minutes = 360
        db.session.commit()
        _weeks, rows = projects.workload([mate], date(2026, 3, 10))
        # Six hours on Tuesday and Friday, three on Wednesday, none on Thursday.
        assert [cell.capacity for cell in rows[0].cells][:2] == [15, 30]


# ── Days carried over ──

def carry(app, days, until="2026-04-30", client=None, **values):
    client = client or login(app, "admin")
    page = client.get("/ferias/transitar?ano=2026").text
    seen = page.split('name="version" value="')[1].split('"')[0]
    return client.post("/ferias/transitar", data={"ano": 2026, "until": until, "version": seen, **{f"days_{user_id}": value for user_id, value in days.items()}, **values})


def test_days_carried_over_are_used_until_their_date(team, monkeypatch):  # noqa: F811
    app, ids = team
    leave(app, ids["worker"], date(2025, 3, 3), date(2025, 3, 14))
    page = login(app, "admin").get("/ferias/transitar").text
    assert "Dias transitados de 2025 para 2026" in page and page.count("<td data-label=\"Sobraram\">12</td>") == 1
    assert carry(app, {ids["worker"]: "2,5"}).status_code == 302
    assert balance(app, ids["worker"]) == 24.5
    client = login(app)
    assert "Transitados de 2025" in client.get("/ferias/").text and "dias, até 30/04" in client.get("/ferias/").text
    # Two days taken in time come from what was carried over; the half day left is lost in May.
    assert ask(client, "2026-04-27", "2026-04-28").status_code == 302
    assert balance(app, ids["worker"]) == 22.5
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 5, 4, 12))
    assert balance(app, ids["worker"]) == 22
    with app.app_context():
        assert [item.action for item in RecordChange.query.filter_by(kind="leave_carryover")] == ["criou"]


def test_days_carried_over_do_not_pay_for_later_leave(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        db.session.get(User, ids["worker"]).vacation_days = 2
        db.session.commit()
    carry(app, {ids["worker"]: "3"})
    client = login(app)
    late = ask(client, "2026-06-01", "2026-06-03")
    assert late.status_code == 409 and "os dias transitados só podem ser gozados até 30/04/2026" in late.text
    assert ask(client, "2026-04-06", "2026-04-08").status_code == 302 and ask(client, "2026-06-01", "2026-06-02").status_code == 302
    assert balance(app, ids["worker"]) == 0
    # What pays for leave already asked for cannot be taken back, neither here nor in the account.
    refused = carry(app, {ids["worker"]: "1"})
    assert refused.status_code == 400 and "já reservou estes dias" in refused.text
    assert carry(app, {ids["worker"]: ""}).status_code == 400
    assert balance(app, ids["worker"]) == 0
    account = {"name": "Worker", "email": "worker@example.invalid", "color": "#3b82f6", "active": "1"}
    admin = login(app, "admin")
    assert admin.post(f"/admin/utilizadores/{ids['worker']}", data={**account, "vacation_days": "1"}).status_code == 400
    assert admin.post(f"/admin/utilizadores/{ids['worker']}", data={**account, "vacation_days": "2"}).status_code == 302


def test_carrying_over_is_for_administrators_and_checks_each_field(team):  # noqa: F811
    app, ids = team
    assert login(app, "hr").get("/ferias/transitar").status_code == 403 and login(app).post("/ferias/transitar").status_code == 403
    for value in ("-1", "2,3", "400", "dois"):
        answer = carry(app, {ids["worker"]: value})
        assert answer.status_code == 400 and f'value="{value}"' in answer.text
    assert carry(app, {ids["worker"]: "2"}, until="2027-01-01").status_code == 400
    admin = login(app, "admin")
    page = admin.get("/ferias/transitar?ano=2026").text
    seen = page.split('name="version" value="')[1].split('"')[0]
    assert carry(app, {ids["worker"]: "2"}).status_code == 302
    # Someone who opened the page before that does not undo it.
    stale = admin.post("/ferias/transitar", data={"ano": 2026, "until": "2026-04-30", "version": seen})
    assert stale.status_code == 409 and "Valor guardado:" in stale.text
    with app.app_context():
        assert LeaveCarryover.query.one().days == 2


# ── Map ──

def test_the_map_shows_dates_and_not_reasons(team):  # noqa: F811
    app, ids = team
    leave(app, ids["mate"], date(2025, 12, 29), date(2026, 1, 2), kind="falta")
    leave(app, ids["mate"], date(2026, 7, 6), date(2026, 7, 10), status=LeaveRequest.PENDING)
    leave(app, ids["mate"], date(2026, 8, 3), kind="teletrabalho")
    colleague, lead = login(app, "other").get("/ferias/mapa?ano=2026").text, login(app).get("/ferias/mapa?ano=2026").text
    assert "29/12/2025 – 02/01/2026" in colleague and "06/07/2026" not in colleague and "Falta" not in colleague and "03/08/2026" not in colleague
    # Whoever decides sees the reason on the screen, but never on paper, because the printed map goes on a wall.
    assert '06/07/2026 – 10/07/2026<span class="no-print"> · Férias</span> (pendente)' in " ".join(lead.split())
    assert login(app).get("/ferias/mapa?ano=1").status_code == 400


# ── Holidays and the limit ──

def test_administrators_add_holidays_that_count_at_once(team):  # noqa: F811
    app, ids = team
    admin, client = login(app, "admin"), login(app)
    leave(app, ids["worker"], date(2026, 6, 22), date(2026, 6, 26))
    assert balance(app, ids["worker"]) == 17
    assert client.get("/ferias/feriados").status_code == 200 and "Novo feriado" not in client.get("/ferias/feriados").text
    for path in ("/ferias/feriados/novo", "/ferias/feriados/limite"):
        assert client.post(path, data={"name": "Meu", "day": "2026-06-24"}).status_code == 403
    assert admin.post("/ferias/feriados/novo", data={"name": "São João", "day": "2025-06-24", "yearly": "1"}).status_code == 302
    assert balance(app, ids["worker"]) == 18
    page = admin.get("/ferias/feriados?ano=2026").text
    assert "São João" in page and "Da empresa, todos os anos" in page and "São João" not in admin.get("/ferias/feriados?ano=2024").text
    clash = admin.post("/ferias/feriados/novo", data={"name": "Outro", "day": "2026-06-24"})
    assert clash.status_code == 400 and "Este dia já é feriado: São João." in clash.text
    assert "São João" in [item["title"] for item in client.get("/calendario/eventos?start=2026-06-01&end=2026-07-01").json]
    with app.app_context():
        holiday_id = CompanyHoliday.query.one().id
    path = f"/ferias/feriados/{holiday_id}"
    assert admin.post(path, data={"name": "São João", "day": "2026-06-24", "version": 1}).status_code == 302
    assert admin.post(path, data={"name": "Outro", "day": "2026-06-25", "version": 1}).status_code == 409
    assert "São João" not in admin.get("/ferias/feriados?ano=2027").text
    assert admin.post(path + "/apagar", data={"version": 1}).status_code == 409 and admin.post(path + "/apagar", data={"version": 2}).status_code == 302
    assert balance(app, ids["worker"]) == 17


def test_a_holiday_on_29_february_only_exists_in_leap_years(team):  # noqa: F811
    app, _ids = team
    admin = login(app, "admin")
    admin.post("/ferias/feriados/novo", data={"name": "Dia raro", "day": "2024-02-29", "yearly": "1"})
    assert [("Dia raro" in admin.get(f"/ferias/feriados?ano={year}").text) for year in (2024, 2026, 2028)] == [True, False, True]


def test_the_reviewer_is_warned_when_too_many_people_are_away(team):  # noqa: F811
    app, ids = team
    leave(app, ids["other"], date(2026, 3, 16), date(2026, 3, 17))
    leave(app, ids["hr"], date(2026, 3, 17), date(2026, 3, 18), kind="baixa")
    leave(app, ids["reader"], date(2026, 3, 17), kind="teletrabalho")
    leave(app, ids["mate"], date(2026, 3, 16), date(2026, 3, 20), status=LeaveRequest.PENDING)
    admin, lead = login(app, "admin"), login(app)
    page = lead.get("/ferias/").text
    assert "Também ausentes nestas datas: Hr, Other" in page.replace("other", "Other") and "ficam mais de" not in page
    assert admin.post("/ferias/feriados/limite", data={"limit": "0"}).status_code == 400
    assert admin.post("/ferias/feriados/limite", data={"limit": "2"}).status_code == 302
    assert "Com este pedido ficam mais de 2 pessoas fora em 17/03/2026." in lead.get("/ferias/").text
    admin.post("/ferias/feriados/limite", data={"limit": ""})
    assert "ficam mais de" not in lead.get("/ferias/").text


# ── Proof of a medical leave ──

def proof(content=PDF, name="baixa.pdf"):
    return {"file": (io.BytesIO(content), name)}


def test_only_the_person_and_people_open_the_proof(team):  # noqa: F811
    app, ids = team
    sick = leave(app, ids["mate"], date(2026, 3, 2), date(2026, 3, 6), kind="baixa")
    holiday = leave(app, ids["mate"], date(2026, 4, 6))
    mate = login(app, "mate")
    add = f"/ferias/{sick}/comprovativos"
    assert mate.post(add, data=proof()).status_code == 302 and mate.post(add, data=proof(b"MZ", "x.exe")).status_code == 400 and mate.post(add).status_code == 400
    assert mate.post(f"/ferias/{holiday}/comprovativos", data=proof()).status_code == 404
    with app.app_context():
        proof_id = LeaveDocument.query.one().id
    path, person = f"/ferias/comprovativos/{proof_id}", f"/equipa/{ids['mate']}"
    for name, status in (("mate", 200), ("admin", 200), ("hr", 200), ("reader", 200), ("worker", 403), ("other", 403), ("finance", 403)):
        client = login(app, name)
        answer = client.get(path)
        assert answer.status_code == status, name
        assert ("Comprovativos de baixa" in client.get(person).text) == (status == 200), name
        assert client.get(f"/ferias/{sick}/historico").status_code == (200 if name in ("mate", "admin") else 403), name
        if status == 200:
            assert "attachment" in answer.headers["Content-Disposition"]
        if name not in ("mate", "admin"):
            assert client.post(add, data=proof()).status_code == 403 and client.post(path + "/apagar").status_code == 403, name
    assert "comprovativo" not in login(app).get(f"/ferias/?user={ids['mate']}").text.lower()
    assert mate.post(path + "/apagar").status_code == 302
    with app.app_context():
        assert LeaveDocument.query.count() == StoredFile.query.count() == 0


def test_two_half_days_and_a_whole_day_asked_at_once(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    clients = [login(app) for _ in range(3)]
    asks = [{"half": "manha"}, {"half": "tarde"}, {}]
    answers = together([lambda client=client, values=values: ask(client, "2026-03-16", **values) for client, values in zip(clients, asks)])
    assert answers in ([302, 302, 409], [302, 409, 409])
    with app.app_context():
        assert db.session.get(User, ids["worker"]).vacation_balance(2026) == 21


def test_away_limit_warning_ignores_holidays(team):  # noqa: F811
    from app.services import leave, settings
    app, ids = team
    with app.app_context():
        settings.put(settings.AWAY_LIMIT, 1)
        admin = db.session.get(User, ids["admin"])
        # Approved leave spanning Portugal's Christmas holiday (25 Dec 2026, a Friday).
        leave.create(ids["worker"], "ferias", date(2026, 12, 24), date(2026, 12, 28), "", actor=admin)
        # Mate requests Dec 25 (holiday) and Dec 28 (working day): only Dec 28 should be flagged as crowded.
        proposal = leave.create(ids["mate"], "ferias", date(2026, 12, 25), date(2026, 12, 28), "")
        db.session.commit()
        found = leave.away(proposal)
        assert found.crowded == [date(2026, 12, 28)]


def test_retroactive_preview_matches_the_balance_after_carryover_expires(team, monkeypatch):  # noqa: F811
    app, ids = team
    assert carry(app, {ids["worker"]: "2,5"}).status_code == 302
    leave(app, ids["worker"], date(2026, 4, 27))
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 5, 5, 12))
    client = login(app)
    before = balance(app, ids["worker"])
    dates = {"kind": "ferias", "start_date": "2026-04-29", "end_date": "2026-05-04"}
    preview = client.post("/ferias/prever", data=dates).json
    assert preview["working_days"] == 3 and preview["years"][0]["available"] == before == 22
    assert balance(app, ids["worker"]) == before
    assert client.post("/ferias/pedir", data=dates).status_code == 302
    assert preview["years"][0]["remaining"] == balance(app, ids["worker"]) == 20.5


def test_away_warning_counts_only_shared_working_days(team):  # noqa: F811
    app, ids = team
    monday, wednesday = date(2026, 3, 16), date(2026, 3, 18)
    leave(app, ids["other"], monday, wednesday, working_weekdays="0,2")
    leave(app, ids["hr"], monday, wednesday, working_weekdays="1,2")
    leave(app, ids["mate"], monday, wednesday, status=LeaveRequest.PENDING)
    assert login(app, "admin").post("/ferias/feriados/limite", data={"limit": "2"}).status_code == 302
    page = login(app).get("/ferias/").text
    assert "Também ausentes nestas datas: Hr, Other" in page
    assert "Com este pedido ficam mais de 2 pessoas fora em 18/03/2026." in page


def test_review_only_names_colleagues_who_share_a_working_day(team):  # noqa: F811
    app, ids = team
    monday, tuesday = date(2026, 3, 16), date(2026, 3, 17)
    leave(app, ids["other"], monday, tuesday, working_weekdays="0")
    leave(app, ids["hr"], monday, tuesday, working_weekdays="1")
    leave(app, ids["mate"], monday, tuesday, working_weekdays="1", status=LeaveRequest.PENDING)
    reviewer = login(app)
    assert "Também ausentes nestas datas: Hr." in reviewer.get("/ferias/").text
    assert login(app, "admin").post("/ferias/feriados/limite", data={"limit": "2"}).status_code == 302
    page = reviewer.get("/ferias/").text
    assert "Também ausentes nestas datas: Hr." in page
    assert "ficam mais de" not in page


def test_a_whole_day_warning_counts_each_half_separately(team):  # noqa: F811
    app, ids = team
    day = date(2026, 3, 16)
    leave(app, ids["other"], day, half="manha")
    leave(app, ids["hr"], day, half="tarde")
    leave(app, ids["mate"], day, status=LeaveRequest.PENDING)
    lead = login(app)
    assert login(app, "admin").post("/ferias/feriados/limite", data={"limit": "2"}).status_code == 302
    page = lead.get("/ferias/").text
    assert "Também ausentes nestas datas: Hr, Other" in page
    assert "ficam mais de 2 pessoas fora" not in page
    leave(app, ids["reader"], day, half="tarde")
    assert "ficam mais de 2 pessoas fora em 16/03/2026" in lead.get("/ferias/").text


@pytest.mark.parametrize("role", ["admin", "worker"])
def test_review_queries_do_not_grow_with_pending_requests(team, role):  # noqa: F811
    from sqlalchemy import event

    app, ids = team
    reviewer = login(app, role)
    assert reviewer.get("/").status_code == 200
    with app.app_context():
        engine = db.engine

    def queries():
        seen = []
        def count(*args):
            seen.append(1)
        event.listen(engine, "before_cursor_execute", count)
        try:
            page = reviewer.get("/ferias/")
            assert page.status_code == 200
            assert "Saldo disponível em 2026: 21 dias" in page.text
        finally:
            event.remove(engine, "before_cursor_execute", count)
        return len(seen)

    leave(app, ids["mate"], date(2026, 3, 16), status=LeaveRequest.PENDING)
    before = queries()
    colleagues = ("other", "hr", "reader", "finance")
    with app.app_context():
        db.session.add_all(StaffRecord(user_id=ids[name], manager_id=ids["worker"]) for name in colleagues)
        db.session.commit()
    for person in colleagues:
        leave(app, ids[person], date(2026, 3, 17), status=LeaveRequest.PENDING)
    assert queries() == before
