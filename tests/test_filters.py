"""Filters kept under a name and cards hidden from the home page: only for the person who chose them."""
import pytest

from app import db
from app.models import AreaAccess, Notification, Preference, SavedFilter, TaskEntry

from test_customers import create as create_organisation
from test_people import DAY, concurrent, team  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_todo import add_task, together


def keep(client, name="Urgentes", page="tarefas", query="prioridade=alta"):
    return client.post("/filtros/", data={"page": page, "name": name, "query": query})


def kept(app, user_id):
    with app.app_context():
        return {(item.page, item.name): item.filters for item in SavedFilter.query.filter_by(user_id=user_id)}


# ── Saved filters ──

def test_filters_are_kept_found_again_and_deleted(team):  # noqa: F811
    app, ids = team
    client = login(app)
    assert "Guardar estes filtros" not in client.get("/a-fazer/").text and "Guardar estes filtros" not in client.get("/a-fazer/?prioridade=&page=2").text
    page = client.get("/a-fazer/?prioridade=alta&projeto=").text
    assert 'name="query" value="prioridade=alta"' in page
    assert keep(client, "  Coisas   urgentes ").location.endswith("/a-fazer/?prioridade=alta")
    page = client.get("/a-fazer/").text
    assert 'href="/a-fazer/?prioridade=alta"' in page and "Coisas urgentes" in page and "aria-current=\"true\"" not in page
    page = client.get("/a-fazer/?projeto=&prioridade=alta").text
    assert "Guardar estes filtros" not in page and 'aria-current="true">Coisas urgentes' in page
    form = {"page": "tarefas", "name": "Coisas urgentes", "query": "prioridade=alta"}
    assert client.post("/filtros/1/apagar", data=form).location.endswith("/a-fazer/?prioridade=alta")
    assert kept(app, ids["worker"]) == {} and "Coisas urgentes" not in client.get("/a-fazer/").text


def test_an_old_tab_cannot_delete_a_replaced_filter(team):  # noqa: F811
    app, ids = team
    client = login(app)
    original = keep(client).location
    form = {"page": "tarefas", "name": "Urgentes", "query": "prioridade=alta"}
    replacement = keep(client, query="prioridade=urgente").location
    stale = client.post("/filtros/1/apagar", data=form)
    assert stale.status_code == 409 and f'href="{replacement}"' in stale.text
    assert client.post("/filtros/1/apagar").status_code == 409
    assert kept(app, ids["worker"]) == {("tarefas", "Urgentes"): "prioridade=urgente"}
    assert 'aria-current="true">Urgentes' not in client.get(original).text
    assert 'aria-current="true">Urgentes' in client.get(replacement).text
    assert client.post("/filtros/1/apagar", data={**form, "query": "prioridade=urgente"}).status_code == 302
    assert kept(app, ids["worker"]) == {}


def test_the_same_name_replaces_and_each_list_has_its_own(team):  # noqa: F811
    app, ids = team
    client = login(app, "finance")
    keep(client, "Meus")
    keep(client, "Meus", query="prioridade=baixa&page=3&estado=")
    keep(client, "Meus", "despesas", "estado=porpagar")
    assert kept(app, ids["finance"]) == {("tarefas", "Meus"): "prioridade=baixa", ("despesas", "Meus"): "estado=porpagar"}
    assert "estado=porpagar" not in client.get("/a-fazer/").text


def test_nobody_sees_or_deletes_the_filters_of_others(team):  # noqa: F811
    app, ids = team
    keep(login(app), "Segredo")
    for name in ("other", "admin"):
        client = login(app, name)
        assert "Segredo" not in client.get("/a-fazer/").text and client.post("/filtros/1/apagar").status_code == 404
    assert len(kept(app, ids["worker"])) == 1


@pytest.mark.parametrize("values", ({"page": "outra"}, {"page": ""}, {"query": ""}, {"query": "prioridade="}, {"query": "page=3"}, {"query": "a=" + "b" * 600}))
def test_invalid_filters_are_refused(team, values):  # noqa: F811
    app, ids = team
    assert keep(login(app), **values).status_code == 400 and kept(app, ids["worker"]) == {}


def test_search_can_be_used_but_not_saved_past_the_encoded_limit(team):  # noqa: F811
    app, ids = team
    client = login(app, "finance")
    create_organisation(client, name="Norte")
    path = "/organizacoes/?q=" + "ã" * 83  # q= and 83 six-character encodings fill 500 characters.
    page = client.get(path).text
    assert "Guardar estes filtros" in page
    assert keep(client, "Longo", "organizacoes", "q=" + "ã" * 83).status_code == 302
    assert len(kept(app, ids["finance"])["organizacoes", "Longo"]) == 500
    longer = client.get(path + "a")
    assert longer.status_code == 200 and "Guardar estes filtros" not in longer.text
    assert "Encurte a pesquisa ou retire um filtro" in longer.text
    assert 'aria-current="true">Longo' not in longer.text and ">Longo</a>" in longer.text
    client.set_cookie("bs_language", "en")
    assert "Shorten the search or remove a filter" in client.get(path + "a").text


def test_oversized_submission_cannot_replace_a_filter_with_a_partial_query(team):  # noqa: F811
    app, ids = team
    client = login(app)
    keep(client)
    query = "prioridade=baixa&page=" + "1" * 1000 + "&estado=feito"
    assert keep(client, query=query).status_code == 400
    assert kept(app, ids["worker"]) == {("tarefas", "Urgentes"): "prioridade=alta"}


def test_a_name_is_needed_and_there_is_a_limit(team):  # noqa: F811
    app, ids = team
    client = login(app)
    for name in ("   ", "x" * 61):
        assert "Indique um nome até 60 caracteres." in client.get(keep(client, name).location).text
    with app.app_context():
        db.session.add_all(SavedFilter(user_id=ids["worker"], page="tarefas", name=f"Filtro {n}", filters=f"projeto={n}") for n in range(20))
        db.session.commit()
    assert "Já guardou 20 filtros nesta página." in client.get(keep(client).location).text and len(kept(app, ids["worker"])) == 20
    # Replacing one of them still works, and another list has its own limit.
    keep(client, "Filtro 3")
    keep(client, page="oportunidades", query="estado=ganhas")
    assert kept(app, ids["worker"])["tarefas", "Filtro 3"] == "prioridade=alta" and len(kept(app, ids["worker"])) == 21


def test_a_filter_never_leads_out_of_the_app(team):  # noqa: F811
    app, _ids = team
    client = login(app)
    keep(client, "<b>x</b>", query="next=//example.invalid&q=\"><script>")
    page = client.get("/a-fazer/").text
    assert 'href="/a-fazer/?next=%2F%2Fexample.invalid&amp;q=%22%3E%3Cscript%3E"' in page and "&lt;b&gt;x&lt;/b&gt;" in page and "<b>x</b>" not in page


def test_the_same_filter_saved_twice_at_once_is_one(concurrent):  # noqa: F811
    app, ids = concurrent
    clients = [login(app) for _ in range(3)]
    assert together([lambda client=client: keep(client) for client in clients]) == [302] * 3
    assert len(kept(app, ids["worker"])) == 1


# ── Cards of the home page ──

ALL = ("resumo", "trabalho", "documentos", "tarefas", "comentarios", "passos", "ficheiros", "renovacoes", "financas", "pessoas", "eventos", "semana", "equipa")


def choose(client, *hidden):
    return client.post("/inicio/cartoes", data={name: "1" for name in ALL if name not in hidden})


def test_hidden_cards_leave_the_home_page_of_that_person_only(team):  # noqa: F811
    app, ids = team
    for name in ("worker", "other"):
        add_task(app, ids[name], title="Rever o guia", assignee_id=ids[name], due_on=DAY)
    client, colleague = login(app), login(app, "other")
    assert "Rever o guia" in client.get("/").text and "Horas por dia" in client.get("/").text
    assert choose(client, "tarefas", "semana", "resumo", "trabalho").status_code == 302
    page = client.get("/").text
    for text in ("As minhas tarefas", "Rever o guia", "Horas por dia", "Horas hoje", "Trabalho de hoje"):
        assert text not in page, text
    assert "Registar entrada" in page and "Equipa nos próximos 30 dias" in page, "The clock always stays."
    assert "Rever o guia" in colleague.get("/").text
    choose(client)
    assert "Rever o guia" in client.get("/").text
    with app.app_context():
        assert Preference.query.count() == 0


def test_hiding_work_keeps_the_count_in_the_summary(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        for name in ("other", "other", "mate"):
            db.session.add(TaskEntry(user_id=ids[name], date=DAY, title="Rever o plano", hours=1))
        db.session.commit()
    client = login(app, "other")
    choose(client, "trabalho")
    page = client.get("/").text
    assert "Rever o plano" not in page
    assert "Registos hoje</span><strong>2</strong>" in page


def test_hidden_cards_skip_team_hours_and_work_queries(team):  # noqa: F811
    from sqlalchemy import event

    app, _ids = team
    client = login(app, "admin")
    choose(client, *ALL)
    client.get("/")  # Let any daily reminders run before counting card queries.
    tables = {"leave_request", "office_day", "task_entry", "attendance_request", "project"}
    reads = set()

    def observe(_conn, _cursor, statement, *_args):
        sql = " ".join(statement.split()) + " "
        reads.update(table for table in tables if f"FROM {table} " in sql)

    with app.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", observe)
    try:
        assert "Registar entrada" in client.get("/").text
        assert not reads
        choose(client)
        assert "Trabalho de hoje" in client.get("/").text
        assert reads == tables
    finally:
        event.remove(engine, "before_cursor_execute", observe)


def test_only_cards_of_your_areas_are_offered_and_the_rest_is_kept(team):  # noqa: F811
    app, ids = team
    offered = {name: login(app, name).get("/inicio/cartoes").text for name in ("worker", "finance", "hr", "admin")}
    assert [name for name, page in offered.items() if "Finanças a tratar" in page] == ["finance", "admin"]
    assert [name for name, page in offered.items() if "Pessoas a tratar" in page] == ["hr", "admin"]
    finance = login(app, "finance")
    choose(finance, "financas")
    with app.app_context():
        AreaAccess.query.filter_by(user_id=ids["finance"]).delete()
        db.session.commit()
    choose(login(app, "finance"), "eventos")
    with app.app_context():
        assert sorted(db.session.get(Preference, (ids["finance"], "cartoes")).value) == ["eventos", "financas"], "Getting the area back finds the card as it was."


def test_every_card_can_be_hidden_at_once(team):  # noqa: F811
    app, _ids = team
    client = login(app, "admin")
    choose(client, *ALL)
    assert client.get("/").status_code == 200 and "Registar entrada" in client.get("/").text
    page = client.get("/inicio/cartoes").text
    assert " checked" not in page.split("<main")[1].split("</main>")[0]


def test_concurrent_preferences_and_filter_delete_do_not_conflict(concurrent):  # noqa: F811
    app, ids = concurrent
    clients = [login(app, "worker") for _ in range(3)]
    assert together([lambda c=c: choose(c, "semana") for c in clients]) == [302, 302, 302]
    assert together([lambda c=c: c.post("/notificacoes/escolher", data={"decidir": "1"}) for c in clients]) == [302, 302, 302]
    with app.app_context():
        assert db.session.get(Preference, (ids["worker"], Preference.HIDDEN)).value == ["semana"]
        quiet = db.session.get(Preference, (ids["worker"], Preference.QUIET))
        assert set(quiet.value) == set(Notification.KINDS) - {Notification.DECIDE}
    assert keep(clients[0]).status_code == 302
    with app.app_context():
        filter_id = SavedFilter.query.filter_by(user_id=ids["worker"]).one().id
    form = {"page": "tarefas", "name": "Urgentes", "query": "prioridade=alta"}
    assert together([lambda c=c: c.post(f"/filtros/{filter_id}/apagar", data=form) for c in clients]) == [302, 404, 404]
    assert kept(app, ids["worker"]) == {}
