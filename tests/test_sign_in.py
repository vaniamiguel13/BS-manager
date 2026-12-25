"""Signing in: the second step, the devices in use and the links to choose a password."""
import re
from datetime import timedelta

import pytest
from flask import request
from itsdangerous import URLSafeTimedSerializer

from app import db
from app.attendance_time import utc_now
from app.models import RecordChange, RecoveryCode, SignIn, User
from app.routes import admin
from app.services import authentication, settings, two_step
from app.utils import full_url

from test_reports import account
from test_resilience import PASSWORD, login, staff, token  # noqa: F401
from test_todo import concurrent, together  # noqa: F401
from test_projects import work  # noqa: F401

STEP = "/perfil/dois-passos"


class Phone:
    """An authenticator app whose clock the test sets."""

    def __init__(self, monkeypatch):
        self.step = 59_000_000
        monkeypatch.setattr("app.services.two_step._step", lambda: self.step)

    def read(self, page):
        import base64
        self.secret = base64.b32decode(re.search(r'setup-key">([^<]+)<', page)[1].replace(" ", ""))

    def code(self, after=0):
        return two_step._code(self.secret, self.step + after)


@pytest.fixture
def phone(monkeypatch):
    return Phone(monkeypatch)


def activate(client, phone):
    """Turn the second step on and return the recovery codes."""
    assert client.post(STEP, data={"action": "begin", "current_password": PASSWORD}).status_code == 302
    phone.read(client.get(STEP).text)
    page = client.post(STEP, data={"action": "confirm", "code": phone.code()})
    assert page.status_code == 200
    phone.step += 1
    return re.findall(r"<code>([^<]+)</code>", page.text)


def halfway(app, name="worker"):
    client = login(app, name)
    assert client.get("/").location == "/login?next=/"  # The password alone opens nothing.
    return client


def choose(app, name, value):
    with app.app_context():
        settings.put(name, value)
        db.session.commit()


# ── The second step ──

def test_the_codes_are_those_of_the_standard():
    """The examples published with RFC 6238, for the last six digits."""
    for moment, code in ((59, "287082"), (1111111109, "081804"), (1111111111, "050471"), (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130")):
        assert two_step._code(b"12345678901234567890", moment // 30) == code


def test_the_second_step_is_asked_after_the_password_and_each_code_works_once(staff, phone):  # noqa: F811
    app, ids = staff
    codes = activate(login(app), phone)
    assert len(set(codes)) == 8 and all(re.fullmatch(r"([a-z2-9]{4}-){3}[a-z2-9]{4}", code) for code in codes)

    client = halfway(app)
    assert "Segundo passo" in client.get("/login/codigo").text
    assert client.post("/login/codigo", data={"code": phone.code(-2)}).status_code == 400  # Too old.
    code = phone.code()
    assert client.post("/login/codigo", data={"code": code[:3] + " " + code[3:]}).status_code == 302
    assert client.get("/").status_code == 200

    # Whoever saw that code cannot use it, nor the one before.
    other = halfway(app)
    assert [other.post("/login/codigo", data={"code": value}).status_code for value in (code, phone.code(-1), "", "abc")] == [400] * 4
    assert other.post("/login/codigo", data={"code": phone.code(1)}).status_code == 302  # A phone slightly ahead.

    # A recovery code works once, however it is typed.
    third = halfway(app)
    assert third.post("/login/codigo", data={"code": codes[0].upper().replace("-", " ")}).status_code == 302
    assert halfway(app).post("/login/codigo", data={"code": codes[0]}).status_code == 400
    assert "por usar: 7" in third.get(STEP).text


def test_the_second_step_goes_on_to_the_page_that_was_asked_for(staff, phone):  # noqa: F811
    app, _ids = staff
    activate(login(app), phone)
    client = app.test_client()
    step = client.post("/login?next=/ferias/", data={"email": "worker@example.invalid", "password": PASSWORD}).location
    assert client.post(step, data={"code": phone.code()}).location == "/ferias/"
    phone.step += 1
    client = app.test_client()
    step = client.post("/login?next=https://example.invalid/", data={"email": "worker@example.invalid", "password": PASSWORD}).location
    assert client.post(step, data={"code": phone.code()}).location == "/"


def test_too_many_wrong_codes_stop_the_account_even_with_a_right_one(staff, phone):  # noqa: F811
    app, _ids = staff
    activate(login(app), phone)
    client = halfway(app)
    statuses = [client.post("/login/codigo", data={"code": "000000"}).status_code for _ in range(11)]
    assert statuses == [400] * 10 + [429]
    assert client.post("/login/codigo", data={"code": phone.code()}).status_code == 429
    assert halfway(app).post("/login/codigo", data={"code": phone.code()}).status_code == 429  # Typing the password again does not help.


def test_the_time_between_password_and_code_is_limited(staff, phone, monkeypatch):  # noqa: F811
    app, _ids = staff
    activate(login(app), phone)
    client, later = halfway(app), utc_now() + timedelta(minutes=11)
    monkeypatch.setattr("app.routes.auth.utc_now", lambda: later)
    response = client.post("/login/codigo", data={"code": phone.code()})
    assert response.location.startswith("/login") and client.get("/").location == "/login?next=/"
    assert app.test_client().get("/login/codigo").status_code == 302


def test_a_password_changed_meanwhile_ends_the_wait_for_the_code(staff, phone):  # noqa: F811
    app, ids = staff
    activate(login(app), phone)
    client = halfway(app)
    with app.app_context():
        db.session.get(User, ids["worker"]).set_password("another-synthetic-password")
        db.session.commit()
    assert client.post("/login/codigo", data={"code": phone.code()}).location.startswith("/login")
    assert client.get("/").location == "/login?next=/"


def test_every_change_asks_for_the_password_and_the_key_is_shown_only_where_it_started(staff, phone):  # noqa: F811
    app, ids = staff
    client, other = login(app), login(app)
    for action, status in (("begin", 400), ("confirm", 409), ("codes", 409), ("off", 409), ("", 409)):
        assert client.post(STEP, data={"action": action, "current_password": "wrong", "code": "000000"}).status_code == status
    client.post(STEP, data={"action": "begin", "current_password": PASSWORD})
    phone.read(client.get(STEP).text)
    assert "setup-key" not in other.get(STEP).text and other.post(STEP, data={"action": "confirm", "code": phone.code()}).status_code == 409
    assert client.post(STEP, data={"action": "confirm", "code": "000000"}).status_code == 400
    assert login(app).get("/").status_code == 200  # Not on until the phone proved that it works.
    page = client.post(STEP, data={"action": "confirm", "code": phone.code()})
    assert "setup-key" not in client.get(STEP).text and "Códigos de recuperação" in page.text
    old = re.findall(r"<code>([^<]+)</code>", page.text)

    assert [client.post(STEP, data={"action": action, "current_password": "wrong"}).status_code for action in ("begin", "codes", "off")] == [400] * 3
    new = re.findall(r"<code>([^<]+)</code>", client.post(STEP, data={"action": "codes", "current_password": PASSWORD}).text)
    waiting = halfway(app)
    assert waiting.post("/login/codigo", data={"code": old[0]}).status_code == 400 and waiting.post("/login/codigo", data={"code": new[0]}).status_code == 302
    assert client.post(STEP, data={"action": "off", "current_password": PASSWORD}).status_code == 302
    assert login(app).get("/").status_code == 200
    with app.app_context():
        assert RecoveryCode.query.count() == 0
        assert [entry.changes for entry in RecordChange.query.filter_by(kind="user", record_id=ids["worker"]).order_by(RecordChange.id)] == [{"two_step": [False, True]}, {"two_step": [True, False]}]


def test_another_phone_replaces_the_first(staff, phone):  # noqa: F811
    app, _ids = staff
    client = login(app)
    activate(client, phone)
    first = phone.secret
    activate(client, phone)
    assert phone.secret != first
    waiting = halfway(app)
    assert waiting.post("/login/codigo", data={"code": two_step._code(first, phone.step)}).status_code == 400
    assert waiting.post("/login/codigo", data={"code": phone.code()}).status_code == 302
    # An unconfirmed phone replacement cannot be used to finish a pending second-step sign-in.
    pending = halfway(app)
    assert client.post(STEP, data={"action": "begin", "current_password": PASSWORD}).status_code == 302
    phone.read(client.get(STEP).text)
    assert pending.post("/login/codigo", data={"code": phone.code()}).status_code == 400


def test_revoking_a_session_does_not_fail_when_seen_updates(staff, monkeypatch):  # noqa: F811
    from flask import g
    from app.services import authentication
    app, ids = staff
    client, start = login(app), utc_now()
    monkeypatch.setattr("app.services.authentication.utc_now", lambda: start + timedelta(minutes=20))
    with app.test_request_context("/"):
        sign_in = SignIn.query.filter_by(user_id=ids["worker"]).one()
        g.sign_in = sign_in
        _ = sign_in.last_seen_at
        # Simulate another device ending this session on a separate connection before seen() updates it.
        with db.engine.begin() as connection:
            connection.execute(SignIn.__table__.delete().where(SignIn.id == sign_in.id))
        authentication.seen()


def test_a_copy_of_the_database_gives_no_codes(staff, phone):  # noqa: F811
    """Neither the secret nor a recovery code or session is stored in a form that can be used."""
    app, ids = staff
    client = login(app)
    codes = activate(client, phone)
    with app.app_context():
        user = db.session.get(User, ids["worker"])
        stored = " ".join(str(value) for value in (user.two_step_salt, *(item.code_hash for item in RecoveryCode.query), *(item.token_hash for item in SignIn.query)))
        cookie = client.get_cookie("session").value
        assert phone.secret.hex() not in stored and not any(code.replace("-", "") in stored for code in codes) and cookie not in stored
        app.secret_key = "another-synthetic-key-for-this-test-only"
        assert two_step._secret(user) != phone.secret


def test_the_company_can_ask_for_it_and_nothing_else_opens_until_then(staff, phone):  # noqa: F811
    app, _ids = staff
    admin, worker = login(app, "admin"), login(app)
    choose(app, settings.TWO_STEP, settings.ADMINISTRATORS)
    assert worker.get("/").status_code == 200
    for path in ("/", "/perfil", "/gestao/definicoes", "/admin/utilizadores", "/perfil/copia"):
        assert admin.get(path).location == STEP, path
    assert admin.post("/perfil/sessoes").location == STEP and admin.get(STEP).status_code == 200
    activate(admin, phone)
    assert admin.get("/gestao/definicoes").status_code == 200
    assert admin.post(STEP, data={"action": "off", "current_password": PASSWORD}).status_code == 409
    choose(app, settings.TWO_STEP, settings.EVERYONE)
    assert worker.get("/").location == STEP and worker.post("/logout").location == "/login"


def test_the_setting_needs_the_second_step_of_whoever_turns_it_on(staff, phone):  # noqa: F811
    from test_settings import settings_form

    app, _ids = staff
    admin = login(app, "admin")
    assert "Ative primeiro os dois passos" in admin.post("/gestao/definicoes", data=settings_form(admin, security_two_step="todos")).text
    activate(admin, phone)
    assert admin.post("/gestao/definicoes", data=settings_form(admin, security_two_step="todos")).status_code == 302
    assert login(app).get("/").location == STEP


def test_an_administrator_or_the_operator_can_turn_it_off_for_a_lost_phone(staff, phone):  # noqa: F811
    app, ids = staff
    worker = login(app)
    activate(worker, phone)
    assert login(app, "other").post(f"/admin/utilizadores/{ids['worker']}/dois-passos").status_code == 403
    admin = login(app, "admin")
    assert "Desativar os dois passos" in admin.get(f"/admin/utilizadores/{ids['worker']}").text
    assert admin.post(f"/admin/utilizadores/{ids['worker']}/dois-passos").status_code == 302
    assert worker.get("/").location == "/login?next=/"  # A lost phone may still be signed in.
    assert login(app).get("/").status_code == 200
    assert admin.post(f"/admin/utilizadores/{ids['admin']}/dois-passos").status_code == 409  # Your own is changed in the profile.

    activate(login(app), phone)
    runner = app.test_cli_runner()
    assert runner.invoke(args=["reset-two-step", "--email", "nobody@example.invalid"]).exit_code == 1
    result = runner.invoke(args=["reset-two-step", "--email", "worker@example.invalid"])
    assert result.exit_code == 0, result.output
    assert login(app).get("/").status_code == 200


def test_one_code_sent_twice_at_once_enters_once(concurrent, phone):  # noqa: F811
    app, _ids = concurrent
    codes = activate(login(app), phone)
    clients = [halfway(app) for _ in range(4)]
    assert together([lambda client=client: client.post("/login/codigo", data={"code": phone.code()}) for client in clients]) == [302, 400, 400, 400]
    clients = [halfway(app) for _ in range(4)]
    assert together([lambda client=client: client.post("/login/codigo", data={"code": codes[0]}) for client in clients]) == [302, 400, 400, 400]


# ── Devices ──

def test_each_device_is_listed_and_can_be_signed_out(staff):  # noqa: F811
    app, ids = staff
    agent = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"}
    here, phone_, tablet, stranger = login(app), app.test_client(), login(app), login(app, "other")
    phone_.post("/login", data={"email": "worker@example.invalid", "password": PASSWORD}, headers=agent)
    page = here.get("/perfil").text
    assert "Safari · iPhone" in page and page.count("Terminar<span") == 2 and page.count("Esta sessão") == 1
    with app.app_context():
        mine = SignIn.query.filter_by(user_id=ids["worker"]).order_by(SignIn.id).all()
        first, last, foreign = mine[0].id, mine[-1].id, SignIn.query.filter_by(user_id=ids["other"]).one().id
    here.post("/perfil/sessoes", data={"sign_in": last})
    assert phone_.get("/").location == "/login?next=/" and tablet.get("/").status_code == 200
    # Neither someone else's session nor the present one can be ended here.
    here.post("/perfil/sessoes", data={"sign_in": foreign})
    here.post("/perfil/sessoes", data={"sign_in": first})
    assert stranger.get("/").status_code == here.get("/").status_code == 200
    here.post("/perfil/sessoes")
    assert tablet.get("/").location == "/login?next=/" and here.get("/").status_code == 200


def test_signing_out_leaves_the_other_devices(staff):  # noqa: F811
    app, _ids = staff
    one, two = login(app), login(app)
    cookie = one.get_cookie("session").value
    one.post("/logout")
    assert two.get("/").status_code == 200
    one.set_cookie("session", cookie)  # A copy of the cookie is worth nothing afterwards.
    assert one.get("/").location == "/login?next=/"


def test_a_new_password_ends_every_other_session_and_the_present_one_stays(staff):  # noqa: F811
    app, _ids = staff
    here, elsewhere = login(app), login(app)
    new = "a-new-synthetic-password"
    assert here.post("/perfil", data={"action": "password", "current_password": PASSWORD, "new_password": new, "confirm_password": new}).status_code == 302
    assert here.get("/").status_code == 200 and elsewhere.get("/").location == "/login?next=/"


def test_a_session_ends_after_a_month_without_use(staff, monkeypatch):  # noqa: F811
    app, _ids = staff
    client, start = login(app), utc_now()
    for days, status in ((29, 200), (58, 200), (89, 302)):
        monkeypatch.setattr("app.models.security.utc_now", lambda days=days: start + timedelta(days=days))
        monkeypatch.setattr("app.services.authentication.utc_now", lambda days=days: start + timedelta(days=days))
        assert client.get("/").status_code == status, days


# ── Links ──

def link(page):
    return re.search(r'value="http://localhost(/entrar/[^"]+)"', page.text)[1]


def test_a_new_account_without_a_password_chooses_one_with_a_link_that_works_once(staff):  # noqa: F811
    app, ids = staff
    admin = login(app, "admin")
    assert admin.post("/admin/utilizadores/novo", data=account(name="Nova", email="nova@example.invalid")).location == "/admin/utilizadores/ligacoes"
    page = admin.get("/admin/utilizadores/ligacoes")
    path = link(page)
    assert "nova@example.invalid" in page.text and link(admin.get("/admin/utilizadores/ligacoes"))
    refused = app.test_client().post("/login", data={"email": "nova@example.invalid", "password": ""})
    assert refused.status_code == 200 and "inválidos" in refused.text

    client = app.test_client()
    assert "Nova" in client.get(path).text
    for new, again in (("short", "short"), (PASSWORD, "different-password-123")):
        assert client.post(path, data={"new_password": new, "confirm_password": again}).status_code == 400
    assert client.post(path, data={"new_password": PASSWORD, "confirm_password": PASSWORD}).location == "/login"
    assert client.get(path).status_code == client.post(path, data={"new_password": "x" * 12, "confirm_password": "x" * 12}).status_code == 410
    assert login(app, "nova").get("/").status_code == 200
    assert "Todas as pessoas já escolheram" in admin.get("/admin/utilizadores/ligacoes").text


def test_a_link_for_a_forgotten_password_keeps_the_old_one_until_it_is_used(staff):  # noqa: F811
    app, ids = staff
    admin, worker = login(app, "admin"), login(app)
    path = link(admin.post(f"/admin/utilizadores/{ids['worker']}/ligacao"))
    assert worker.get("/").status_code == 200 and login(app).get("/").status_code == 200
    # Too many wrong passwords first: the link also lets the person try again.
    guess = app.test_client()
    assert [guess.post("/login", data={"email": "worker@example.invalid", "password": "wrong"}).status_code for _ in range(11)][-1] == 429
    new = "a-new-synthetic-password"
    assert app.test_client().post(path, data={"new_password": new, "confirm_password": new}).status_code == 302
    assert worker.get("/").location == "/login?next=/"
    assert app.test_client().post("/login", data={"email": "worker@example.invalid", "password": new}).status_code == 302
    with app.app_context():
        assert [entry.action for entry in RecordChange.query.filter_by(kind="user", record_id=ids["worker"]).order_by(RecordChange.id)] == ["convidou", "alterou"]


def test_links_are_only_made_by_administrators_for_other_active_accounts(staff):  # noqa: F811
    app, ids = staff
    worker, admin = login(app), login(app, "admin")
    for path in ("/admin/utilizadores/ligacoes", "/admin/utilizadores/importar", "/admin/utilizadores/importar/modelo"):
        assert worker.get(path).status_code == 403
    assert worker.post(f"/admin/utilizadores/{ids['other']}/ligacao").status_code == 403
    assert admin.post(f"/admin/utilizadores/{ids['admin']}/ligacao").status_code == 409
    path = link(admin.post(f"/admin/utilizadores/{ids['other']}/ligacao"))
    admin.post(f"/admin/utilizadores/{ids['other']}", data=account(name="Other", email="other@example.invalid", active=""))
    assert app.test_client().get(path).status_code == 410
    assert admin.post(f"/admin/utilizadores/{ids['other']}/ligacao").status_code == 409


def test_addresses_with_a_secret_use_https_when_the_site_does(staff):  # noqa: F811
    """The tunnel in front of the app ends HTTPS, so the request itself arrives as HTTP."""
    app, ids = staff
    for secure, start in ((False, "http"), (True, "https")):
        app.config["SESSION_COOKIE_SECURE"] = secure
        with app.test_request_context("/", base_url="http://team.example.invalid"):
            assert full_url("auth.choose_password", token="x") == f"{start}://team.example.invalid/entrar/x"
            assert f'value="{start}://team.example.invalid/entrar/' in admin._links([db.session.get(User, ids["worker"])])


def test_an_old_or_changed_link_does_not_work(staff, monkeypatch):  # noqa: F811
    app, ids = staff
    with app.app_context():
        user = db.session.get(User, ids["worker"])
        good = authentication.link_token(user)
        foreign = URLSafeTimedSerializer("another-key", salt="choose-password").dumps([user.id, "x" * 32])
        other_use = URLSafeTimedSerializer(app.secret_key, salt="session").dumps([user.id, "x" * 32])
    client = app.test_client()
    assert client.get(f"/entrar/{good}").status_code == 200
    for bad in (good + "=", good[:-1] + ("A" if good[-1] != "A" else "B"), foreign, other_use, "nothing"):
        assert client.get(f"/entrar/{bad}").status_code == 410
    import time
    real = time.time()
    monkeypatch.setattr("itsdangerous.timed.time.time", lambda: real + 8 * 24 * 3600)
    assert client.get(f"/entrar/{good}").status_code == 410


def test_the_address_of_a_link_is_not_written_in_the_access_log(staff):  # noqa: F811
    app, ids = staff
    with app.app_context():
        secret = authentication.link_token(db.session.get(User, ids["worker"]))
    with app.test_client() as client:
        response = client.get(f"/entrar/{secret}")
        assert response.status_code == 200 and request.environ["RAW_URI"] == "/entrar/oculto"
    assert response.headers["Referrer-Policy"] in ("no-referrer", "same-origin", "strict-origin", "strict-origin-when-cross-origin") and "no-store" in response.headers["Cache-Control"]


def test_one_link_used_twice_at_once_sets_one_password(concurrent):  # noqa: F811
    app, ids = concurrent
    with app.app_context():
        path = "/entrar/" + authentication.link_token(db.session.get(User, ids["worker"]))
    clients = [app.test_client() for _ in range(3)]
    assert together([lambda client=client, new=f"synthetic-password-{n}": client.post(path, data={"new_password": new, "confirm_password": new}) for n, client in enumerate(clients)]) == [302, 410, 410]


def test_relinking_two_step_clears_previous_recovery_codes(staff, phone):  # noqa: F811
    from app.services import two_step
    app, ids = staff
    client = login(app)
    activate(client, phone)
    with app.app_context():
        assert two_step.codes_left(db.session.get(User, ids["worker"])) == two_step.RECOVERY_CODES
    assert client.post("/perfil/dois-passos", data={"action": "begin", "current_password": PASSWORD}).status_code == 302
    with app.app_context():
        assert two_step.codes_left(db.session.get(User, ids["worker"])) == 0
    # Administrator reset also clears a partial relink where salt exists before confirmation.
    assert login(app, "admin").post(f"/admin/utilizadores/{ids['worker']}/dois-passos").status_code == 302
    with app.app_context():
        user = db.session.get(User, ids["worker"])
        assert user.two_step_salt is None and user.two_step_since is None


def test_two_step_qr_uri_escapes_slashes_in_company_name(staff, monkeypatch):  # noqa: F811
    from app.services import settings, two_step

    app, ids = staff
    seen = []
    real_make = two_step.segno.make

    def capture(uri, *args, **kwargs):
        seen.append(uri)
        return real_make(uri, *args, **kwargs)

    monkeypatch.setattr(two_step.segno, "make", capture)
    with app.app_context():
        settings.put(settings.COMPANY, "BreastScreening / AI")
        user = db.session.get(User, ids["worker"])
        two_step.begin(user)
        db.session.commit()
        assert "<svg" in two_step.picture(user)
    assert len(seen) == 1
    assert seen[0].startswith("otpauth://totp/BreastScreening%20%2F%20AI:worker%40example.invalid?")
    assert "issuer=BreastScreening%20%2F%20AI" in seen[0]
