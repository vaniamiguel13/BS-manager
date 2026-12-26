"""Repeating events, guests and their replies, and the private link for other calendars."""
from datetime import date, datetime

import pytest
from werkzeug.test import EnvironBuilder

from app import db
from app.models import CalendarFeed, Event, EventGuest, User
from app.services import events

from test_customers import create as create_organisation
from test_hours import leave
from test_people import team  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_todo import together

FEED = "/calendario/eventos?start={}&end={}"


def event_form(**values):
    return {"title": "Reunião", "start": "2026-03-11T10:00", "end": "2026-03-11T11:00", "description": "", "repeats": "", "repeats_until": "", **values}


def create(app, client, **values):
    response = client.post("/calendario/evento/novo", data=event_form(**values))
    assert response.status_code == 302, response.text
    with app.app_context():
        return Event.query.order_by(Event.id.desc()).first().id


def turns(first, following, **values):
    """The days on which an event that was never saved takes place."""
    event = Event(**{"repeats": "", "all_day": False, "end": None, "skips": [], **values})
    return [item.start.strftime("%d/%m") for item in events.occurrences(event, first, following)]


# ── When they take place ──

@pytest.mark.parametrize("repeats, until, expected", [
    ("", None, ["30/01"]),
    ("diaria", date(2026, 2, 4), ["30/01", "02/02", "03/02", "04/02"]),  # Weekends are skipped.
    ("semanal", date(2026, 2, 20), ["30/01", "06/02", "13/02", "20/02"]),
    ("quinzenal", None, ["30/01", "13/02", "27/02", "13/03", "27/03", "10/04", "24/04"]),
    ("mensal", None, ["30/01", "28/02", "30/03", "30/04"]),  # The last day of a shorter month, and then the 30th again.
])
def test_each_repetition(team, repeats, until, expected):  # noqa: F811
    app, _ids = team
    with app.app_context():
        values = {"start": datetime(2026, 1, 30, 10), "repeats": repeats, "repeats_until": until}
        assert turns(date(2026, 1, 1), date(2026, 5, 1), **values) == expected
        # Any window gives the same days, however far it is from the start.
        assert turns(date(2026, 2, 13), date(2026, 5, 1), **values) == [day for day in expected if (int(day[3:]), int(day[:2])) >= (2, 13)]


def test_the_edges_of_a_period(team):  # noqa: F811
    app, _ids = team
    with app.app_context():
        night = {"start": datetime(2026, 3, 9, 22), "end": datetime(2026, 3, 10)}
        assert turns(date(2026, 3, 10), date(2026, 3, 11), **night) == []  # It ended at midnight.
        assert turns(date(2026, 3, 10), date(2026, 3, 11), start=datetime(2026, 3, 9), end=datetime(2026, 3, 10), all_day=True) == ["09/03"]
        assert turns(date(2026, 3, 10), date(2026, 3, 11), start=datetime(2026, 3, 1, 22), end=datetime(2026, 3, 2, 2), repeats="semanal") == []
        assert turns(date(2026, 3, 9), date(2026, 3, 10), start=datetime(2026, 3, 1, 22), end=datetime(2026, 3, 2, 2), repeats="semanal") == ["08/03"]


def test_overnight_meetings_open_on_the_selected_start_date(team):  # noqa: F811
    app, _ids = team
    author = login(app)
    create(app, author, start="2026-03-11T22:00", end="2026-03-12T02:00", repeats="diaria", repeats_until="2026-03-12")
    feed = author.get(FEED.format("2026-03-12", "2026-03-13")).json
    urls = [item["pageUrl"] for item in feed if item["kind"] == "evento"]
    assert len(urls) == 2
    home = author.get("/").text
    for day, url in zip(("11", "12"), urls):
        assert f'href="{url}"' in home
        page = author.get(url).text
        assert f'href="/calendario/?data=2026-03-{day}"' in page
        assert f"{day}/03/2026 22:00" in page.split('class="record-facts">')[1].split("</p>")[0]


def test_an_overnight_meeting_cannot_be_cancelled_by_its_end_date(team):  # noqa: F811
    app, _ids = team
    author = login(app)
    event_id = create(app, author, start="2026-03-11T22:00", end="2026-03-12T02:00", repeats="semanal")
    path = f"/calendario/evento/{event_id}/dia"
    assert author.post(path, data={"day": "2026-03-12", "version": 1}).status_code == 400
    assert author.post(path, data={"day": "2026-03-11", "version": 1}).status_code == 302
    with app.app_context():
        assert [skip.day for skip in db.session.get(Event, event_id).skips] == [date(2026, 3, 11)]


def test_replaying_a_day_form_cannot_reverse_a_calendar_change(team):  # noqa: F811
    app, ids = team
    author, admin = login(app), login(app, "admin")
    event_id = create(app, author, repeats="semanal", guests=[ids["mate"]])
    path = f"/calendario/evento/{event_id}/dia"
    day = "2026-03-18"
    for version, expected in ((1, [date.fromisoformat(day)]), (2, [])):
        data = {"day": day, "version": version}
        assert author.post(path, data=data).status_code == 302
        replay = admin.post(path, data=data)
        with app.app_context():
            event = db.session.get(Event, event_id)
            assert [skip.day for skip in event.skips] == expected
            assert event.version == version + 1
        assert replay.status_code == 409
        assert f'href="/calendario/evento/{event_id}"' in replay.text
    assert author.post(path, data={"day": day}).status_code == 409
    assert reply(login(app, "mate"), event_id, "sim", seen=1).status_code == 302
    assert answers(app, event_id)["mate"] is None


@pytest.mark.parametrize("change", [
    {"start": "2026-03-12T10:00", "end": "2026-03-12T11:00"},
    {"repeats_until": "2026-03-17"},
])
def test_restoring_a_day_requires_a_meeting_on_the_current_schedule(team, change):  # noqa: F811
    app, _ids = team
    author = login(app)
    event_id = create(app, author, repeats="semanal")
    page = f"/calendario/evento/{event_id}"
    day = "2026-03-18"
    assert author.post(page + "/dia", data={"day": day, "version": 1}).status_code == 302
    assert author.post(page + "/editar", data=event_form(version=2, repeats="semanal", **change)).status_code == 302
    assert "Dias cancelados" not in author.get(page).text
    assert author.post(page + "/dia", data={"day": day, "version": 3}).status_code == 400
    assert author.post(page + "/editar", data=event_form(version=3, repeats="semanal")).status_code == 302
    assert "Dias cancelados" in author.get(page).text
    assert author.post(page + "/dia", data={"day": day, "version": 4}).status_code == 302
    assert "Dias cancelados" not in author.get(page).text


def test_simultaneous_cancellations_keep_the_day_cancelled(team):  # noqa: F811
    app, _ids = team
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    author, admin = login(app), login(app, "admin")
    event_id = create(app, author, repeats="semanal")
    path = f"/calendario/evento/{event_id}/dia"
    data = {"day": "2026-03-18", "version": 1}
    assert together([lambda: author.post(path, data=data), lambda: admin.post(path, data=data)]) == [302, 409]
    with app.app_context():
        assert [skip.day for skip in db.session.get(Event, event_id).skips] == [date(2026, 3, 18)]


def test_one_day_of_a_series_is_cancelled_and_put_back(team):  # noqa: F811
    app, _ids = team
    client = login(app)
    event_id = create(app, client, repeats="semanal")
    feed = FEED.format("2026-03-01", "2026-04-01")

    def days():
        return [item["start"][:10] for item in client.get(feed).json if item["kind"] == "evento"]

    assert days() == ["2026-03-11", "2026-03-18", "2026-03-25"]
    path = f"/calendario/evento/{event_id}/dia"
    assert client.post(path, data={"day": "2026-03-19", "version": 1}).status_code == 400
    assert login(app, "other").post(path, data={"day": "2026-03-18", "version": 1}).status_code == 403
    assert client.post(path, data={"day": "2026-03-18", "version": 1}).status_code == 302
    assert days() == ["2026-03-11", "2026-03-25"] and "Dias cancelados" in client.get(f"/calendario/evento/{event_id}").text
    assert client.post(path, data={"day": "2026-03-18", "version": 2}).status_code == 302 and len(days()) == 3
    # The home page of any day shows its turn, long after the series began.
    assert "Reunião" in client.get("/").text
    # Once the event no longer repeats, nothing is left of the days cancelled.
    assert client.post(path, data={"day": "2026-03-18", "version": 3}).status_code == 302
    assert client.post(f"/calendario/evento/{event_id}/editar", data=event_form(version=4)).status_code == 302
    assert days() == ["2026-03-11"]
    assert client.post(f"/calendario/evento/{event_id}/apagar", data={"version": 5}).status_code == 302 and days() == []


@pytest.mark.parametrize("values", [
    {"repeats": "anual"}, {"repeats": "semanal", "repeats_until": "x"}, {"repeats": "semanal", "repeats_until": "2026-03-01"},
    {"repeats": "diaria", "end": "2026-03-12T11:00"}, {"guests": "999"}, {"guests": "x"},
])
def test_impossible_series_and_guests_are_refused(team, values):  # noqa: F811
    app, _ids = team
    refused = login(app).post("/calendario/evento/novo", data=event_form(title="Guardado", **values))
    assert refused.status_code == 400 and 'value="Guardado"' in refused.text
    with app.app_context():
        assert Event.query.count() == 0


def test_a_meeting_that_repeats_counts_as_contact(team, monkeypatch):  # noqa: F811
    app, _ids = team
    for module in ("app.routes.customers", "app.services.customers"):
        monkeypatch.setattr(f"{module}.now", lambda: datetime(2026, 3, 10, 12))
    client = login(app, "finance")
    organisation_id = create_organisation(client, name="Hospital Habitual")
    create(app, client, start="2026-02-03T10:00", end="2026-02-03T11:00", repeats="semanal", organisation_id=organisation_id)
    page = client.get(f"/organizacoes/{organisation_id}").text
    assert "10/03/2026 10:00" in page and "17/03/2026 10:00" in page  # The latest one and the next one.
    assert '?dia=2026-03-17"' in page
    with app.app_context():
        from app.services import customers
        assert customers.last_contacts([organisation_id]) == {organisation_id: date(2026, 3, 10)}


# ── Guests ──

def reply(client, event_id, answer, seen=1):
    return client.post(f"/calendario/evento/{event_id}/resposta", data={"reply": answer, "version": seen})


def answers(app, event_id):
    with app.app_context():
        return {guest.user.name.lower(): guest.reply for guest in EventGuest.query.filter_by(event_id=event_id)}


def test_guests_answer_and_are_asked_again_when_the_time_changes(team):  # noqa: F811
    app, ids = team
    author, mate, other = login(app), login(app, "mate"), login(app, "other")
    event_id = create(app, author, guests=[ids["mate"], ids["hr"]])
    assert "À espera da sua resposta" in mate.get("/").text and "À espera da sua resposta" not in other.get("/").text
    assert reply(other, event_id, "sim").status_code == 403 and reply(mate, event_id, "claro").status_code == 400
    assert reply(mate, event_id, "sim").status_code == 302
    assert answers(app, event_id) == {"mate": "sim", "hr": None} and "À espera da sua resposta" not in mate.get("/").text
    path = f"/calendario/evento/{event_id}/editar"
    # A new title keeps the answers; a new time does not.
    author.post(path, data=event_form(title="Outra", version=1, guests=[ids["mate"], ids["hr"]]))
    assert answers(app, event_id)["mate"] == "sim"
    page = author.post(path, data=event_form(title="Outra", version=2, guests=[ids["mate"], ids["other"]], start="2026-03-12T10:00", end="2026-03-12T11:00"), follow_redirects=True).text
    assert "os convidados têm de responder de novo" in page and answers(app, event_id) == {"mate": None, "other": None}
    # Whoever answers without having seen the new time has to look again.
    assert reply(mate, event_id, "sim", seen=2).status_code == 302 and answers(app, event_id)["mate"] is None
    assert reply(mate, event_id, "nao", seen=3).status_code == 302 and answers(app, event_id)["mate"] == "nao"


def test_reply_to_a_series_keeps_the_selected_date(team):  # noqa: F811
    app, ids = team
    guest = login(app, "mate")
    event_id = create(app, login(app), repeats="semanal", guests=[ids["mate"]])
    page = f"/calendario/evento/{event_id}"
    selected = page + "?dia=2026-04-01"
    form = guest.get(selected).text.split('class="reply-form">')[1].split("</form>")[0]
    assert f'name="next" value="{selected}"' in form
    assert "A resposta aplica-se a toda a série." in guest.get("/").text
    guest.set_cookie("bs_language", "en")
    saved = guest.post(page + "/resposta", data={"reply": "sim", "version": 1, "next": selected}, follow_redirects=True)
    assert saved.request.full_path == selected
    assert 'href="/calendario/?data=2026-04-01"' in saved.text
    assert "Your reply applies to the whole series." in saved.text
    assert answers(app, event_id) == {"mate": "sim"}
    single = create(app, login(app), guests=[ids["mate"]])
    assert "Your reply applies to the whole series." not in guest.get(f"/calendario/evento/{single}").text
    assert "Your reply applies to the whole series." not in guest.get("/").text


def test_future_meetings_are_listed_even_before_their_first_year(team):  # noqa: F811
    app, ids = team
    author, guest = login(app), login(app, "mate")
    values = {"start": "2028-03-01T10:00", "end": "2028-03-01T11:00", "guests": [ids["mate"]]}
    series = create(app, author, title="Plano semanal", repeats="semanal", **values)
    create(app, author, title="Balanço anual", **values)
    page = f"/calendario/evento/{series}"
    assert 'value="2028-03-08"' in author.get(page).text
    assert author.post(page + "/dia", data={"day": "2028-03-01", "version": 1}).status_code == 302
    home = guest.get("/").text
    assert home.count('class="reply-form"') == 2
    assert f'href="{page}?dia=2028-03-08"' in home
    assert "Balanço anual" in home


def test_customer_page_lists_a_meeting_on_the_last_supported_day(team):  # noqa: F811
    app, _ids = team
    client = login(app, "finance")
    organisation_id = create_organisation(client, name="Hospital do Sul")
    create(app, client, start="9998-12-31T10:00", end="9998-12-31T11:00", organisation_id=organisation_id)
    page = client.get(f"/organizacoes/{organisation_id}")
    assert page.status_code == 200 and "31/12/9998 10:00" in page.text


def test_past_events_ask_for_no_answer(team, monkeypatch):  # noqa: F811
    app, ids = team
    create(app, login(app), guests=[ids["mate"]])
    create(app, login(app), title="Semanal", guests=[ids["mate"]], repeats="semanal", repeats_until="2026-03-25")
    mate = login(app, "mate")
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 20, 12))
    page = mate.get("/").text
    assert "Qua 25/03/2026 10:00 – 11:00" in " ".join(page.split()) and page.count("reply-form") == 1
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 4, 20, 12))
    assert "À espera da sua resposta" not in mate.get("/").text


def test_an_old_calendar_form_cannot_remove_an_updated_meeting(team):  # noqa: F811
    from app.models import Notification

    app, ids = team
    author, admin = login(app), login(app, "admin")
    event_id = create(app, author, guests=[ids["mate"]])
    page = f"/calendario/evento/{event_id}"
    target = page + "/apagar"
    feed = FEED.format("2026-03-01", "2026-04-01")

    def meeting():
        return next(item for item in author.get(feed).json if item["kind"] == "evento")

    original = meeting()
    changed = event_form(title="Plano revisto", version=1, guests=[ids["mate"]])
    assert admin.post(page + "/editar", data=changed).status_code == 302
    stale = author.post(target, data={"version": 1})
    with app.app_context():
        assert db.session.get(Event, event_id) is not None
        assert Notification.query.filter_by(user_id=ids["mate"], key=f"event:{event_id}").count() == 1
    assert stale.status_code == author.post(target).status_code == 409
    assert f'href="{page}"' in stale.text
    assert original["version"] == 1
    current = meeting()
    assert current["title"] == "Plano revisto" and current["version"] == 2
    form = author.get(page).text.split(f'action="{target}"')[1].split("</form>")[0]
    assert 'name="version" value="2"' in form
    assert author.post(target, data={"version": current["version"]}).status_code == 302
    with app.app_context():
        assert db.session.get(Event, event_id) is None
        assert Notification.query.filter_by(key=f"event:{event_id}").count() == 0


def test_two_people_changing_the_same_event(team):  # noqa: F811
    app, ids = team
    author, admin = login(app), login(app, "admin")
    event_id = create(app, author)
    path = f"/calendario/evento/{event_id}/editar"
    assert admin.post(path, data=event_form(title="Do administrador", version=1)).status_code == 302
    late = author.post(path, data=event_form(title="Do autor", version=1))
    assert late.status_code == 409 and 'value="Do autor"' in late.text and 'name="version" value="2"' in late.text
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    mate = login(app, "mate")
    author.post(path, data=event_form(version=2, guests=[ids["mate"]]))
    moved = event_form(version=3, guests=[ids["mate"]], start="2026-03-12T10:00", end="2026-03-12T11:00")
    assert together([lambda: author.post(path, data=moved), lambda: reply(mate, event_id, "sim", seen=3)]) == [302, 302]
    assert answers(app, event_id) == {"mate": None}  # The answer never survives a change of time it did not see.


# ── In another calendar ──

def test_the_private_link_shows_only_what_belongs_there(team):  # noqa: F811
    app, ids = team
    author, mate = login(app, "other"), login(app, "mate")
    create(app, author, title="Para todos; com, sinais", description="Segredo da descrição")
    create(app, author, title="Só para o hr", guests=[ids["hr"]])
    event_id = create(app, author, title="Convite", guests=[ids["mate"]], repeats="semanal", repeats_until="2026-04-15")
    leave(app, ids["mate"], date(2026, 3, 16), date(2026, 3, 17), kind="baixa")
    leave(app, ids["worker"], date(2026, 3, 16))
    page = mate.post("/calendario/subscrever").text
    link = page.split('id="feed-link" readonly value="')[1].split('"')[0]
    token = link.rsplit("/", 1)[1]
    assert token not in mate.get("/calendario/subscrever").text
    with app.app_context():
        assert token.removesuffix(".ics") not in CalendarFeed.query.one().token_hash
    guest = app.test_client()
    answer = guest.get(link)
    assert answer.status_code == 200 and answer.mimetype == "text/calendar" and "Set-Cookie" not in answer.headers and answer.headers["Cache-Control"] == "no-store"
    text = answer.text.replace("\r\n ", "")
    assert all(len(line.encode()) <= 75 for line in answer.text.split("\r\n"))
    assert "SUMMARY:Para todos\\; com\\, sinais" in text and "Segredo" not in text and "Só para o hr" not in text
    assert "SUMMARY:Ausência\r\nDTSTART;VALUE=DATE:20260316\r\nDTEND;VALUE=DATE:20260318" in text and "Baixa" not in text and text.count("SUMMARY:Ausência") == 1
    # Ten in the morning in Lisbon is 10:00 UTC in winter and 09:00 after the clocks change.
    assert "DTSTART:20260325T100000Z" in text and "DTSTART:20260401T090000Z" in text and text.count("SUMMARY:Convite") == 6
    assert f"/calendario/evento/{event_id}?dia=2026-04-01\r\n" in text
    assert text.startswith("BEGIN:VCALENDAR\r\nVERSION:2.0") and text.endswith("END:VCALENDAR\r\n") and text.count("BEGIN:VEVENT") == text.count("END:VEVENT")
    reply(mate, event_id, "nao")
    assert "Convite" not in guest.get(link).text
    # A repeating event landing inside the spring-forward clock gap shifts forward cleanly instead of failing.
    create(app, author, title="Madrugada\rTeste", start="2026-03-22T01:30", end="2026-03-22T02:00", repeats="semanal", repeats_until="2026-04-05")
    dst_feed = guest.get(link)
    assert dst_feed.status_code == 200
    dst_text = dst_feed.text.replace("\r\n ", "")
    assert "SUMMARY:Madrugada\\nTeste" in dst_text and "DTSTART:20260329T013000Z\r\nDTEND:20260329T020000Z" in dst_text


def test_calendar_link_distinguishes_half_days_without_reasons_or_fixed_hours(team):  # noqa: F811
    app, ids = team
    day = date(2026, 3, 18)
    leave(app, ids["mate"], day, half="manha", kind="baixa", reason="Consulta privada")
    leave(app, ids["mate"], day, half="tarde", kind="ferias", reason="Viagem privada")
    page = login(app, "mate").post("/calendario/subscrever").text
    link = page.split('id="feed-link" readonly value="')[1].split('"')[0]
    guest = app.test_client()
    for language, labels in (("pt", ("Ausência · Só de manhã", "Ausência · Só de tarde")),
                             ("en", ("Leave · Morning only", "Leave · Afternoon only"))):
        guest.set_cookie("bs_language", language)
        text = guest.get(link).text.replace("\r\n ", "")
        for label in labels:
            assert f"SUMMARY:{label}\r\nDTSTART;VALUE=DATE:20260318\r\nDTEND;VALUE=DATE:20260319\r\nTRANSP:TRANSPARENT" in text
        assert not any(word in text for word in ("privada", "Baixa", "Férias", "Medical", "Vacation"))


def test_changing_only_the_guests_is_noticed_by_whoever_saves_next(team):  # noqa: F811
    app, ids = team
    client = login(app)
    event_id = create(app, client, guests=[ids["mate"]])
    page = f"/calendario/evento/{event_id}/editar"
    assert client.post(page, data=event_form(guests=[ids["mate"], ids["other"]], version=1)).status_code == 302
    stale = client.post(page, data=event_form(guests=[ids["mate"]], version=1))
    assert stale.status_code == 409 and "Alguém alterou este evento" in stale.text
    with app.app_context():
        assert {guest.user_id for guest in db.session.get(Event, event_id).guests} == {ids["mate"], ids["other"]}
    # Saving without changing anything asks nobody to read it again.
    assert client.post(page, data=event_form(guests=[ids["mate"], ids["other"]], version=2)).status_code == 302
    with app.app_context():
        assert db.session.get(Event, event_id).version == 2


def test_the_access_log_never_gets_the_private_address(team):  # noqa: F811
    app, _ids = team
    path = login(app).post("/calendario/subscrever").text.split('id="feed-link" readonly value="http://localhost')[1].split('"')[0]
    for address in (path, "/calendario/ics/errado.ics"):
        environ = EnvironBuilder(path=address).get_environ() | {"RAW_URI": address}  # Gunicorn logs RAW_URI after the response.
        list(app(environ, lambda *_args: None))
        assert environ["RAW_URI"] == "/calendario/ics/oculto.ics"


def test_a_private_link_stops_working(team):  # noqa: F811
    app, ids = team
    client, guest = login(app), app.test_client()

    def link():
        return client.post("/calendario/subscrever").text.split('id="feed-link" readonly value="')[1].split('"')[0]

    first, second = link(), link()
    assert (guest.get(first).status_code, guest.get(second).status_code, guest.get("/calendario/ics/errado.ics").status_code) == (404, 200, 404)
    with app.app_context():
        assert db.session.get(CalendarFeed, ids["worker"]).last_used_at
        db.session.get(User, ids["worker"]).active = False
        db.session.commit()
    assert guest.get(second).status_code == 404
    with app.app_context():
        db.session.get(User, ids["worker"]).active = True
        db.session.commit()
    client = login(app)
    client.post("/calendario/subscrever/terminar")
    assert guest.get(second).status_code == 404 and client.get("/calendario/subscrever").status_code == 200
    assert guest.post("/calendario/subscrever").status_code == 302  # Creating one needs an account.


def test_the_calendar_opens_in_the_month_of_the_event(team):  # noqa: F811
    app, _ids = team
    client = login(app)
    created = client.post("/calendario/evento/novo", data=event_form(start="2027-05-03T10:00", end="2027-05-03T11:00"))
    assert created.location == "/calendario/?data=2027-05-03" and '"date": "2027-05-03"' in client.get(created.location).text
    assert 'href="/calendario/?data=2027-05-03"' in client.get("/calendario/evento/1").text
    assert '"date": null' in client.get("/calendario/").text and '"date": null' in client.get("/calendario/?data=ontem").text
    assert client.post("/calendario/evento/1/apagar", data={"version": 1}).location == "/calendario/?data=2027-05-03"


def test_editing_event_without_commercial_access_cannot_unlink_organisation(team):  # noqa: F811
    from app.models import Organisation
    app, ids = team
    with app.app_context():
        org = Organisation(name="Hospital Ligado")
        db.session.add(org)
        db.session.flush()
        event = Event(title="Reunião clínica", start=datetime(2026, 3, 20, 10, 0), end=datetime(2026, 3, 20, 11, 0), created_by_id=ids["worker"], organisation_id=org.id)
        db.session.add(event)
        db.session.commit()
        org_id, event_id = org.id, event.id
    worker = login(app)
    assert worker.post(f"/calendario/evento/{event_id}/editar", data=event_form(title="Reunião atualizada", version=1, organisation_id="")).status_code == 302
    with app.app_context():
        assert db.session.get(Event, event_id).organisation_id == org_id


def test_repeating_event_rejects_out_of_range_dates_without_breaking_calendar(team):  # noqa: F811
    from app.services import events as event_service

    app, ids = team
    worker = login(app)
    bad = worker.post("/calendario/evento", data=event_form(title="Limite", repeats="diaria", repeats_until="9999-12-31"))
    assert bad.status_code == 400
    assert worker.get("/calendario/eventos?start=2026-03-01&end=2026-04-01").status_code == 200
    event_id = create(app, worker, title="Repetição", repeats="diaria", repeats_until="2026-03-31")
    assert worker.post(f"/calendario/evento/{event_id}/dia", data={"day": "9999-12-31", "version": 1}).status_code == 400
    assert worker.post(f"/calendario/evento/{event_id}/dia", data={"day": "0001-01-01", "version": 1}).status_code == 400
    with app.app_context():
        ev = Event(title="Legacy max", start=datetime(2026, 3, 10, 10, 0), end=datetime(2026, 3, 10, 11, 0), repeats="diaria", repeats_until=date(9999, 12, 31), created_by_id=ids["worker"])
        assert len(event_service.occurrences(ev, date(2026, 3, 10), date(2026, 3, 12))) == 2


def test_concurrent_calendar_feed_creation_never_fails(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    clients = [login(app) for _ in range(4)]
    assert together([lambda client=client: client.post("/calendario/subscrever") for client in clients]) == [200, 200, 200, 200]
    with app.app_context():
        assert CalendarFeed.query.filter_by(user_id=ids["worker"]).count() == 1


def test_feed_owner_updates_last_used_without_clobbering_concurrent_revocation(team):  # noqa: F811
    from app.services import events as event_service

    app, ids = team
    worker = login(app)
    with app.app_context():
        token = event_service.new_feed(db.session.get(User, ids["worker"]))
        db.session.commit()
        owner = event_service.feed_owner(token)
        assert owner.id == ids["worker"]
        assert db.session.get(CalendarFeed, ids["worker"]).last_used_at is not None
    assert worker.get(f"/calendario/ics/{token}.ics").status_code == 200
    assert worker.post("/calendario/subscrever/terminar").status_code == 302
    assert worker.get(f"/calendario/ics/{token}.ics").status_code == 404
