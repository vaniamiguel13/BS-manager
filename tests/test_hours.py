"""Expected and worked hours, breaks, confirming and closing a month, and the team's hours."""
from datetime import date, datetime, timedelta, timezone

import pytest

from app import db
from app.attendance_time import local_to_utc
from app.models import AttendanceRequest, CompanyHoliday, LeaveRequest, MonthClosure, RecordChange, User, WorkSession
from app.services import hours

from test_people import team  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_todo import together

MARCH, FEBRUARY = date(2026, 3, 1), date(2026, 2, 1)


def work(app, user_id, *days, start=9, length=8, **values):
    """Completed intervals starting at a local hour."""
    with app.app_context():
        for day in days:
            begins = local_to_utc(datetime(day.year, day.month, day.day, start), fold=0)
            db.session.add(WorkSession(user_id=user_id, start=begins, end=begins + timedelta(hours=length), **values))
        db.session.commit()


def leave(app, user_id, first, last=None, **values):
    with app.app_context():
        item = LeaveRequest(user_id=user_id, start_date=first, end_date=last or first, **{"kind": "ferias", "status": LeaveRequest.APPROVED, "working_weekdays": "0,1,2,3,4", **values})
        db.session.add(item)
        db.session.commit()
        return item.id


def weekdays(first, last):
    return [first + timedelta(days=n) for n in range((last - first).days + 1) if (first + timedelta(days=n)).weekday() < 5]


def closing(app, user_id, first=FEBRUARY):
    with app.app_context():
        found = MonthClosure.query.filter_by(user_id=user_id, month=first).first()
        return (found.status, found.version) if found else (None, None)


def month_form(first=FEBRUARY, **values):
    return {"mes": first.strftime("%Y-%m"), **{name: value for name, value in values.items() if value is not None}}


# ── Balance ──

def test_expected_hours_follow_the_schedule_holidays_leave_and_first_day(team):  # noqa: F811
    app, ids = team  # It is Tuesday 10 March 2026.
    work(app, ids["worker"], date(2026, 3, 3), date(2026, 3, 5), date(2026, 3, 7), length=9)
    leave(app, ids["worker"], date(2026, 3, 6))
    leave(app, ids["worker"], date(2026, 3, 5), half="tarde")
    leave(app, ids["worker"], date(2026, 3, 9), kind="teletrabalho")
    with app.app_context():
        db.session.add(CompanyHoliday(name="Feriado municipal", day=date(2026, 3, 4)))
        db.session.commit()
        days = {item.day.day: item for item in hours.between(db.session.get(User, ids["worker"]), MARCH, date(2026, 4, 1))}
    expected = {day: item.expected.total_seconds() / 3600 for day, item in days.items()}
    # Monday the 2nd is before the first record, the 4th is a holiday, half of the 5th and the 6th are leave, and remote work on the 9th is work.
    assert [expected[day] for day in range(1, 11)] == [0, 0, 8, 0, 4, 0, 0, 0, 8, 8]
    totals = hours.total(days.values())
    assert (totals.worked, totals.balance, totals.extra, totals.rest) == (timedelta(hours=27), timedelta(hours=27 - 20), timedelta(hours=1 + 5), timedelta(hours=9))


def test_hours_before_joining_and_today_do_not_count(team):  # noqa: F811
    app, ids = team
    work(app, ids["mate"], date(2026, 3, 9), date(2026, 3, 10), length=2)
    with app.app_context():
        mate = db.session.get(User, ids["mate"])
        mate.daily_minutes = 450
        mate.record.starts_on = date(2026, 3, 9)
        db.session.commit()
        totals = hours.total(hours.between(mate, MARCH, date(2026, 4, 1)))
        assert totals.balance == timedelta(hours=2 - 7.5) and totals.worked == timedelta(hours=4)
        assert hours.year(mate, 2025) == [] and hours.year(mate, 2027) == []
        assert [row.accumulated for row in hours.year(mate, 2026)] == [timedelta(hours=-5.5)]


def test_a_night_over_the_clock_change_counts_its_real_hours(team, monkeypatch):  # noqa: F811
    app, ids = team
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 4, 1, 12))
    with app.app_context():
        # From 22:00 to 07:00 on the night the clocks go forward is eight hours, two of them on the first day.
        db.session.add(WorkSession(user_id=ids["worker"], start=datetime(2026, 3, 28, 22, tzinfo=timezone.utc), end=datetime(2026, 3, 29, 6, tzinfo=timezone.utc)))
        db.session.commit()
        days = {item.day.day: item.worked for item in hours.between(db.session.get(User, ids["worker"]), MARCH, date(2026, 4, 1))}
    assert (days[28], days[29]) == (timedelta(hours=2), timedelta(hours=6))


def test_pages_show_only_whom_the_reader_may_see(team):  # noqa: F811
    app, ids = team
    work(app, ids["mate"], *weekdays(date(2026, 2, 2), date(2026, 2, 6)), length=9)
    work(app, ids["other"], date(2026, 2, 2), length=3)
    lead, admin, other = login(app, "worker"), login(app, "admin"), login(app, "other")
    for path in ("/picagens/folha", "/picagens/saldo"):
        assert "Mate" in lead.get(f"{path}?user={ids['mate']}&mes=2026-02").text.split("page-header")[1][:200]
        # Someone else's page answers with the reader's own.
        assert "Mate" not in other.get(f"{path}?user={ids['mate']}&mes=2026-02").text
    page = lead.get("/picagens/equipa?mes=2026-02").text
    assert ">Mate<" in page and ">other<" not in page.lower() and "Fechar confirmados" not in page
    assert "5h00" in page and "-115h00" in page  # Five days of nine hours, out of twenty of eight.
    assert other.get("/picagens/equipa").status_code == 403 and other.get("/picagens/equipa/exportar").status_code == 403
    rows = admin.get("/picagens/equipa/exportar?mes=2026-02").text
    assert "Mate;45,00;160,00;-115,00;5,00;0,00;Por confirmar" in rows
    assert "Horas da equipa" not in other.get("/picagens/").text


# ── Breaks ──

def test_a_break_ends_the_interval_and_not_the_day(team, monkeypatch):  # noqa: F811
    app, ids = team
    clock = [datetime(2026, 3, 10, 9, tzinfo=timezone.utc)]
    monkeypatch.setattr("app.services.attendance.utc_now", lambda: clock[0])
    monkeypatch.setattr("app.attendance_time.utc_now", lambda: clock[0])
    client = login(app)
    assert client.post("/picagens/saida", data={"break": "1"}).status_code == 302  # Nothing is open yet.
    client.post("/picagens/entrada")
    clock[0] += timedelta(hours=3)
    client.post("/picagens/saida", data={"break": "1"})
    page = client.get("/").text
    assert "Em pausa desde as 12:00" in page and "Voltar ao trabalho" in page and "Terminar o dia" in page
    clock[0] += timedelta(hours=1)
    client.post("/picagens/entrada")
    clock[0] += timedelta(hours=4)
    client.post("/picagens/saida")
    assert "Em pausa" not in client.get("/").text
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 11, 12))
    assert "pausa de 1h00" in client.get("/picagens/?mes=2026-03").text
    sheet = client.get("/picagens/folha?mes=2026-03").text
    assert "09:00 – 12:00" in sheet and "13:00 – 17:00" in sheet and "1h00" in sheet and "7h00" in sheet
    with app.app_context():
        assert [(item.break_after, item.version) for item in WorkSession.query.order_by(WorkSession.id)] == [(True, 2), (False, 2)]


def test_leaving_during_a_break_ends_the_day_and_yesterday_is_no_break(team, monkeypatch):  # noqa: F811
    app, ids = team
    clock = [datetime(2026, 3, 10, 9, tzinfo=timezone.utc)]
    monkeypatch.setattr("app.services.attendance.utc_now", lambda: clock[0])
    client = login(app)
    client.post("/picagens/entrada")
    clock[0] += timedelta(hours=3)
    client.post("/picagens/saida", data={"break": "1"})
    clock[0] += timedelta(hours=1)
    assert client.post("/picagens/saida").status_code == 302
    page = client.get("/").text
    assert "Fora de serviço" in page
    with app.app_context():
        record = WorkSession.query.one()
        assert not record.break_after and record.end == datetime(2026, 3, 10, 12, tzinfo=timezone.utc)
        record.break_after = True
        db.session.commit()
    clock[0] += timedelta(days=1)
    assert "Em pausa" not in client.get("/").text


# ── Closing ──

@pytest.fixture
def february(team):  # noqa: F811
    """Everyone worked the whole of February; it is 10 March."""
    app, ids = team
    for name in ("worker", "mate", "other"):
        work(app, ids[name], *weekdays(date(2026, 2, 2), date(2026, 2, 27)))
    return app, ids


def test_the_person_confirms_the_administrator_closes_and_reopens(february):
    app, ids = february
    client, admin = login(app), login(app, "admin")
    assert "Horas de Fevereiro 2026" in client.get("/").text
    assert client.post("/picagens/folha/fechar", data=month_form(user=ids["worker"])).status_code == 403
    assert client.post("/picagens/folha/confirmar", data=month_form()).status_code == 302
    assert closing(app, ids["worker"])[0] == "confirmado" and "Horas de Fevereiro 2026" not in client.get("/").text
    assert admin.post("/picagens/folha/fechar", data=month_form(user=ids["worker"], version=closing(app, ids["worker"])[1])).status_code == 302
    page = client.get("/picagens/folha?mes=2026-02").text
    assert "Admin fechou em" in page.replace("admin", "Admin") and "Reabrir" not in page and "Confirmar o mês" not in page
    status, current = closing(app, ids["worker"])
    assert status == "fechado"
    assert client.post("/picagens/folha/reabrir", data=month_form(user=ids["worker"], version=current)).status_code == 403
    assert admin.post("/picagens/folha/reabrir", data=month_form(user=ids["worker"], version=current)).status_code == 302
    assert closing(app, ids["worker"])[0] == "aberto" and "Horas de Fevereiro 2026" in client.get("/").text
    with app.app_context():
        assert [item.action for item in RecordChange.query.filter_by(kind="month_closure").order_by(RecordChange.id)] == ["confirmou", "fechou", "reabriu"]


def test_a_month_with_something_open_cannot_be_confirmed(february):
    app, ids = february
    client = login(app)
    assert client.post("/picagens/folha/confirmar", data=month_form(MARCH)).status_code == 409  # Still going on.
    assert client.post("/picagens/folha/confirmar", data={"mes": "x"}).status_code == 400
    with app.app_context():
        start = datetime(2026, 2, 28, 9, tzinfo=timezone.utc)
        db.session.add(AttendanceRequest(user_id=ids["worker"], start=start, end=start + timedelta(hours=1), reason="Falta"))
        db.session.commit()
    refused = client.post("/picagens/folha/confirmar", data=month_form())
    assert refused.status_code == 409 and "Há uma correção de picagem por aprovar." in refused.text
    with app.app_context():
        AttendanceRequest.query.delete()
        db.session.commit()
    pending = leave(app, ids["worker"], date(2026, 2, 28), status=LeaveRequest.PENDING, working_weekdays="5")
    assert "Há uma ausência por aprovar." in client.post("/picagens/folha/confirmar", data=month_form()).text
    with app.app_context():
        db.session.delete(db.session.get(LeaveRequest, pending))
        db.session.add(WorkSession(user_id=ids["worker"], start=datetime(2026, 2, 28, 9, tzinfo=timezone.utc)))
        db.session.commit()
    assert "Há uma picagem sem saída." in client.post("/picagens/folha/confirmar", data=month_form()).text
    assert closing(app, ids["worker"]) == (None, None)


def test_a_closed_month_does_not_change(february):
    app, ids = february
    admin, client = login(app, "admin"), login(app)
    assert admin.post("/picagens/folha/fechar", data=month_form(user=ids["worker"])).status_code == 302
    before = client.get("/picagens/folha?mes=2026-02").text
    assert "A pessoa não confirmou este mês." in before and "160h00" in before
    with app.app_context():
        record = WorkSession.query.filter_by(user_id=ids["worker"]).order_by(WorkSession.start).first()
        session_id, current = record.id, record.version
    change = {"user_id": ids["worker"], "start": "2026-02-02T09:00", "end": "2026-02-02T10:00", "reason": "Teste", "version": current}
    assert admin.post(f"/picagens/{session_id}/editar", data=change).status_code == 409
    assert admin.post("/picagens/nova", data={**change, "start": "2026-02-28T09:00", "end": "2026-02-28T10:00"}).status_code == 409
    assert admin.post(f"/picagens/{session_id}/apagar", data={"version": current, "reason": "Teste"}).status_code == 409
    late = admin.post("/ferias/pedir", data={"user_id": ids["worker"], "kind": "falta", "start_date": "2026-02-10"})
    assert late.status_code == 409 and "Fevereiro de 2026 está fechado" in late.text
    # Another person's month, and another month of the same person, still change.
    assert admin.post("/ferias/pedir", data={"user_id": ids["other"], "kind": "falta", "start_date": "2026-02-10"}).status_code == 302
    assert admin.post("/ferias/pedir", data={"user_id": ids["worker"], "kind": "falta", "start_date": "2026-03-04"}).status_code == 302
    # Neither a new schedule nor a new holiday rewrites the closed hours.
    with app.app_context():
        db.session.get(User, ids["worker"]).daily_minutes = 240
        db.session.add(CompanyHoliday(name="Ponte", day=date(2026, 2, 3)))
        db.session.commit()
        totals = hours.total(hours.between(db.session.get(User, ids["worker"]), FEBRUARY, MARCH))
        assert (totals.worked, totals.expected, totals.balance) == (timedelta(hours=160), timedelta(hours=160), timedelta())


def test_a_change_undoes_the_confirmation(february):
    app, ids = february
    admin, client = login(app, "admin"), login(app)
    client.post("/picagens/folha/confirmar", data=month_form())
    seen = closing(app, ids["worker"])[1]
    assert admin.post("/ferias/pedir", data={"user_id": ids["worker"], "kind": "falta", "start_date": "2026-02-10"}).status_code == 302
    assert closing(app, ids["worker"])[0] == "aberto"
    # The administrator who still sees it confirmed has to look again before closing.
    assert admin.post("/picagens/folha/fechar", data=month_form(user=ids["worker"], version=seen)).status_code == 409
    assert closing(app, ids["worker"])[0] == "aberto"
    # Remote work does not change any hours, so it keeps the confirmation.
    client.post("/picagens/folha/confirmar", data=month_form(version=closing(app, ids["worker"])[1]))
    assert admin.post("/ferias/pedir", data={"user_id": ids["worker"], "kind": "teletrabalho", "start_date": "2026-02-11"}).status_code == 302
    assert closing(app, ids["worker"])[0] == "confirmado"


def test_closing_all_confirmed_months_skips_what_is_still_open(february):
    app, ids = february
    for name in ("worker", "mate"):
        login(app, name).post("/picagens/folha/confirmar", data=month_form())
    leave(app, ids["mate"], date(2026, 2, 28), status=LeaveRequest.PENDING, working_weekdays="5")
    admin = login(app, "admin")
    assert login(app).post("/picagens/equipa/fechar", data=month_form()).status_code == 403
    page = admin.post("/picagens/equipa/fechar", data=month_form(), follow_redirects=True).text
    assert "1 mês fechado." in page and "Mate: Há uma ausência por aprovar." in page
    assert [closing(app, ids[name])[0] for name in ("worker", "mate", "other")] == ["fechado", "confirmado", None]


def test_the_sheet_hides_from_a_lead_why_someone_is_away(team):  # noqa: F811
    app, ids = team
    work(app, ids["mate"], date(2026, 2, 2))
    leave(app, ids["mate"], date(2026, 2, 3), kind="baixa")
    path = f"/picagens/folha?mes=2026-02&user={ids['mate']}"
    assert "Baixa" not in login(app).get(path).text and "Indisponível" in login(app).get(path).text
    assert "Baixa" in login(app, "admin").get(path).text and "Baixa" in login(app, "mate").get("/picagens/folha?mes=2026-02").text


def test_closing_and_changing_at_the_same_moment(february):
    app, ids = february
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    first, second = login(app, "admin"), login(app, "admin")
    close = month_form(user=ids["worker"])
    assert together([lambda: first.post("/picagens/folha/fechar", data=close), lambda: second.post("/picagens/folha/fechar", data=close)]) == [302, 409]
    for name, start in (("mate", "2026-02-10"), ("other", "2026-02-10")):
        answers = together([lambda: first.post("/picagens/folha/fechar", data=month_form(user=ids[name])),
                            lambda: second.post("/ferias/pedir", data={"user_id": ids[name], "kind": "falta", "start_date": start})])
        with app.app_context():
            totals = hours.total(hours.between(db.session.get(User, ids[name]), FEBRUARY, MARCH))
            away = LeaveRequest.query.filter_by(user_id=ids[name]).count()
        # Either the absence came first and counts, or the month was closed first and the absence was refused.
        assert (answers, totals.expected, away) in (([302, 302], timedelta(hours=152), 1), ([302, 409], timedelta(hours=160), 0), ([302, 409], timedelta(hours=152), 1))


def test_daily_hours_are_checked_and_kept(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    path, data = f"/admin/utilizadores/{ids['other']}", {"name": "Other", "email": "other@example.invalid", "vacation_days": "22", "color": "#3b82f6", "active": "1"}
    assert admin.post(path, data={**data, "daily_hours": "7:30"}).status_code == 302
    assert 'name="daily_hours" required maxlength="6" autocomplete="off" value="7:30"' in admin.get(path).text
    assert admin.post(path, data=data).status_code == 302
    for wrong in ("", "0", "25", "oito"):
        assert admin.post(path, data={**data, "daily_hours": wrong}).status_code == 400
    with app.app_context():
        assert db.session.get(User, ids["other"]).daily_minutes == 450


def test_team_hours_and_balances_match_single_person_calculations_in_constant_queries(february):
    from sqlalchemy import event
    from app.services import leave as leave_service

    app, ids = february
    admin = login(app, "admin")
    assert admin.get("/").status_code == 200  # Warm daily notification check.

    def measure(path):
        seen = []
        def listener(*_args):
            seen.append(1)
        with app.app_context():
            engine = db.engine
        event.listen(engine, "before_cursor_execute", listener)
        try:
            assert admin.get(path).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return len(seen)

    before = {path: measure(path) for path in ("/picagens/equipa?mes=2026-02", "/gestao/semana?semana=2026-02-16", "/admin/utilizadores", "/ferias/transitar?ano=2026")}
    with app.app_context():
        for i in range(8):
            extra = User(name=f"Pessoa {i}", email=f"extra{i}@example.invalid", password_hash="x")
            db.session.add(extra)
        db.session.commit()
        all_users = User.query.order_by(User.id).all()
        batched_hours = hours.between_many(all_users, FEBRUARY, MARCH)
        for person in all_users:
            assert [(d.day, d.expected, d.worked, d.counts) for d in batched_hours[person.id]] == [(d.day, d.expected, d.worked, d.counts) for d in hours.between(person, FEBRUARY, MARCH)]
        batched_leave = leave_service.balances(all_users, 2026)
        for person in all_users:
            assert (batched_leave[person.id].entitlement, batched_leave[person.id].used, batched_leave[person.id].balance) == (person.entitlement(2026), person.vacation_used(2026), person.vacation_balance(2026))
    after = {path: measure(path) for path in before}
    assert after == before


def test_out_of_range_months_overnight_to_confirm_and_nonnegative_breaks(team):  # noqa: F811
    from types import SimpleNamespace

    app, ids = team
    client, admin = login(app), login(app, "admin")
    assert client.post("/picagens/folha/confirmar", data={"mes": "9999-12"}).status_code == 400
    assert client.post("/picagens/folha/confirmar", data={"mes": "0001-01"}).status_code == 400
    assert admin.post("/picagens/folha/fechar", data={"mes": "9999-12", "user": str(ids["worker"])}).status_code == 400
    assert admin.post("/picagens/equipa/fechar", data={"mes": "9999-12"}).status_code == 400
    with app.app_context():
        # Overnight shift starting Jan 31 23:00 UTC and ending Feb 1 06:00 UTC counts in February.
        db.session.add(WorkSession(user_id=ids["worker"], start=datetime(2026, 1, 31, 23, tzinfo=timezone.utc), end=datetime(2026, 2, 1, 6, tzinfo=timezone.utc)))
        db.session.commit()
        assert hours.to_confirm(db.session.get(User, ids["worker"])) == FEBRUARY
        # Overlapping intervals with break_after never produce negative break time.
        t0 = datetime(2026, 2, 2, 9, tzinfo=timezone.utc)
        overlapping = [
            SimpleNamespace(start=t0, end=t0 + timedelta(hours=3), session=SimpleNamespace(break_after=True)),
            SimpleNamespace(start=t0 + timedelta(hours=2), end=t0 + timedelta(hours=4), session=SimpleNamespace(break_after=False)),
        ]
        assert hours.break_time(overlapping) == timedelta()


def test_a_closed_month_keeps_its_counted_days_when_the_hire_date_changes(february):
    app, ids = february
    with app.app_context():
        person = db.session.get(User, ids["mate"])
        person.record.starts_on = date(2026, 2, 10)
        db.session.commit()
        before = hours.total(hours.between(person, FEBRUARY, MARCH))
    assert login(app, "admin").post("/picagens/folha/fechar", data=month_form(user=ids["mate"])).status_code == 302
    with app.app_context():
        person = db.session.get(User, ids["mate"])
        person.record.starts_on = FEBRUARY
        db.session.commit()
        assert hours.total(hours.between(person, FEBRUARY, MARCH)) == before


def test_a_hire_date_change_only_resets_a_confirmation_if_hours_change(february):
    from test_people import record_form

    app, ids = february
    admin, mate = login(app, "admin"), login(app, "mate")
    assert mate.post("/picagens/folha/confirmar", data=month_form()).status_code == 302
    for version, starts_on, expected in [(1, "2026-01-01", MonthClosure.CONFIRMED), (2, "2026-02-05", MonthClosure.OPEN)]:
        form = record_form(version=version, starts_on=starts_on, manager_id=ids["worker"])
        assert admin.post(f"/equipa/{ids['mate']}/ficha", data=form).status_code == 302
        assert closing(app, ids["mate"])[0] == expected


@pytest.mark.parametrize("bulk", [False, True])
def test_closing_does_not_replace_previously_confirmed_hours(february, bulk):
    app, ids = february
    assert login(app).post("/picagens/folha/confirmar", data=month_form()).status_code == 302
    with app.app_context():
        person = db.session.get(User, ids["worker"])
        person.daily_minutes = 360
        db.session.commit()
    admin = login(app, "admin")
    if bulk:
        assert admin.post("/picagens/equipa/fechar", data=month_form()).status_code == 302
    else:
        form = month_form(user=ids["worker"], version=closing(app, ids["worker"])[1])
        assert admin.post("/picagens/folha/fechar", data=form).status_code == 409
    assert closing(app, ids["worker"])[0] == MonthClosure.OPEN


def test_old_confirmations_can_be_closed_when_unchanged(february):
    app, ids = february
    assert login(app).post("/picagens/folha/confirmar", data=month_form()).status_code == 302
    with app.app_context():
        item = hours.closure(db.session.get(User, ids["worker"]), FEBRUARY)
        item.days = {day: values for day, values in item.days.items() if day != "_since"}
        db.session.commit()
    assert login(app, "admin").post("/picagens/equipa/fechar", data=month_form()).status_code == 302
    assert closing(app, ids["worker"])[0] == MonthClosure.CLOSED


def test_a_pending_move_prevents_closing_either_month(february):
    app, ids = february
    worker, admin = login(app), login(app, "admin")
    with app.app_context():
        session = WorkSession.query.filter_by(user_id=ids["worker"]).order_by(WorkSession.start).first()
        key, version = session.id, session.version
    form = {"start": "2026-01-30T09:00", "end": "2026-01-30T17:00", "reason": "Data errada", "version": version}
    assert worker.post(f"/picagens/{key}/pedir", data=form).status_code == 302
    for first in (date(2026, 1, 1), FEBRUARY):
        with app.app_context():
            person = db.session.get(User, ids["worker"])
            points = hours.open_points(person, first)
            assert points == hours.team([person], first)[0].points == ["Há uma correção de picagem por aprovar."]
        assert worker.post("/picagens/folha/confirmar", data=month_form(first)).status_code == 409
        assert admin.post("/picagens/folha/fechar", data=month_form(first, user=ids["worker"])).status_code == 409


def test_a_company_holiday_reopens_only_confirmations_whose_hours_changed(february):
    app, ids = february
    admin = login(app, "admin")
    leave(app, ids["mate"], date(2026, 2, 4))
    for role in ("worker", "mate"):
        assert login(app, role).post("/picagens/folha/confirmar", data=month_form()).status_code == 302
    assert admin.post("/picagens/folha/fechar", data=month_form(user=ids["other"])).status_code == 302
    assert admin.post("/ferias/feriados/novo", data={"name": "Dia da empresa", "day": "2025-02-04", "yearly": "1"}).status_code == 302
    assert closing(app, ids["worker"])[0] == MonthClosure.OPEN
    assert closing(app, ids["mate"])[0] == MonthClosure.CONFIRMED
    assert closing(app, ids["other"])[0] == MonthClosure.CLOSED
    with app.app_context():
        item = CompanyHoliday.query.one()
        key, version = item.id, item.version
    assert admin.post(f"/ferias/feriados/{key}", data={"name": "Dia da empresa", "day": "2026-02-05", "version": version}).status_code == 302
    assert closing(app, ids["mate"])[0] == MonthClosure.OPEN
    assert login(app).post("/picagens/folha/confirmar", data=month_form(version=closing(app, ids["worker"])[1])).status_code == 302
    assert admin.post(f"/ferias/feriados/{key}/apagar", data={"version": version + 1}).status_code == 302
    assert closing(app, ids["worker"])[0] == MonthClosure.OPEN


def test_mutual_admin_actions_do_not_deadlock_on_postgresql(february):
    app, ids = february
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
        second_admin = db.session.get(User, ids["other"])
        second_admin.is_admin = True
        db.session.commit()
    first, second = login(app, "admin"), login(app, "other")
    # Mutual month closures, attendance edits and invite links lock the target user while inserting
    # foreign-key references to the acting admin; FOR NO KEY UPDATE prevents cross-admin deadlocks.
    assert together([
        lambda: first.post("/picagens/folha/fechar", data=month_form(user=ids["other"])),
        lambda: second.post("/picagens/folha/fechar", data=month_form(user=ids["admin"])),
    ]) == [302, 302]
    assert together([
        lambda: first.post("/picagens/nova", data={"user_id": ids["other"], "start": "2026-03-02T09:00", "end": "2026-03-02T17:00", "note": "a", "reason": "sync"}),
        lambda: second.post("/picagens/nova", data={"user_id": ids["admin"], "start": "2026-03-02T09:00", "end": "2026-03-02T17:00", "note": "b", "reason": "sync"}),
    ]) == [302, 302]
    assert together([
        lambda: first.post(f"/admin/utilizadores/{ids['other']}/ligacao"),
        lambda: second.post(f"/admin/utilizadores/{ids['admin']}/ligacao"),
    ]) == [200, 200]


def test_admin_review_lists_stay_constant_queries(february):
    from sqlalchemy import event
    from app.models import AttendanceRequest

    app, ids = february
    admin = login(app, "admin")
    assert admin.get("/").status_code == 200  # Warm daily notification check.

    def add_pending(person_ids, day_offset):
        with app.app_context():
            for idx, uid in enumerate(person_ids):
                start_day = date(2026, 3, 2 + day_offset + idx)
                db.session.add(LeaveRequest(user_id=uid, kind="ferias", start_date=start_day, end_date=start_day, status=LeaveRequest.PENDING, working_weekdays="0,1,2,3,4"))
                t0 = datetime(2026, 3, 2 + idx, 9, tzinfo=timezone.utc)
                ws = WorkSession(user_id=uid, start=t0, end=t0 + timedelta(hours=8), edited_by_id=ids["admin"])
                db.session.add(ws)
                db.session.flush()
                db.session.add(AttendanceRequest(user_id=uid, session_id=ws.id, session_version=ws.version, start=t0, end=t0 + timedelta(hours=7), reason="fix"))
            db.session.commit()

    def count(path):
        seen = []
        def listener(*_args):
            seen.append(1)
        with app.app_context():
            engine = db.engine
        event.listen(engine, "before_cursor_execute", listener)
        try:
            assert admin.get(path).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return len(seen)

    add_pending([ids["worker"], ids["mate"]], 0)

    before = {path: count(path) for path in ("/ferias/?ano=2026", "/picagens/?mes=2026-03")}
    with app.app_context():
        extras = [User(name=f"Extra {i}", email=f"rev{i}@example.invalid", password_hash="x") for i in range(6)]
        db.session.add_all(extras)
        db.session.commit()
        extra_ids = [u.id for u in extras]
    add_pending(extra_ids, 2)
    after = {path: count(path) for path in before}
    assert after == before


@pytest.mark.parametrize("state", ["open", "confirmed", "closed"])
def test_anonymised_months_remain_read_only_including_bulk_closure(february, state):
    from test_personal_data import leave_company

    app, ids = february
    admin = login(app, "admin")
    person = ids["mate"]
    if state == "confirmed":
        for name in ("mate", "worker"):
            assert login(app, name).post("/picagens/folha/confirmar", data=month_form()).status_code == 302
    if state == "closed":
        assert admin.post("/picagens/folha/fechar", data=month_form(user=person)).status_code == 302
    leave_company(app, person)
    assert admin.post(f"/gestao/dados-pessoais/{person}/anonimizar", data={"email": "mate@example.invalid"}).status_code == 302
    before = closing(app, person)
    if state == "confirmed":
        team_page = admin.get("/picagens/equipa?mes=2026-02")
        assert "Fechar confirmados (1)" in team_page.text
        assert admin.post("/picagens/equipa/fechar", data=month_form()).status_code == 302
        assert closing(app, ids["worker"])[0] == MonthClosure.CLOSED
        assert closing(app, person) == before
        assert admin.post("/ferias/feriados/novo", data={"name": "Feriado", "day": "2026-02-04"}).status_code == 302
        assert closing(app, person) == before
        with app.app_context():
            user = db.session.get(User, person)
            assert hours.total(hours.between(user, FEBRUARY, MARCH)).expected == timedelta(hours=160)
    action = "/picagens/folha/reabrir" if state == "closed" else "/picagens/folha/fechar"
    assert admin.post(action, data=month_form(user=person, version=before[1])).status_code == 404
    assert closing(app, person) == before
    sheet = admin.get(f"/picagens/folha?mes=2026-02&user={person}")
    assert sheet.status_code == 200 and f"Pessoa {person}" in sheet.text
    assert action not in sheet.text


def test_expected_hours_end_on_the_last_day_but_worked_and_closed_hours_stay(team):  # noqa: F811
    from test_reports import account

    app, ids = team
    person = ids["mate"]
    admin, mate = login(app, "admin"), login(app, "mate")
    january = date(2026, 1, 1)
    work(app, person, date(2026, 1, 30), date(2026, 2, 2), date(2026, 2, 3))
    work(app, person, date(2026, 2, 4), length=1)
    assert admin.post("/picagens/folha/fechar", data=month_form(january, user=person)).status_code == 302
    assert mate.post("/picagens/folha/confirmar", data=month_form()).status_code == 302
    address = f"/admin/utilizadores/{person}"
    assert admin.post(address, data=account(active="", left_on="2026-02-28")).status_code == 302
    assert closing(app, person)[0] == MonthClosure.CONFIRMED
    assert admin.post(address, data=account(active="", left_on="2026-02-03")).status_code == 302
    rows = admin.get("/picagens/equipa/exportar?mes=2026-02").text
    row = next(row for row in rows.splitlines() if row.startswith("Mate;"))
    assert row.startswith("Mate;17,00;16,00;1,00;")
    assert closing(app, person)[0] == MonthClosure.OPEN
    with app.app_context():
        user = db.session.get(User, person)
        assert hours.total(hours.between(user, MARCH, date(2026, 3, 10))).expected == timedelta()
        assert hours.year(user, 2026)[-1].accumulated == timedelta(hours=1)
    assert admin.post(address, data=account(active="", left_on="2026-01-15")).status_code == 302
    with app.app_context():
        user = db.session.get(User, person)
        assert hours.total(hours.between(user, january, FEBRUARY)).expected == timedelta(hours=8)
        assert hours.total(hours.between(user, FEBRUARY, MARCH)).expected == timedelta()
