"""The company's settings, the categories of expenses and what the app says about its backups."""
import re
from datetime import timedelta

from app import db
from app.attendance_time import utc_now
from app.models import BackupRun, ExpenseCategory, RecordChange, User
from app.services import settings

from test_expenses import claim, claim_form, cost, read
from test_projects import work  # noqa: F401
from test_notices import told
from test_people import team  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_todo import concurrent, together  # noqa: F401

PAGE = "/gestao/definicoes"


def fields(page):
    """What a form would send if nothing were changed."""
    form = page.split('<form method="post" class="card', 1)[1].split("</form>")[0]
    values = dict(re.findall(r'<input[^>]*? name="([^"]+)"[^>]*? value="([^"]*)"', form))
    for name, options in re.findall(r'<select[^>]*? name="([^"]+)".*?>(.*?)</select>', form, re.S):
        chosen = re.search(r'<option value="([^"]*)"[^>]* selected', options)
        values[name] = chosen[1] if chosen else ""
    return values


def settings_form(client, **values):
    page = client.get(PAGE).text
    found = fields(page)
    assert {"company_name", "accounts_vacation_days", "accounts_daily_minutes", "leave_away_limit", "finance_vat_rate", "security_two_step", "people_retention_years"} <= set(found)
    return found | values


def chosen(app, name):
    with app.app_context():
        return settings.get(name)


# ── Settings ──

def test_only_administrators_open_the_settings(team):  # noqa: F811
    app, _ids = team
    for name in ("worker", "hr", "finance"):
        client = login(app, name)
        assert client.get(PAGE).status_code == client.post(PAGE).status_code == client.get("/gestao/dados-pessoais").status_code == 403
    assert login(app, "admin").get(PAGE).status_code == 200


def test_new_forms_start_with_the_chosen_values(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    assert admin.post(PAGE, data=settings_form(admin, company_name="Empresa Sintética", accounts_vacation_days="25", accounts_daily_minutes="7:30", finance_vat_rate="6", finance_invoice_days="45",
                                               subscriptions_term_months="24", subscriptions_notice_days="60", subscriptions_payment_days="15", leave_away_limit="")).status_code == 302
    page = admin.get("/admin/utilizadores/novo").text
    assert re.search(r'name="vacation_days"[^>]*value="25"', page) and re.search(r'name="daily_hours"[^>]*value="7:30"', page)
    assert "Empresa Sintética" in admin.get("/gestao/semana").text
    finance = login(app, "finance")
    assert re.search(r'<option value="6" selected', finance.get("/despesas/nova").text)
    assert 'value="2026-04-24"' in finance.get("/faturas/nova").text  # 45 days after 10 March.
    contract = finance.get("/subscricoes/nova").text
    assert all(re.search(rf'name="{name}"[^>]*value="{value}"', contract) for name, value in (("term_months", 24), ("notice_days", 60), ("payment_days", 15)))
    # Whoever already has an account keeps their days.
    assert read(app, User, ids["worker"], "vacation_days", "daily_minutes") == (22, 480)
    with app.app_context():
        entry, = RecordChange.query.filter(RecordChange.kind == "setting", RecordChange.changes.isnot(None)).filter(RecordChange.title == "").all()[-1:]
        assert entry.actor_id == ids["admin"]
    history = admin.get("/gestao/historico?grupo=contas").text
    assert "Taxa de IVA habitual" in history and "7h30" in history


def test_unusable_values_are_explained_and_nothing_is_saved(team):  # noqa: F811
    app, _ids = team
    admin = login(app, "admin")
    good = settings_form(admin)
    for name, values in {"company_name": ("", "x" * 121), "accounts_vacation_days": ("", "-1", "367", "x"), "accounts_daily_minutes": ("", "0", "25", "x"), "leave_away_limit": ("0", "501", "x"), "finance_vat_rate": ("", "99"),
                         "finance_invoice_days": ("366", ""), "subscriptions_term_months": ("0", "121"), "security_two_step": ("other",), "people_retention_years": ("0", "51", "")}.items():
        for value in values:
            page = admin.post(PAGE, data={**good, "company_name": "Outra", name: value})
            assert page.status_code == 400 and 'aria-invalid="true"' in page.text, (name, value)
    assert chosen(app, settings.COMPANY) != "Outra"


def test_settings_changed_meanwhile_are_not_overwritten(team):  # noqa: F811
    app, _ids = team
    one, two = login(app, "admin"), login(app, "admin")
    first, second = settings_form(one, finance_invoice_days="10"), settings_form(two, finance_invoice_days="20")
    assert one.post(PAGE, data=first).status_code == 302
    assert two.post(PAGE, data=second).status_code == 409 and chosen(app, settings.INVOICE_DAYS) == 10


def test_settings_saved_at_once_keep_one_whole_set(concurrent):  # noqa: F811
    app, _ids = concurrent
    clients = [login(app, "admin") for _ in range(4)]
    calls = [lambda client=client, form=settings_form(client, finance_invoice_days=str(n), subscriptions_payment_days=str(n)): client.post(PAGE, data=form) for n, client in enumerate(clients, start=10)]
    assert together(calls) == [302, 409, 409, 409]
    assert chosen(app, settings.INVOICE_DAYS) == chosen(app, settings.PAYMENT_DAYS)


# ── Categories ──

def category(app, code):
    with app.app_context():
        item = ExpenseCategory.query.filter_by(code=code).one()
        return item.id, item.version


def test_finance_names_adds_and_archives_categories(team):  # noqa: F811
    app, ids = team
    finance, worker = login(app, "finance"), login(app)
    expense = claim(worker, category="refeicoes")
    number, seen = category(app, "refeicoes")
    assert finance.post(f"/financas/categorias/{number}/editar", data={"version": seen, "name": "  Alimentação   da equipa "}).status_code == 302
    assert "Alimentação da equipa" in worker.get(f"/despesas/{expense}").text and "Alimentação da equipa" in worker.get("/despesas/nova").text
    assert finance.post("/financas/categorias/nova", data={"name": "Ensaios clínicos"}).status_code == 302
    with app.app_context():
        code = ExpenseCategory.query.filter_by(name="Ensaios clínicos").one().code
    assert re.fullmatch(r"[0-9a-f]{16}", code)
    claim(worker, category=code)

    number, seen = category(app, "refeicoes")
    assert finance.post(f"/financas/categorias/{number}/arquivar", data={"version": seen}).status_code == 302
    assert "Alimentação" not in worker.get("/despesas/nova").text
    assert worker.post("/despesas/nova", data=claim_form(category="refeicoes")).status_code == 400
    # A record that already has it keeps it.
    assert "Alimentação da equipa" in worker.get(f"/despesas/{expense}").text and re.search(r'<option value="refeicoes" selected', worker.get(f"/despesas/{expense}/editar").text)
    assert finance.post(f"/financas/categorias/{number}/arquivar", data={"version": seen}).status_code == 409  # From a page opened before.
    assert finance.post(f"/financas/categorias/{number}/arquivar", data={"version": seen + 1}).status_code == 302
    assert "Alimentação" in worker.get("/despesas/nova").text
    history = login(app, "admin").get("/gestao/historico?grupo=financas").text
    assert "Categoria de despesa" in history and "Alimentação da equipa" in history


def test_categories_need_a_name_of_their_own_and_edit_access(team):  # noqa: F811
    app, _ids = team
    finance = login(app, "finance")
    with app.app_context():
        from app.models import AreaAccess
        user = User(name="Viewer", email="viewer@example.invalid", password_hash=User.query.first().password_hash, areas=[AreaAccess(area="financas", level="ver")])
        db.session.add(user)
        db.session.commit()
    viewer, worker = login(app, "viewer"), login(app)
    assert viewer.get("/financas/categorias").status_code == 200 and "Arquivar" not in viewer.get("/financas/categorias").text and worker.get("/financas/categorias").status_code == 403
    for client in (viewer, worker):
        assert [client.post(path).status_code for path in ("/financas/categorias/nova", "/financas/categorias/1/editar", "/financas/categorias/1/arquivar")] == [403] * 3
    for name in ("", "  ", "x" * 61, "REFEIÇÕES", "refeicoes"):
        assert finance.post("/financas/categorias/nova", data={"name": name}).status_code == 400, name
    assert finance.get("/financas/categorias/999/editar").status_code == 404


def test_a_name_saved_unchanged_keeps_its_translation(team):  # noqa: F811
    app, _ids = team
    finance = login(app, "finance")
    finance.set_cookie("bs_language", "en")
    number, seen = category(app, "refeicoes")
    page = finance.get(f"/financas/categorias/{number}/editar").text
    name = re.search(r'name="name"[^>]*value="([^"]+)"', page)[1]
    assert name == "Meals" and finance.post(f"/financas/categorias/{number}/editar", data={"version": seen, "name": name}).status_code == 302
    assert category(app, "refeicoes") == (number, seen)


def test_budgets_company_costs_and_exports_use_the_new_names(team):  # noqa: F811
    app, _ids = team
    finance = login(app, "finance")
    finance.post("/financas/categorias/nova", data={"name": "Ensaios"})
    with app.app_context():
        code = ExpenseCategory.query.filter_by(name="Ensaios").one().code
    assert finance.post("/financas/orcamentos/novo", data={"scope": "categoria", "category": code, "amount": "1000", "first_on": "2026-01-01", "last_on": "2026-12-31"}).status_code == 302
    cost(finance, category=code, total="123,00")
    assert "Ensaios" in finance.get("/financas/orcamentos").text and "Ensaios" in finance.get("/despesas/empresa/exportar?mes=2026-03").text
    assert "Ensaios" in finance.get(f"/despesas/empresa?categoria={code}").text


def test_the_same_category_added_twice_at_once_exists_once(concurrent):  # noqa: F811
    app, _ids = concurrent
    clients = [login(app, "finance") for _ in range(4)]
    assert together([lambda client=client: client.post("/financas/categorias/nova", data={"name": "Ensaios"}) for client in clients]) == [302, 400, 400, 400]


# ── Backups ──

def backup(app, hours, ok=True, copied=True):
    with app.app_context():
        db.session.add(BackupRun(finished_at=utc_now() - timedelta(hours=hours), ok=ok, copied=copied and ok, size=5_000_000 if ok else None))
        db.session.commit()


def about_backups(app, user_id):
    return [text for _kind, text in told(app, user_id) if "cópia" in text]


def test_administrators_see_and_are_told_when_backups_need_attention(staff, monkeypatch):  # noqa: F811
    app, ids = staff
    days = iter(range(1, 20))

    def look():
        """The page and the notices of the next day someone opens the app."""
        from datetime import date
        monkeypatch.setattr("app.routes.notices.today", lambda day=date(2026, 3, next(days)): day)
        for name in ("admin", "worker"):
            login(app, name).get("/")
        assert not told(app, ids["worker"])
        notices = about_backups(app, ids["admin"])
        return login(app, "admin").get(PAGE).text, notices  # Opening the page also marks the notice as read.

    page, notices = look()
    assert "Ainda não há nenhuma cópia automática" in page and not notices  # Not every installation has them.
    backup(app, 1)
    page, notices = look()
    assert "Última cópia completa" in page and "também uma cópia no segundo local" in page and not notices
    backup(app, 0, copied=False)
    page, notices = look()
    assert "só existe no servidor" in page and notices == ["A cópia de segurança precisa de atenção."]
    backup(app, 0)
    page, notices = look()
    assert "só existe no servidor" not in page and not notices  # Settled by itself.
    backup(app, 0, ok=False)
    page, notices = look()
    assert "A última tentativa falhou" in page and "Última cópia completa" in page and notices


def test_a_backup_that_stopped_running_is_noticed(staff):  # noqa: F811
    app, ids = staff
    backup(app, 37)
    admin = login(app, "admin")
    admin.get("/")
    assert about_backups(app, ids["admin"]) and "Passou mais de um dia e meio" in admin.get(PAGE).text


def test_requiring_two_step_without_own_two_step_is_translated_in_english(staff):  # noqa: F811
    app, _ids = staff
    admin = login(app, "admin")
    admin.set_cookie("bs_language", "en")
    response = admin.post(PAGE, data=settings_form(admin, security_two_step=settings.ADMINISTRATORS))
    assert response.status_code == 400
    assert "First, turn on two-step sign-in in your profile." in response.text
    assert "Ative primeiro os dois passos" not in response.text


def test_retention_notice_settles_on_left_on_update_and_retention_increase(staff):  # noqa: F811
    from datetime import date
    from app.models import Notification, User

    app, ids = staff
    admin = login(app, "admin")
    with app.app_context():
        u1 = User(name="Saiu Um", email="u1@example.invalid", password_hash="x", active=False, left_on=date(2020, 1, 1))
        u2 = User(name="Saiu Dois", email="u2@example.invalid", password_hash="x", active=False, left_on=date(2020, 1, 1))
        db.session.add_all([u1, u2])
        db.session.commit()
        u1_id, u2_id = u1.id, u2.id
    assert admin.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"retention:{u1_id}", read_at=None).count() == 1
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"retention:{u2_id}", read_at=None).count() == 1
    assert admin.post(f"/admin/utilizadores/{u1_id}", data={
        "name": "Saiu Um", "email": "u1@example.invalid", "vacation_days": "22", "left_on": "2025-01-01",
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"retention:{u1_id}", read_at=None).count() == 0
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"retention:{u2_id}", read_at=None).count() == 1
    assert admin.post(PAGE, data=settings_form(admin, people_retention_years="10")).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"retention:{u2_id}", read_at=None).count() == 0


def test_create_admin_uses_company_defaults_only_for_a_new_account(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    assert admin.post(PAGE, data=settings_form(admin, accounts_vacation_days="25", accounts_daily_minutes="7:30")).status_code == 302
    runner = app.test_cli_runner()
    for email in ("new-admin@example.invalid", "mate@example.invalid"):
        result = runner.invoke(args=["create-admin", "--name", "Teste", "--email", email, "--password", "synthetic-password-123"])
        assert result.exit_code == 0, result.output
    with app.app_context():
        created = User.query.filter_by(email="new-admin@example.invalid").one()
        promoted = db.session.get(User, ids["mate"])
        assert created.is_admin and promoted.is_admin
        assert (promoted.vacation_days, promoted.daily_minutes) == (22, 480)
        assert (created.vacation_days, created.daily_minutes) == (25, 450)
