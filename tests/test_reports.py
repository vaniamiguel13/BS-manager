"""The weekly report, the history of every change and printing: administrators only, and numbers that match the records."""
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from app import db
from app.models import Expense, Invoice, Milestone, Opportunity, Organisation, Payment, Project, RecordChange, Task, TaskEntry, User
from app.services import trail, weekly

from test_hours import leave, work
from test_notices import told
from test_people import team  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_team_leads import ask

MONDAY = date(2026, 3, 2)  # It is Tuesday 10 March, so this is the last whole week.


def account(**values):
    return {"name": "Mate", "email": "mate@example.invalid", "active": "1", "vacation_days": "22", "color": "#3b82f6", "areas_present": "1", **values}


def row(page, name):
    """The numbers of one line of a table, as they are shown."""
    found = re.search(rf"<tr><td class=\"data-main\">(?:<a[^>]*>)?{re.escape(name)}(?:</a>)?</td>(.*?)</tr>", page, re.S)
    return [re.sub(r"<[^>]+>", "", cell).strip() for cell in re.findall(r"<td[^>]*>(.*?)</td>", found[1], re.S)]


# ── Access ──

@pytest.mark.parametrize("path", ("/gestao/semana", "/gestao/historico"))
def test_only_administrators_open_the_reports(team, path):  # noqa: F811
    app, _ids = team
    for name in ("worker", "other", "mate", "hr", "reader", "finance"):
        client = login(app, name)
        assert client.get(path).status_code == 403 and path not in client.get("/").text, name
    admin = login(app, "admin")
    assert admin.get(path).status_code == 200 and f'href="{path}"' in admin.get("/").text
    assert app.test_client().get(path).status_code == 302


# ── The week ──

def test_the_week_adds_only_what_happened_in_it(team):  # noqa: F811
    app, ids = team
    work(app, ids["mate"], date(2026, 2, 26), MONDAY, date(2026, 3, 8), date(2026, 3, 9))  # The week before, the first and last day, and the week after.
    leave(app, ids["other"], date(2026, 3, 3), date(2026, 3, 4), kind="baixa")
    leave(app, ids["other"], date(2026, 3, 11))
    with app.app_context():
        organisation = Organisation(name="Clínica", created_at=datetime(2026, 3, 2, 0, 0, tzinfo=timezone.utc))
        project = Project(name="Portal")
        db.session.add_all([organisation, project])
        db.session.flush()
        for on, cents in ((date(2026, 3, 1), 100000), (MONDAY, 20002), (date(2026, 3, 8), 3000), (date(2026, 3, 9), 400)):
            invoice = Invoice(number=f"F/{on}", organisation_id=organisation.id, issued_on=on, due_on=date(2026, 4, 30), net_cents=cents, vat_rate="0", vat_cents=0, total_cents=cents, paid_cents=cents)
            db.session.add_all([invoice, Expense(kind="empresa", description="Conta", category="software", spent_on=on, paid_on=on, total_cents=cents // 2, vat_rate="0", vat_cents=0, status="aprovada",
                                                 person_id=ids["admin"]), TaskEntry(title="X", project_id=project.id, user_id=ids["mate"], date=on, hours=cents / 100000)])
            db.session.flush()
            db.session.add(Payment(invoice_id=invoice.id, kind="recebido", paid_on=on, amount_cents=cents, created_by_id=ids["admin"]))
        db.session.add_all([Opportunity(organisation_id=organisation.id, title="Ganha", stage="ganho", value_cents=700000, closed_on=date(2026, 3, 8)),
                            Opportunity(organisation_id=organisation.id, title="Perdida", stage="perdido", lost_reason="preco", value_cents=5000, closed_on=date(2026, 3, 9)),
                            Task(title="Feita", created_by_id=ids["mate"], status="feito", done_at=datetime(2026, 3, 8, 23, 30, tzinfo=timezone.utc)), Task(title="Atrasada", created_by_id=ids["mate"], due_on=date(2026, 3, 1)),
                            Milestone(project_id=project.id, title="Entrega", due_on=date(2026, 3, 20)), Milestone(project_id=project.id, title="Longe", due_on=date(2026, 5, 20))])
        db.session.commit()
    page = login(app, "admin").get("/gestao/semana").text.replace("\N{NO-BREAK SPACE}", " ")
    assert "02/03 – 08/03/2026" in page
    assert row(page, "Mate") == ["16h00", "40h00", "-24h00"] and "8h00 na semana anterior" in page
    assert row(page, "Faturado") == ["230,02 €", "1 000,00 €"] and row(page, "Recebido") == ["230,02 €", "1 000,00 €"] and row(page, "Pago") == ["115,01 €", "500,00 €"] and row(page, "Diferença") == ["115,01 €", "500,00 €"]
    assert row(page, "Oportunidades ganhas") == ["1", "0"] and row(page, "Valor ganho") == ["7 000,00 €", "0,00 €"] and row(page, "Oportunidades perdidas") == ["0", "0"]
    assert row(page, "Novas organizações") == ["1", "0"] and row(page, "Tarefas concluídas") == ["1", "0"]
    # Away: names and dates, never the reason.
    assert "Other" in page and "03/03/2026 – 04/03/2026" in page and "Baixa" not in page and "11/03/2026" in page
    assert "Entrega" in page and "Longe" not in page


def test_weeks_are_whole_and_never_in_the_future(team):  # noqa: F811
    app, _ids = team
    client = login(app, "admin")
    assert "02/03 – 08/03/2026" in client.get("/gestao/semana?semana=2026-03-05").text
    current = client.get("/gestao/semana?semana=2026-03-10").text
    assert "Esta semana ainda não acabou." in current and "09/03 – 15/03/2026" in current and "Semana seguinte" not in current
    assert "09/03 – 15/03/2026" in client.get("/gestao/semana?semana=2030-01-01").text
    old = client.get("/gestao/semana?semana=2025-06-10").text
    assert "A tratar, em" not in old, "What waits today does not belong to an old week."
    assert client.get("/gestao/semana?semana=nada").status_code == 200 and client.get("/gestao/semana?semana=0001-01-02").status_code == 400


def test_the_week_with_the_change_of_hour_is_a_week(team):  # noqa: F811
    app, ids = team
    work(app, ids["mate"], date(2026, 3, 23), date(2026, 3, 29))
    with app.app_context():
        assert sum((item.worked for item in weekly._team(date(2026, 3, 23), date(2026, 3, 30))), timedelta()) == timedelta(hours=16)


def test_administrators_are_told_when_the_week_is_ready(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    page = admin.get("/notificacoes/").text
    assert "O relatório da semana de 02/03/2026 está pronto." in page and "/gestao/semana?semana=2026-03-02" in page
    admin.get("/gestao/semana?semana=2026-03-02")
    assert not any("relatório" in text for _kind, text in told(app, ids["admin"]))
    assert "O relatório da semana" not in login(app, "hr").get("/notificacoes/").text


# ── The history ──

def test_every_kind_of_change_is_listed_newest_first(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    leave_id = ask(app, ids, "mate", "baixa", reason="Consulta de cardiologia")
    admin.post(f"/ferias/{leave_id}/rever", data={"decision": "aprovar", "version": 1, "review_note": "As melhoras"})
    admin.post("/picagens/nova", data={"user_id": ids["mate"], "start": "2026-03-09T09:00", "end": "2026-03-09T17:00", "note": "", "reason": "Esqueceu-se"})
    login(app).post("/picagens/entrada")
    admin.post("/a-fazer/nova", data={"title": "Rever o guia", "status": "porfazer", "priority": "normal", "assignee_id": ids["mate"]})
    page = admin.get("/gestao/historico").text
    order = [page.index(text) for text in ("«Rever o guia»", "Motivo:</strong> Esqueceu-se" if "Motivo:</strong>" in page else "Motivo: Esqueceu-se", "Admin aprovou", "Mate pediu")]
    assert order == sorted(order)
    assert "Nota da decisão" in page and "As melhoras" in page and "cardiologia" not in page
    assert "Worker" not in page.split('class="plain change-page"')[1], "Clocking in is not a change."
    for area, inside, outside in (("picagens", "Esqueceu-se", "Rever o guia"), ("ausencias", "Mate pediu", "Esqueceu-se"), ("projetos", "Rever o guia", "Mate pediu"), ("financas", "Nenhuma alteração", "Rever o guia")):
        shown = admin.get(f"/gestao/historico?area={area}").text.split('class="filters list-filters"')[1].split("</main>")[0].split("</form>")[1]
        assert inside in shown and outside not in shown, area
    mine = admin.get(f"/gestao/historico?pessoa={ids['mate']}").text.split('class="plain change-page"')[1].split("</ol>")[0]
    assert "Mate pediu" in mine and "Admin" not in mine


def test_history_filters_by_local_day_and_pages(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        for at, title in ((datetime(2026, 6, 30, 22, 30, tzinfo=timezone.utc), "Antes"), (datetime(2026, 6, 30, 23, 30, tzinfo=timezone.utc), "Dentro"), (datetime(2026, 7, 1, 23, 30, tzinfo=timezone.utc), "Depois")):
            db.session.add(RecordChange(kind="plan", record_id=1, title=title, action="criou", changes={}, actor_id=ids["admin"], recorded_at=at))
        db.session.commit()
    admin = login(app, "admin")
    page = admin.get("/gestao/historico?de=2026-07-01&ate=2026-07-01").text
    assert "Dentro" in page and "Antes" not in page and "Depois" not in page
    with app.app_context():
        db.session.add_all(RecordChange(kind="plan", record_id=1, title=f"Linha {n}", action="criou", changes={}, actor_id=ids["admin"]) for n in range(60))
        db.session.commit()
    first, second = admin.get("/gestao/historico?area=comercial").text, admin.get("/gestao/historico?area=comercial&page=2").text
    assert first.count("Linha ") == 50 and second.count("Linha ") == 10 and "area=comercial" in first.split('class="pager"')[1]
    for query in ("area=nada", "pessoa=abc", "de=nada", "page=999", "endpoint=x", "_method=POST", "_scheme=x", "_external=1&_scheme=javascript"):
        response = admin.get(f"/gestao/historico?{query}")
        assert response.status_code == 200 and "javascript:" not in response.text, query
    assert admin.get("/gestao/historico?de=0001-01-01").status_code == 400


def test_query_parameters_reserved_by_url_for_never_fail_export_or_pager_links(team):  # noqa: F811
    app, _ids = team
    admin = login(app, "admin")
    with app.app_context():
        org = Organisation(name="Hospital A", name_key="hospital a")
        db.session.add(org)
        db.session.flush()
        db.session.add(Invoice(number="FT 2026/1", organisation_id=org.id, issued_on=date(2026, 3, 1), due_on=date(2026, 3, 31),
                               net_cents=10000, vat_rate="23", vat_cents=2300, total_cents=12300, paid_cents=0))
        db.session.commit()
    for path in ("/organizacoes/", "/faturas/", "/despesas/empresa"):
        for query in ("endpoint=x", "_method=POST", "_scheme=x", "_external=1&_scheme=javascript"):
            response = admin.get(f"{path}?{query}")
            assert response.status_code == 200 and "javascript:" not in response.text, f"{path}?{query}"


def test_the_history_still_opens_after_the_record_is_gone(team):  # noqa: F811
    app, ids = team
    with app.app_context():
        for kind in trail.PAGES:
            db.session.add(RecordChange(kind=kind, record_id=99999, title="Já não existe", action="apagou", changes={"title": ["a", "b"]}, actor_id=None))
        db.session.add(RecordChange(kind="contact", record_id=99999, title="", action="apagou", changes={"name": None}, actor_id=ids["admin"]))
        db.session.commit()
    page = login(app, "admin").get("/gestao/historico").text
    assert page.count("«Já não existe»") == len(trail.PAGES) and "/99999" not in page and "Sistema apagou" in page


def test_every_kind_of_record_belongs_to_one_group():
    from app import history
    listed = [kind for _name, kinds in trail.GROUPS.values() for kind in kinds]
    assert sorted(listed) == sorted(history.KINDS)


# ── Accounts ──

def test_changes_to_accounts_and_access_are_kept(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    form = account(area_financas="editar", vacation_days="25", password="another-synthetic-password")
    assert admin.post(f"/admin/utilizadores/{ids['mate']}", data=form).status_code == 302
    assert admin.post(f"/admin/utilizadores/{ids['mate']}", data={**form, "password": ""}).status_code == 302, "Saving without a change adds nothing."
    assert admin.post("/admin/utilizadores/novo", data=account(name="Nova Pessoa", email="nova@example.invalid", password="yet-another-password", is_admin="1")).status_code == 302
    with app.app_context():
        found = RecordChange.query.filter_by(kind="user").order_by(RecordChange.id).all()
        assert [(item.action, item.record_id, item.title) for item in found] == [("alterou", ids["mate"], ""), ("criou", User.query.filter_by(email="nova@example.invalid").one().id, "")]
        assert found[0].changes == {"password": None, "area_financas": [None, "editar"], "vacation_days": [22, 25]} and found[1].changes == {"is_admin": [None, True]}
    page = admin.get("/gestao/historico?area=contas").text
    assert "«Mate»" in page and "«Nova Pessoa»" in page and "Finanças:</span> —" in page and "Editar" in page and "password" not in page.split("change-page")[1].split("</ol>")[0]


def test_your_own_name_and_password_leave_a_trace_without_values(team):  # noqa: F811
    app, ids = team
    client = login(app, "mate")
    from test_resilience import PASSWORD
    client.post("/perfil", data={"action": "profile", "name": "Outro Nome", "color": "#112233"})
    client.post("/perfil", data={"action": "password", "current_password": PASSWORD, "new_password": "brand-new-password", "confirm_password": "brand-new-password"})
    with app.app_context():
        found = [item.changes for item in RecordChange.query.filter_by(kind="user", record_id=ids["mate"]).order_by(RecordChange.id)]
        assert found == [{"name": None, "color": ["#3b82f6", "#112233"]}, {"password": None}]
    page = login(app, "admin").get("/gestao/historico?area=contas").text
    assert "Palavra-passe:</span> alterado" in page and "brand-new" not in page and "Mate" not in page.split("change-page")[1].split("</ol>")[0]


def test_a_refused_change_to_an_account_leaves_no_trace(team):  # noqa: F811
    app, ids = team
    admin = login(app, "admin")
    assert admin.post(f"/admin/utilizadores/{ids['mate']}", data=account(email="worker@example.invalid", area_financas="ver")).status_code == 400
    with app.app_context():
        assert RecordChange.query.filter_by(kind="user").count() == 0


# ── Paper ──

@pytest.mark.parametrize("path", ("/gestao/semana", "/gestao/historico", "/financas/", "/financas/orcamentos", "/oportunidades/relatorio", "/subscricoes/receita", "/projetos/resultados", "/projetos/carga",
                                  "/picagens/saldo", "/picagens/equipa", "/picagens/folha", "/ferias/mapa"))
def test_reports_offer_printing_and_say_whose_they_are(team, path):  # noqa: F811
    app, _ids = team
    page = login(app, "admin").get(path)
    assert page.status_code == 200 and page.text.count("data-print hidden") == 1
    assert 'class="print-head"' in page.text or "print-title" in page.text or path in ("/picagens/folha", "/ferias/mapa")


def test_weekly_report_excludes_template_tasks_and_milestones(team):  # noqa: F811
    from app.models import Milestone, Project, Task
    app, ids = team
    with app.app_context():
        admin = db.session.get(User, ids["admin"])
        template = Project(name="Modelo Atrasado", status=Project.TEMPLATE, lead=admin, members=[admin])
        active = Project(name="Projeto Ativo", status=Project.ACTIVE, lead=admin, members=[admin])
        db.session.add_all([template, active])
        db.session.flush()
        db.session.add_all([
            Task(project_id=template.id, title="Passo antigo", due_on=date(2026, 3, 1), created_by_id=admin.id, created_at=datetime(2026, 3, 9, 10, tzinfo=timezone.utc)),
            Task(project_id=template.id, title="Passo feito", status=Task.DONE, done_at=datetime(2026, 3, 9, 11, tzinfo=timezone.utc), created_by_id=admin.id, created_at=datetime(2026, 3, 9, 10, tzinfo=timezone.utc)),
            Task(project_id=active.id, title="Tarefa em atraso", due_on=date(2026, 3, 1), created_by_id=admin.id, created_at=datetime(2026, 3, 9, 10, tzinfo=timezone.utc)),
            Milestone(project_id=template.id, title="Marco modelo", due_on=date(2026, 3, 10), done_on=date(2026, 3, 9)),
            Milestone(project_id=active.id, title="Marco real", due_on=date(2026, 3, 10), done_on=date(2026, 3, 9)),
        ])
        db.session.commit()
        report = weekly.report(date(2026, 3, 9), admin, date(2026, 3, 10))
        assert report.now.late_tasks == 1
        work = {name: now for name, _unit, now, _before in report.work}
        assert work["Tarefas criadas"] == 1
        assert work["Tarefas concluídas"] == 0
        assert work["Marcos cumpridos"] == 1


def test_weekly_report_does_not_reload_subscriptions_after_bringing_charges_up_to_date(team):  # noqa: F811
    from sqlalchemy import event as sa_event
    from app.models import Charge, Organisation, Plan, Subscription, SubscriptionChange

    app, ids = team

    def measure(count):
        with app.app_context():
            db.session.query(Charge).delete()
            db.session.query(SubscriptionChange).delete()
            db.session.query(Subscription).delete()
            db.session.query(Plan).delete()
            db.session.query(Organisation).delete()
            plan = Plan(name="Base", monthly_cents=10000)
            db.session.add(plan)
            db.session.flush()
            for index in range(count):
                org = Organisation(name=f"Clinica Semanal {index}", kind="cliente")
                db.session.add(org)
                db.session.flush()
                # One behind subscription triggers bring_up_to_date()'s commit; the rest are already current.
                sub = Subscription(organisation_id=org.id, term_months=12, notice_days=30, payment_days=30,
                                   charged_until=date(2026, 2, 1) if index == 0 else date(2026, 5, 1))
                sub.changes.append(SubscriptionChange(action=SubscriptionChange.START, effective_on=date(2026, 2, 1), plan=plan, interval="mensal", quantity=1, unit_cents=10000, amount_cents=10000))
                db.session.add(sub)
            db.session.commit()
            admin = db.session.get(User, ids["admin"])
            queries = []
            listener = lambda *args: queries.append(args[2])  # noqa: E731
            sa_event.listen(db.engine, "before_cursor_execute", listener)
            try:
                report = weekly.report(date(2026, 3, 9), admin, date(2026, 3, 10))
            finally:
                sa_event.remove(db.engine, "before_cursor_execute", listener)
            assert report.now.yearly == count * 120000
            return sum("FROM subscription " in sql or "FROM subscription_change " in sql for sql in queries)

    assert measure(2) == measure(6)
