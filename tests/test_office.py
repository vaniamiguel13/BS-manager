"""Days at the office: usual weekdays, exceptions and who is there."""
from datetime import date

from app import db
from app.models import CompanyHoliday, OfficeDay, User
from app.services import office

from test_hours import leave
from test_people import DAY, team  # noqa: F401
from test_resilience import login, staff  # noqa: F401


def there(app, *day):
    with app.app_context():
        day = date(*day)
        return [person.name.lower() for person in office.present(day, day)[day]]


def test_usual_days_and_exceptions(team):  # noqa: F811
    app, ids = team  # Tuesday 10 March 2026.
    client = login(app)
    assert client.post("/escritorio/habituais", data={"weekdays": ["1", "3"]}).status_code == 302
    assert there(app, 2026, 3, 10) == there(app, 2026, 3, 12) == ["worker"] and there(app, 2026, 3, 11) == []
    client.post("/escritorio/dia", data={"day": "2026-03-10", "going": "0"})
    client.post("/escritorio/dia", data={"day": "2026-03-11", "going": "1"})
    assert there(app, 2026, 3, 10) == [] and there(app, 2026, 3, 11) == ["worker"]
    # Going back to the usual leaves nothing behind.
    client.post("/escritorio/dia", data={"day": "2026-03-10", "going": "1"})
    with app.app_context():
        assert [(item.day, item.present) for item in OfficeDay.query] == [(date(2026, 3, 11), True)]
    page = login(app, "other").get("/escritorio/").text
    assert page.count("worker") + page.count("Worker") >= 3 and "No escritório hoje" in login(app, "other").get("/").text


def test_holidays_and_absences_empty_the_office(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        for name in ("worker", "mate", "other"):
            db.session.get(User, ids[name]).office_weekdays = "0,1,2,3,4"
        db.session.add(CompanyHoliday(name="Ponte", day=date(2026, 3, 13)))
        db.session.commit()
    leave(app, ids["mate"], date(2026, 3, 11))
    leave(app, ids["worker"], date(2026, 3, 11), half="manha")
    leave(app, ids["other"], date(2026, 3, 11), kind="teletrabalho")
    assert there(app, 2026, 3, 13) == [] and there(app, 2026, 3, 11) == ["other", "worker"]
    # Both morning and afternoon approved leaves on the same day also keep the person out of the office.
    leave(app, ids["worker"], date(2026, 3, 11), half="tarde")
    assert there(app, 2026, 3, 11) == ["other"]
    # Someone may still go on a holiday or a Saturday, when they say so.
    login(app).post("/escritorio/dia", data={"day": "2026-03-13", "going": "1"})
    login(app).post("/escritorio/dia", data={"day": "2026-03-14", "going": "1"})
    assert there(app, 2026, 3, 13) == there(app, 2026, 3, 14) == ["worker"]
    assert "Sáb" in login(app).get("/escritorio/").text and "Dom" not in login(app).get("/escritorio/").text.split("office-week")[1].split("</ul>\n<form")[0]


def test_only_days_ahead_can_be_marked(team):  # noqa: F811
    app, _ids = team
    client = login(app)
    for values in ({"day": "2026-03-09", "going": "1"}, {"day": "2027-03-20", "going": "1"}, {"day": "x", "going": "1"}, {"day": "2026-03-12"}, {"day": "2026-03-12", "going": "2"}):
        assert client.post("/escritorio/dia", data=values).status_code == 400, values
    assert client.post("/escritorio/habituais", data={"weekdays": ["7"]}).status_code == 400
    assert client.get("/escritorio/?semana=0001-01-01").status_code == 400
    assert app.test_client().get("/escritorio/").status_code == 302


def test_dashboard_hides_remote_when_both_half_days_are_approved_absence(team):  # noqa: F811
    app, ids = team
    client = login(app)
    leave(app, ids["other"], DAY, kind="teletrabalho")
    leave(app, ids["other"], DAY, half="manha")
    assert "Em teletrabalho hoje" in client.get("/").text
    leave(app, ids["other"], DAY, half="tarde")
    assert "Em teletrabalho hoje" not in client.get("/").text


def test_remote_half_day_is_hidden_only_during_matching_leave(team):  # noqa: F811
    app, ids = team
    for name in ("other", "mate"):
        leave(app, ids[name], DAY, kind="baixa", half="manha", reason="Private detail")
    leave(app, ids["other"], DAY, kind="teletrabalho", half="manha")
    leave(app, ids["mate"], DAY, kind="teletrabalho", half="tarde")
    page = login(app).get("/").text
    remote = page.split("Em teletrabalho hoje")[1].split("</ul>")[0]
    assert "Other" not in remote and "Mate" in remote and "Só de tarde" in remote
    assert "Private detail" not in page
    assert "Other" in page.split("Fora hoje")[1].split("</ul>")[0]


def test_full_day_away_blocks_office_marking_even_from_a_stale_page(team):  # noqa: F811
    app, ids = team
    client = login(app)
    day = date(2026, 3, 11)
    field = f'name="day" value="{day}"'
    leave(app, ids["worker"], day, half="manha")
    assert field in client.get("/escritorio/").text
    leave(app, ids["worker"], day, half="tarde")
    response = client.post("/escritorio/dia", data={"day": str(day), "going": "1"}, follow_redirects=True)
    assert "Marcado: vai ao escritório." not in response.text
    assert "Não foi possível marcar a ida ao escritório durante uma ausência aprovada." in response.text
    assert response.text.count("Tem uma ausência aprovada para todo o dia.") == 1
    assert field not in response.text
    with app.app_context():
        assert db.session.get(OfficeDay, (ids["worker"], day)) is None
    other = login(app, "other").get("/escritorio/").text
    assert field in other and "Tem uma ausência aprovada" not in other
    client.set_cookie("bs_language", "en")
    leave(app, ids["worker"], date(2026, 3, 12), kind="baixa", reason="Private absence")
    page = client.get("/escritorio/").text
    assert page.count("You have approved leave for the whole day.") == 2
    assert "Private absence" not in page


def test_first_weekend_visit_can_be_added_and_removed_without_changing_usual_days(team):  # noqa: F811
    app, ids = team
    client = login(app)
    saturday = 'name="day" value="2026-03-14"'
    sunday = 'name="day" value="2026-03-15"'
    page = client.get("/escritorio/").text
    assert saturday in page and sunday in page
    assert page.count('action="/escritorio/dia"') == 5  # Tuesday to Friday and one weekend form.
    marked = client.post("/escritorio/dia", data={"day": "2026-03-14", "going": "1"}, follow_redirects=True)
    assert there(app, 2026, 3, 14) == ["worker"] and marked.text.count(saturday) == 1
    assert saturday not in marked.text.split('class="form-details office-weekend"')[1]
    removed = client.post("/escritorio/dia", data={"day": "2026-03-14", "going": "0"}, follow_redirects=True)
    assert saturday in removed.text.split('class="form-details office-weekend"')[1]
    assert there(app, 2026, 3, 14) == there(app, 2026, 3, 21) == []
    leave(app, ids["worker"], date(2026, 3, 13), date(2026, 3, 16))
    assert "office-weekend" not in client.get("/escritorio/").text
    assert "office-weekend" not in client.get("/escritorio/?semana=2026-03-02").text
    assert "office-weekend" not in client.get("/escritorio/?semana=2027-03-15").text
