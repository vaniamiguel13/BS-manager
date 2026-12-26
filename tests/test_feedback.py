"""Feedback from any page, replies by administrators and the release notes."""
import html
import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app import db
from app.models import Feedback, Preference
from app.routes.releases import RELEASES

from test_resilience import login, protected, staff, token  # noqa: F401
from test_todo import together


def send(client, body="The chart is cut off", headers=None, **values):
    return client.post("/comentarios/novo", headers=headers,
                       data={"kind": "problema", "body": body, "pagina": "/picagens/?mes=2026-10", **values})


def review(client, item=1, **values):
    return client.post(f"/comentarios/{item}/rever", data={"status": "planeado", "reply": "Next version", "version": 1, **values})


def test_feedback_records_the_page_and_returns_there(staff):  # noqa: F811
    app, ids = staff
    response = login(app).post("/comentarios/novo", headers={"User-Agent": "Synthetic browser " + "x" * 400}, data={
        "kind": "ideia", "body": "  Repeat last week  ", "pagina": "/picagens/?mes=2026-10"})
    assert response.status_code == 302 and response.location == "/picagens/?mes=2026-10"
    with app.app_context():
        item = Feedback.query.one()
        assert (item.user_id, item.kind, item.body, item.page, item.status) == (
            ids["worker"], "ideia", "Repeat last week", "/picagens/?mes=2026-10", "novo")
        assert item.browser.startswith("Synthetic browser") and len(item.browser) == 255


def test_every_signed_in_page_offers_feedback_about_itself(staff):  # noqa: F811
    app, _ = staff
    client = login(app)
    for path, recorded in (("/", "/"), ("/tarefas/?mes=2026-10", "/tarefas/?mes=2026-10"), ("/missing/page", "/missing/page")):
        page = client.get(path).text
        assert f'name="pagina" value="{recorded}"' in page and 'id="feedback-dialog"' in page, path
    # The full page keeps the address it was opened from, so it also works without JavaScript.
    link = re.search(r'class="header-icon feedback-button" href="([^"]+)"', client.get("/tarefas/?mes=2026-10").text)[1]
    page = client.get(link).text
    assert 'name="pagina" value="/tarefas/?mes=2026-10"' in page and "feedback-dialog" not in page
    assert "feedback" not in app.test_client().get("/login").text


@pytest.mark.parametrize("target", ["https://example.invalid/", "//example.invalid", "javascript:alert(1)", ""])
def test_feedback_never_stores_or_opens_an_external_address(staff, target):  # noqa: F811
    app, _ = staff
    client = login(app)
    assert send(client, pagina=target).location == "/"
    with app.app_context():
        assert Feedback.query.one().page == "/"
    assert "example.invalid" not in re.search(r"<main.*?</main>", client.get("/comentarios/novo?pagina=" + target).text, re.S)[0]


@pytest.mark.parametrize("values", [{"body": "   "}, {"body": "x" * 2001}, {"kind": "elogio"}])
def test_invalid_feedback_is_explained_and_not_saved(staff, values):  # noqa: F811
    app, _ = staff
    client = login(app)
    page = send(client, **values)
    assert page.status_code == 400 and "Escolha o tipo e escreva o comentário" in page.text
    answer = send(client, headers={"Accept": "application/json"}, **values)
    assert answer.status_code == 400 and "comentário" in answer.json["error"]
    with app.app_context():
        assert Feedback.query.count() == 0


def test_dialog_receives_a_short_answer_and_expired_sessions_are_redirected(protected):  # noqa: F811
    app, _ = protected
    client = login(app)
    csrf = token(client.get("/"))
    assert send(client, headers={"Accept": "application/json"}).status_code == 400  # No CSRF token.
    assert send(client, headers={"Accept": "application/json"}, csrf_token=csrf).status_code == 201
    client.post("/logout", data={"csrf_token": csrf})
    assert "/login" in send(client, headers={"Accept": "application/json"}, csrf_token=token(client.get("/login"))).location


def test_people_see_only_their_own_feedback_with_the_reply(staff):  # noqa: F811
    app, _ = staff
    worker, other, admin = login(app), login(app, "other"), login(app, "admin")
    send(worker, "Worker <b>comment</b>")
    send(other, "Other comment")
    assert "Other comment" not in worker.get("/comentarios/?estado=todos").text
    assert "Worker" not in re.search(r"<main.*?</main>", other.get("/comentarios/").text, re.S)[0]
    assert review(worker).status_code == 403
    page = admin.get("/comentarios/").text
    assert "Worker &lt;b&gt;comment&lt;/b&gt;" in page and "Other comment" in page
    assert review(admin, next="/comentarios/?estado=novo").location == "/comentarios/?estado=novo"
    answered = worker.get("/comentarios/").text
    assert "Next version" in answered and "Planeado" in answered and "comentarios/1/rever" not in answered


def test_administrators_filter_by_status(staff):  # noqa: F811
    app, _ = staff
    admin = login(app, "admin")
    assert "Ainda não há comentários" in admin.get("/comentarios/").text
    send(admin, "Handled comment")
    review(admin, status="feito")
    assert "Handled comment" not in admin.get("/comentarios/").text and "Nada por tratar" in admin.get("/comentarios/").text
    assert "Handled comment" in admin.get("/comentarios/?estado=feito").text
    assert "Handled comment" in admin.get("/comentarios/?estado=todos").text


def test_reviews_reject_unknown_values_and_outdated_pages(staff):  # noqa: F811
    app, _ = staff
    send(login(app))
    admin = login(app, "admin")
    assert review(admin, status="perdido").status_code == 400
    assert review(admin, reply="x" * 1001).status_code == 400
    assert review(admin, item=99).status_code == 404
    assert review(admin).status_code == 302
    assert review(admin, reply="Overwritten").status_code == 409
    with app.app_context():
        assert Feedback.query.one().reply == "Next version"


def test_only_one_of_two_simultaneous_reviews_is_saved(staff):  # noqa: F811
    app, _ = staff
    send(login(app))
    clients = [login(app, "admin"), login(app, "admin")]
    barrier = Barrier(2)

    def decide(number):
        barrier.wait()
        return review(clients[number], reply=f"Answer {number}").status_code

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(decide, range(2)))
    assert codes == [302, 409]
    with app.app_context():
        assert Feedback.query.one().version == 2


def test_release_notes_link_only_to_pages_the_reader_can_open(staff):  # noqa: F811
    app, _ = staff
    for name in ("worker", "admin"):
        client = login(app, name)
        page = client.get("/novidades").text
        links = re.findall(r'class="btn btn-light" href="([^"]+)">Experimentar', page)
        items = [item for release in RELEASES for item in release["items"] if name == "admin" or not item[3]]
        assert len(links) == sum(item[2] is not None for item in items)
        assert all(client.get(link).status_code == 200 for link in links)
    assert app.test_client().get("/novidades").status_code == 302


def test_new_pages_are_translated(staff):  # noqa: F811
    app, _ = staff
    client = login(app, "admin")
    client.set_cookie("bs_language", "en")
    send(client, "Kept as written")
    for path, texts in (("/comentarios/", ("Problem", "Page /picagens/", "Reply or change the status", "Kept as written")),
                        ("/comentarios/novo", ("Send feedback", "Do not include patient data")),
                        ("/novidades", ("Version 1", "Visible remote work", "Try it"))):
        page = client.get(path).text
        assert all(text in page for text in texts), path
        main = re.sub(r'(name="item" value|href)="[^"]*"', "", re.search(r"<main.*?</main>", page, re.S)[0])  # Not shown.
        assert not re.search(r"[ãõç]", main), path


# ── What each person already tried ──

def tried(app, user_id):
    with app.app_context():
        found = db.session.get(Preference, (user_id, Preference.TRIED))
        return found.value if found else []


def test_each_person_marks_what_they_tried(staff):  # noqa: F811
    app, ids = staff
    client, other = login(app), login(app, "other")
    newest, older = RELEASES[0], RELEASES[1]
    everyone = [[item[0] for item in release["items"] if not item[3]] for release in (newest, older)]
    opened = lambda page: re.findall(r'<details class="card change-history release" open>\s*<summary><h2>Versão (\d+)', page)  # noqa: E731
    assert opened(client.get("/novidades").text) == [str(newest["number"])]

    for title in everyone[0]:
        response = client.post("/novidades/experimentadas", data={"item": f"{newest['number']}:{title}", "tried": "1"})
        assert response.status_code == 302 and response.location.startswith(f"/novidades?versao={newest['number']}#novidade-{newest['number']}-")
    assert tried(app, ids["worker"]) == sorted(f"{newest['number']}:{title}" for title in everyone[0]) and tried(app, ids["other"]) == []
    page = client.get("/novidades").text
    # With nothing left in the newest version, the one before opens. Going back to a version keeps that one open.
    assert opened(page) == [str(older["number"])] and page.count(">Experimentada<") == len(everyone[0])
    assert opened(client.get(f"/novidades?versao={newest['number']}").text) == [str(newest["number"])]
    assert ">Experimentada<" not in other.get("/novidades").text

    # Once more changes nothing, and it can be taken back.
    key = f"{newest['number']}:{everyone[0][0]}"
    client.post("/novidades/experimentadas", data={"item": key, "tried": "1"})
    assert tried(app, ids["worker"]).count(key) == 1
    client.post("/novidades/experimentadas", data={"item": key})
    assert key not in tried(app, ids["worker"])


def test_only_what_the_reader_sees_can_be_marked(staff):  # noqa: F811
    app, ids = staff
    hidden = next(f"{release['number']}:{item[0]}" for release in RELEASES for item in release["items"] if item[3] == "admin")
    for item in (hidden, "9:Não existe", "", None):
        assert login(app).post("/novidades/experimentadas", data={"tried": "1"} | ({} if item is None else {"item": item})).status_code == 400, item
    assert tried(app, ids["worker"]) == []
    assert login(app, "admin").post("/novidades/experimentadas", data={"item": hidden, "tried": "1"}).status_code == 302


def test_marks_made_at_the_same_time_are_all_kept(staff):  # noqa: F811
    app, ids = staff
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    keys = [f"{release['number']}:{item[0]}" for release in RELEASES for item in release["items"] if not item[3]][:4]
    clients = [login(app) for _ in keys]
    assert together([lambda client=client, key=key: client.post("/novidades/experimentadas", data={"item": key, "tried": "1"}) for client, key in zip(clients, keys)]) == [302] * 4
    assert tried(app, ids["worker"]) == sorted(keys)


def test_a_comment_can_start_from_an_item(staff):  # noqa: F811
    app, _ = staff
    client = login(app)
    release = RELEASES[1]
    title = next(item[0] for item in release["items"] if not item[3])
    link = html.unescape(re.search(rf'href="([^"]+)">Comentar<span class="visually-hidden">: {title}<', client.get(f"/novidades?versao={release['number']}").text)[1])
    page = client.get(link).text
    assert re.search(r"<textarea[^>]*>([^<]*)</textarea>", page)[1] == f"{title}: " and f'name="pagina" value="/novidades?versao={release["number"]}"' in page
    assert re.search(r"<textarea[^>]*>([^<]*)</textarea>", client.get("/comentarios/novo?sobre=9:<b>").text)[1] == ""


@pytest.mark.parametrize("audience", ["admin", "financas:editar"])
def test_feedback_only_prefills_visible_release_items(staff, audience):  # noqa: F811
    app, _ = staff
    number, title = next((release["number"], item[0]) for release in RELEASES for item in release["items"] if item[3] == audience)
    for role, expected in (("worker", ""), ("admin", f"{title}: ")):
        page = login(app, role).get("/comentarios/novo", query_string={"sobre": f"{number}:{title}"})
        assert re.search(r"<textarea[^>]*>([^<]*)</textarea>", page.text)[1] == expected


def test_feedback_list_queries_stay_constant_as_authors_grow(staff):  # noqa: F811
    from sqlalchemy import event
    from app.models import User

    app, ids = staff
    admin = login(app, "admin")
    assert admin.get("/").status_code == 200
    with app.app_context():
        engine = db.engine
        db.session.add(Feedback(user_id=ids["worker"], kind="ideia", body="Primeira", page="/", status="feito", reply="ok", reviewer_id=ids["admin"]))
        db.session.commit()

    def count():
        seen = []
        listener = lambda *args: seen.append(args[2])  # noqa: E731
        event.listen(engine, "before_cursor_execute", listener)
        try:
            assert admin.get("/comentarios/?estado=todos").status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return len(seen)

    before = count()
    with app.app_context():
        for i in range(6):
            extra = User(name=f"Autor {i}", email=f"autor{i}@example.invalid", password_hash="x")
            db.session.add(extra)
            db.session.flush()
            db.session.add(Feedback(user_id=extra.id, kind="ideia", body=f"Ideia {i}", page="/", status="feito", reply="ok", reviewer_id=ids["admin"]))
        db.session.commit()
    assert count() == before
