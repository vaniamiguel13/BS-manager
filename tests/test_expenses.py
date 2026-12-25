"""Claims, company costs, costs that repeat, travel, budgets and grants."""
import io
import re
import threading
from datetime import date, datetime

import pytest

from app import db
from app.models import AreaAccess, Budget, Expense, GrantDeadline, GrantLine, RecordChange, RecurringCost, TravelRate, User
from app.money import vat_added, vat_within

from conftest import add_project
from test_customers import PDF, add, version  # noqa: F401
from test_resilience import login, staff  # noqa: F401

FINANCE_PAGES = ("/despesas/empresa", "/despesas/empresa/exportar", "/financas/", "/financas/contabilista", "/financas/orcamentos", "/financas/recorrentes",
                 "/financas/deslocacoes", "/financas/financiamentos", "/financas/banco", "/faturas/", "/faturas/exportar")
FINANCE_FORMS = ("/despesas/empresa/nova", "/financas/orcamentos/novo", "/financas/recorrentes/nova", "/financas/deslocacoes/nova", "/financas/financiamentos/novo",
                 "/financas/banco/importar", "/faturas/nova")


@pytest.fixture
def money(staff, monkeypatch):  # noqa: F811
    """It is 10 March 2026. worker has no business access, finance manages money, viewer only sees it and seller only sees customers."""
    app, ids = staff
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 10, 12))
    with app.app_context():
        secret = db.session.get(User, ids["other"]).password_hash
        for name, area, level in (("finance", "financas", "editar"), ("viewer", "financas", "ver"), ("seller", "comercial", "ver")):
            user = User(name=name, email=f"{name}@example.invalid", password_hash=secret, areas=[AreaAccess(area=area, level=level)])
            db.session.add(user)
            db.session.flush()
            ids[name] = user.id
        db.session.commit()
    return app, ids


def claim_form(**values):
    return {"description": "Comboio", "supplier": "", "category": "deslocacoes", "project_id": "", "spent_on": "2026-03-09", "total": "12,30", "vat_rate": "23", "vat": "", **values}


def cost_form(**values):
    return {**claim_form(), "description": "Licença", "category": "software", "due_on": "", "paid_on": "", "grant_line_id": "", "eligible": "", **values}


def claim(client, **values):
    response = client.post("/despesas/nova", data=claim_form(**values))
    assert response.status_code == 302, response.text
    return int(response.location.split("/")[-1])


def cost(client, **values):
    response = client.post("/despesas/empresa/nova", data=cost_form(**values))
    assert response.status_code == 302, response.text
    return int(response.location.split("/")[-1])


def decide(app, client, expense_id, decision="aprovar", note="", **values):
    return client.post(f"/despesas/{expense_id}/decidir", data={"version": version(app, Expense, expense_id), "decision": decision, "note": note, **values})


def read(app, model, item_id, *names):
    with app.app_context():
        item = db.session.get(model, item_id)
        return tuple(getattr(item, name) for name in names)


# ── Amounts ──

@pytest.mark.parametrize("total,rate,vat", [(12300, 23, 2300), (1230, 23, 230), (100, 23, 19), (1, 23, 0), (10600, 6, 600), (999, 13, 115), (5000, 0, 0)])
def test_vat_inside_a_total_rounds_to_the_cent(total, rate, vat):
    assert vat_within(total, rate) == vat


@pytest.mark.parametrize("net,rate,vat", [(10000, 23, 2300), (2, 23, 0), (3, 23, 1), (50, 13, 7), (12345, 6, 741), (9999, 0, 0)])
def test_vat_added_to_an_amount_rounds_to_the_cent(net, rate, vat):
    assert vat_added(net, rate) == vat


# ── Access ──

def test_everyone_has_their_own_expenses_and_only_finance_sees_the_rest(money):
    app, _ids = money
    # Who may open the pages and who may open the forms.
    expected = {"admin": (200, 200), "finance": (200, 200), "viewer": (200, 403), "seller": (403, 403), "worker": (403, 403)}
    for name, (view, edit) in expected.items():
        client = login(app, name)
        assert {client.get(path).status_code for path in FINANCE_PAGES} == {view}, name
        assert {client.get(path).status_code for path in FINANCE_FORMS} == {edit}, name
        assert client.get("/despesas/").status_code == client.get("/despesas/nova").status_code == 200, name
        menu = client.get("/despesas/").text
        assert 'href="/despesas/"' in menu and ('href="/faturas/"' in menu) == (view == 200), name
    assert app.test_client().get("/despesas/").status_code == app.test_client().get("/financas/").status_code == 302


def test_a_claim_is_private_to_its_author_and_finance(money):
    app, _ids = money
    expense_id = claim(login(app), file=(io.BytesIO(PDF), "recibo.pdf"))
    for name, status in {"worker": 200, "finance": 200, "viewer": 200, "admin": 200, "seller": 403, "other": 403}.items():
        client = login(app, name)
        assert client.get(f"/despesas/{expense_id}").status_code == status, name
        assert client.get(f"/despesas/{expense_id}/documento").status_code == status, name
    posts = ("cancelar", "decidir", "pagamento", "classificar", "editar")
    stranger, viewer = login(app, "other"), login(app, "viewer")
    assert {client.post(f"/despesas/{expense_id}/{name}", data={"version": 1, "decision": "aprovar"}).status_code for name in posts for client in (stranger, viewer)} == {403}
    assert read(app, Expense, expense_id, "status") == ("pendente",)


def test_suggestions_do_not_reveal_the_work_of_others(money):
    app, ids = money
    with app.app_context():
        add_project("Projeto do worker", ids["worker"])
        add_project("Projeto secreto", ids["other"])
        ended = add_project("Outro secreto", ids["other"], status="concluido").id
        db.session.commit()
    finance = login(app, "finance")
    cost(finance, supplier="Fornecedor secreto", project_id=ended)
    assert login(app).post("/despesas/nova", data=claim_form(project_id=ended)).status_code == 400
    claim(login(app), supplier="Loja do worker")
    page = login(app).get("/despesas/nova").text
    assert "Projeto do worker" in page and "Loja do worker" in page and "secreto" not in page
    page = finance.get("/despesas/empresa/nova").text
    assert all(name in page for name in ("Projeto do worker", "Projeto secreto", "Outro secreto", "Fornecedor secreto", "Loja do worker"))


# ── Claims ──

def test_claim_from_request_to_repayment(money):
    app, ids = money
    worker, finance = login(app), login(app, "finance")
    expense_id = claim(worker, file=(io.BytesIO(PDF), "recibo.pdf"))
    assert read(app, Expense, expense_id, "kind", "status", "person_id", "total_cents", "vat_cents") == ("reembolso", "pendente", ids["worker"], 1230, 230)
    assert worker.post(f"/despesas/{expense_id}/editar", data=claim_form(total="24,60", version="1")).status_code == 302
    page = finance.get("/despesas/empresa").text
    assert "Pedidos por aprovar" in page and "Comboio" in page and "24,60" in page
    assert decide(app, finance, expense_id, "rejeitar").status_code == 302  # A reason is needed, so nothing changes.
    assert read(app, Expense, expense_id, "status") == ("pendente",)
    assert decide(app, finance, expense_id, note="Certo").status_code == 302
    assert read(app, Expense, expense_id, "status", "decision_note", "decided_by_id") == ("aprovada", "Certo", ids["finance"])
    assert worker.post(f"/despesas/{expense_id}/editar", data=claim_form(version="3")).status_code == 409
    assert worker.post(f"/despesas/{expense_id}/cancelar", data={"version": "3"}).status_code == 409
    assert "Por reembolsar" in worker.get("/despesas/").text
    current = version(app, Expense, expense_id)
    assert finance.post(f"/despesas/{expense_id}/pagamento", data={"version": current, "paid_on": "2026-03-11"}).status_code == 302
    assert read(app, Expense, expense_id, "paid_on") == (None,)  # Not in the future.
    assert finance.post(f"/despesas/{expense_id}/pagamento", data={"version": current, "paid_on": "2026-03-10"}).status_code == 302
    assert read(app, Expense, expense_id, "paid_on") == (date(2026, 3, 10),)
    page = worker.get(f"/despesas/{expense_id}").text
    assert "Aprovada por finance." in page and "Certo" in page and "Marcar como paga" not in page and "finance aprovou" in page
    assert "Pago em" in page and "Recebido em" not in page
    assert finance.post(f"/despesas/{expense_id}/pagamento", data={"version": version(app, Expense, expense_id)}).status_code == 302
    assert read(app, Expense, expense_id, "paid_on") == (None,)


def test_nobody_approves_their_own_claim(money):
    app, _ids = money
    for name in ("finance", "admin"):
        client = login(app, name)
        expense_id = claim(client)
        page = client.get(f"/despesas/{expense_id}").text
        assert "Ninguém aprova as próprias despesas." in page and "Decidir" not in page
        assert f"/despesas/{expense_id}/decidir" not in client.get("/despesas/empresa").text
        assert decide(app, client, expense_id).status_code == 403
        assert read(app, Expense, expense_id, "status") == ("pendente",)


def test_a_decision_on_an_old_version_is_refused(money):
    app, _ids = money
    worker, finance = login(app), login(app, "finance")
    expense_id = claim(worker)
    worker.post(f"/despesas/{expense_id}/editar", data=claim_form(total="999", version="1"))
    assert finance.post(f"/despesas/{expense_id}/decidir", data={"version": "1", "decision": "aprovar"}).status_code == 409
    stale = worker.post(f"/despesas/{expense_id}/editar", data=claim_form(total="5", version="1"))
    assert stale.status_code == 409 and "999,00" in stale.text  # What is stored is shown beside what was typed.
    assert decide(app, finance, expense_id, "talvez").status_code == 400
    assert decide(app, finance, expense_id).status_code == 302
    assert decide(app, finance, expense_id, "rejeitar", "Tarde").status_code == 409


@pytest.mark.parametrize("values,message", [
    ({"total": ""}, "Indique o valor."), ({"total": "0"}, "Indique um valor superior a zero."), ({"total": "abc"}, "Indique um valor como"),
    ({"vat_rate": "outra", "vat": "13"}, "O IVA não pode ser maior do que o total."), ({"vat_rate": "outra"}, "Indique o valor."),
    ({"vat_rate": "99"}, "Escolha uma opção da lista."), ({"category": ""}, "Escolha uma opção da lista."), ({"spent_on": "2026-03-11"}, "Indique uma data entre"),
    ({"description": " "}, "Preencha este campo."),
])
def test_claim_is_checked_and_what_was_typed_stays(money, values, message):
    app, _ids = money
    response = login(app).post("/despesas/nova", data=claim_form(supplier="Caminhos", **values))
    assert response.status_code == 400 and message in response.text and 'value="Caminhos"' in response.text
    with app.app_context():
        assert Expense.query.count() == 0


def test_own_vat_amount_and_file_type(money):
    app, _ids = money
    client = login(app)
    expense_id = claim(client, vat_rate="outra", vat="1,07")
    assert read(app, Expense, expense_id, "vat_rate", "vat_cents", "net_cents") == ("outra", 107, 1123)
    refused = client.post("/despesas/nova", data=claim_form(file=(io.BytesIO(b"MZ programa"), "recibo.pdf")))
    assert refused.status_code == 400 and "Só são aceites ficheiros PDF, PNG ou JPEG." in refused.text


def test_a_cancelled_claim_no_longer_counts(money):
    app, _ids = money
    client = login(app)
    expense_id = claim(client)
    assert client.post(f"/despesas/{expense_id}/cancelar", data={"version": "1"}).status_code == 302
    assert read(app, Expense, expense_id, "status") == ("cancelada",)
    assert "Comboio" not in login(app, "finance").get("/despesas/empresa").text
    assert "Comboio" in login(app, "finance").get("/despesas/empresa?estado=cancelada").text


def test_finance_sorts_a_claim_without_changing_the_request(money):
    app, _ids = money
    finance, expense_id = login(app, "finance"), claim(login(app))
    with app.app_context():
        project_id = add_project("Feira").id
        db.session.commit()
    response = finance.post(f"/despesas/{expense_id}/classificar", data={"version": "1", "category": "eventos", "project_id": project_id, "grant_line_id": "", "eligible": "", "total": "1"})
    assert response.status_code == 302
    assert read(app, Expense, expense_id, "category", "project_id", "total_cents", "status") == ("eventos", project_id, 1230, "pendente")
    assert "Projeto: — → Feira" in " ".join(re.sub("<[^>]+>", " ", finance.get(f"/despesas/{expense_id}").text.replace("passou a", "")).split())


# ── Travel ──

def test_travel_keeps_the_rate_of_its_day(money):
    app, _ids = money
    worker, finance = login(app), login(app, "finance")
    assert "+ Deslocação" not in worker.get("/despesas/").text
    assert "Ainda não há valores por quilómetro" in worker.get("/despesas/deslocacao").text
    assert finance.post("/financas/deslocacoes/nova", data={"name": "Carro", "unit": "km", "amount": "0,33"}).status_code == 302
    with app.app_context():
        rate_id = TravelRate.query.one().id
    form = {"description": "Porto", "project_id": "", "spent_on": "2026-03-10", "rate_id": rate_id, "units": "100,5"}
    expense_id = int(worker.post("/despesas/deslocacao", data=form).location.split("/")[-1])
    assert read(app, Expense, expense_id, "total_cents", "travel_units", "category", "vat_cents") == (3317, 10050, "deslocacoes", 0)  # 33,165 rounds up.
    assert "100,5 km × 0,33" in worker.get(f"/despesas/{expense_id}").text
    assert finance.post(f"/financas/deslocacoes/{rate_id}/editar", data={"name": "Carro", "unit": "km", "amount": "0,50", "version": "1"}).status_code == 302
    assert worker.post(f"/despesas/{expense_id}/deslocacao", data={**form, "units": "10", "version": "1"}).status_code == 302
    assert read(app, Expense, expense_id, "total_cents") == (330,)
    assert finance.post(f"/financas/deslocacoes/{rate_id}/arquivar", data={"version": "2"}).status_code == 302
    assert worker.post("/despesas/deslocacao", data=form).status_code == 400
    assert worker.get(f"/despesas/{expense_id}/editar").status_code == 404  # A trip has its own form.
    for units in ("", "0", "-5", "muitos"):
        assert worker.post(f"/despesas/{expense_id}/deslocacao", data={**form, "units": units, "version": "2"}).status_code == 400


# ── Company costs ──

def test_company_costs_have_a_date_to_pay_and_can_be_paid(money):
    app, ids = money
    client = login(app, "finance")
    late, paid = cost(client, due_on="2026-03-09"), cost(client, description="Portátil", paid_on="2026-03-01", spent_on="2026-03-01")
    assert read(app, Expense, late, "kind", "status", "person_id", "due_on") == ("empresa", "aprovada", ids["finance"], date(2026, 3, 9))
    lists = {state: client.get(f"/despesas/empresa?estado={state}").text for state in ("atraso", "paga", "porpagar")}
    assert "Licença" in lists["atraso"] and "Portátil" not in lists["atraso"] and "Portátil" in lists["paga"] and "Portátil" not in lists["porpagar"]
    assert client.post("/despesas/empresa/nova", data=cost_form(paid_on="2026-03-11")).status_code == 400
    assert client.post(f"/despesas/empresa/{paid}/editar", data=cost_form(description="Portátil novo", paid_on="2026-03-02", spent_on="2026-03-01", version="1")).status_code == 302
    assert read(app, Expense, paid, "paid_on", "description") == (date(2026, 3, 2), "Portátil novo")
    page = client.get("/despesas/empresa?categoria=software&de=2026-03-05&ate=2026-03-31").text
    assert "Licença" in page and "Portátil novo" not in page
    # Without either date it is to be paid on the day of the document, so it cannot be forgotten.
    assert read(app, Expense, cost(client), "due_on") == (date(2026, 3, 9),)
    # The form for company costs is not a way into somebody's claim.
    assert client.get(f"/despesas/empresa/{claim(login(app))}/editar").status_code == 404


def test_export_follows_the_filters_and_is_safe_in_a_spreadsheet(money):
    app, _ids = money
    client = login(app, "finance")
    cost(client, description="=1+1", supplier="Loja")
    cost(client, description="Outra", category="eventos")
    text = client.get("/despesas/empresa/exportar?categoria=software").data.decode("utf-8-sig")
    assert text.splitlines()[0].startswith("Data;Tipo;Descrição;Fornecedor") and "'=1+1;Loja" in text and "Outra" not in text and "12,30;2,30" in text


# ── Costs that repeat ──

def recurring_form(**values):
    return {"description": "Renda", "supplier": "Senhorio", "category": "instalacoes", "project_id": "", "interval": "mensal", "starts_on": "2026-02-28", "ends_on": "",
            "payment_days": "8", "total": "615", "vat_rate": "23", "vat": "", **values}


def repeated(app):
    with app.app_context():
        return [(item.spent_on.isoformat(), item.total_cents) for item in Expense.query.filter(Expense.recurring_id.is_not(None)).order_by(Expense.spent_on)]


def test_repeating_cost_appears_by_itself(money, monkeypatch):
    app, _ids = money
    client = login(app, "finance")
    assert client.post("/financas/recorrentes/nova", data=recurring_form(starts_on="2026-01-31")).status_code == 400  # Too long ago.
    assert client.post("/financas/recorrentes/nova", data=recurring_form()).status_code == 302
    assert repeated(app) == [("2026-02-28", 61500), ("2026-03-28", 61500)]
    client.get("/despesas/empresa")
    assert len(repeated(app)) == 2
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 5, 20, 12))
    client.get("/")
    assert [day for day, _cents in repeated(app)] == ["2026-02-28", "2026-03-28", "2026-04-28", "2026-05-28"]
    with app.app_context():
        cost_id, first = RecurringCost.query.one().id, Expense.query.order_by(Expense.spent_on).first()
        assert first.due_on == date(2026, 3, 8) and first.state(date(2026, 3, 9)) == "atraso"
        assert db.session.get(RecurringCost, cost_id).version == 1  # Filling is not a change, so open forms stay valid.


def test_changing_a_repeating_cost_keeps_what_is_due_or_paid(money):
    app, _ids = money
    client = login(app, "finance")
    client.post("/financas/recorrentes/nova", data=recurring_form(starts_on="2026-02-10", interval="mensal"))
    assert repeated(app) == [("2026-02-10", 61500), ("2026-03-10", 61500), ("2026-04-10", 61500)]
    with app.app_context():
        cost_id = RecurringCost.query.one().id
    assert client.post(f"/financas/recorrentes/{cost_id}/editar", data=recurring_form(starts_on="2026-02-10", total="700", version="1")).status_code == 302
    assert repeated(app) == [("2026-02-10", 61500), ("2026-03-10", 61500), ("2026-04-10", 70000)]
    assert client.post(f"/financas/recorrentes/{cost_id}/editar", data=recurring_form(starts_on="2026-02-10", total="700", ends_on="2026-03-31", version=version(app, RecurringCost, cost_id))).status_code == 302
    assert repeated(app) == [("2026-02-10", 61500), ("2026-03-10", 61500)]
    assert client.post(f"/financas/recorrentes/{cost_id}/editar", data=recurring_form(starts_on="2026-02-10", ends_on="2026-01-01", version=version(app, RecurringCost, cost_id))).status_code == 400


def test_a_cancelled_period_does_not_come_back(money):
    app, _ids = money
    client = login(app, "finance")
    client.post("/financas/recorrentes/nova", data=recurring_form())
    with app.app_context():
        expense_id, cost_id = Expense.query.order_by(Expense.spent_on.desc()).first().id, RecurringCost.query.one().id
    client.post(f"/despesas/{expense_id}/cancelar", data={"version": "1"})
    client.post(f"/financas/recorrentes/{cost_id}/editar", data=recurring_form(total="700", version="1"))
    assert read(app, Expense, expense_id, "status", "total_cents") == ("cancelada", 61500) and len(repeated(app)) == 2


def test_simultaneous_visits_add_each_repeating_cost_once(money, monkeypatch):
    app, _ids = money
    clients = [login(app, "finance"), login(app, "viewer"), login(app, "admin")]
    clients[0].post("/financas/recorrentes/nova", data=recurring_form())
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 6, 10, 12))
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    barrier, statuses = threading.Barrier(len(clients)), []

    def visit(client):
        barrier.wait()
        statuses.append(client.get("/despesas/empresa").status_code)

    threads = [threading.Thread(target=visit, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert statuses == [200, 200, 200]
    days = [day for day, _cents in repeated(app)]
    assert days == sorted(set(days)) and len(days) == 5


# ── Budgets ──

def test_budget_warns_near_the_limit_and_past_it(money):
    app, _ids = money
    client = login(app, "finance")
    form = {"scope": "categoria", "category": "software", "project_id": "", "first_on": "2026-01-01", "last_on": "2026-12-31", "amount": "100"}
    with app.app_context():
        project_id = add_project("Portal").id
        db.session.commit()
    assert client.post("/financas/orcamentos/novo", data=form).status_code == 302
    assert client.post("/financas/orcamentos/novo", data={**form, "scope": "projeto", "category": "", "project_id": project_id, "amount": "50"}).status_code == 302
    cost(client, total="79,99")
    assert "Orçamentos no limite" not in client.get("/financas/").text
    response = client.post("/despesas/empresa/nova", data=cost_form(total="5"), follow_redirects=True)
    assert "O orçamento de Software e serviços online está quase no limite: 84% usado." in response.text
    response = client.post("/despesas/empresa/nova", data=cost_form(total="60", project_id=project_id), follow_redirects=True)
    assert "O orçamento de Software e serviços online foi ultrapassado: 144% usado." in response.text and "O orçamento de Portal foi ultrapassado: 120% usado." in response.text
    # A claim only counts after it is approved, and until then it is shown apart.
    expense_id = claim(login(app), category="software", total="10")
    page = client.get("/financas/orcamentos").text
    assert "44,99\N{NO-BREAK SPACE}€ acima" in page and "10,00\N{NO-BREAK SPACE}€ por aprovar" in page
    decide(app, client, expense_id)
    assert "54,99\N{NO-BREAK SPACE}€ acima" in client.get("/financas/orcamentos").text
    # Other years do not count.
    cost(client, spent_on="2025-12-31", total="500")
    assert "54,99\N{NO-BREAK SPACE}€ acima" in client.get("/financas/orcamentos").text


def test_budget_form_is_checked(money):
    app, _ids = money
    client = login(app, "finance")
    form = {"scope": "categoria", "category": "software", "project_id": "", "first_on": "2026-01-01", "last_on": "2026-12-31", "amount": "100"}
    for wrong in ({"last_on": "2025-12-31"}, {"amount": "0"}, {"scope": "projeto"}, {"category": ""}, {"scope": "tudo"}):
        assert client.post("/financas/orcamentos/novo", data={**form, **wrong}).status_code == 400, wrong
    client.post("/financas/orcamentos/novo", data=form)
    with app.app_context():
        budget_id = Budget.query.one().id
    assert client.post(f"/financas/orcamentos/{budget_id}/editar", data={**form, "amount": "200", "version": "1"}).status_code == 302
    assert client.post(f"/financas/orcamentos/{budget_id}/editar", data={**form, "amount": "300", "version": "1"}).status_code == 409
    assert login(app, "viewer").post(f"/financas/orcamentos/{budget_id}/apagar", data={"version": "2"}).status_code == 403
    assert client.post(f"/financas/orcamentos/{budget_id}/apagar", data={"version": "2"}).status_code == 302
    with app.app_context():
        assert Budget.query.count() == 0 and RecordChange.query.filter_by(kind="budget", action="apagou").count() == 1


# ── Grants ──

def test_grant_counts_only_the_eligible_part(money):
    app, _ids = money
    client = login(app, "finance")
    grant = client.post("/financas/financiamentos/novo", data={"name": "Apoio", "funder": "Agência", "reference": "", "starts_on": "2026-01-01", "ends_on": "2026-12-31", "note": ""}).location
    assert client.post(f"{grant}/rubricas/nova", data={"name": "Equipamento", "amount": "100"}).status_code == 302
    assert client.post(f"{grant}/prazos/novo", data={"title": "Relatório", "due_on": "2026-03-20"}).status_code == 302
    with app.app_context():
        line_id, deadline_id = GrantLine.query.one().id, GrantDeadline.query.one().id
    cost(client, total="61,50", grant_line_id=line_id)  # The amount before VAT: 50.
    assert client.post("/despesas/empresa/nova", data=cost_form(grant_line_id=line_id, eligible="12,31")).status_code == 400
    expense_id = claim(login(app))
    assert client.post(f"/despesas/{expense_id}/classificar", data={"version": "1", "category": "outros", "project_id": "", "grant_line_id": line_id, "eligible": "12,17"}).status_code == 302
    page = client.get(grant).text
    assert "50,00\N{NO-BREAK SPACE}€ de 100,00\N{NO-BREAK SPACE}€" in page and "Comboio" in page
    decide(app, client, expense_id)
    for address in (grant, "/financas/financiamentos"):
        assert "62,17\N{NO-BREAK SPACE}€ de 100,00\N{NO-BREAK SPACE}€" in client.get(address).text, address
    assert "Relatório" in client.get("/").text and "Relatório" not in login(app).get("/").text
    assert client.post(f"/financas/prazos/{deadline_id}/concluir", data={"version": "1"}).status_code == 302
    assert "Relatório" not in client.get("/").text
    # An archived grant keeps its expenses and takes no more.
    grant_id = int(grant.split("/")[-1])
    assert client.post(f"/financas/financiamentos/{grant_id}/arquivar", data={"version": "1"}).status_code == 302
    assert client.get(f"{grant}/rubricas/nova").status_code == 409 and client.get(f"/financas/rubricas/{line_id}/editar").status_code == 409
    assert client.post("/despesas/empresa/nova", data=cost_form(grant_line_id=line_id)).status_code == 400
    assert client.post(f"/financas/prazos/{deadline_id}/concluir", data={"version": "2"}).status_code == 409
    assert client.get(grant).status_code == 200 and "Reativar" in client.get(grant).text


def test_losing_finance_access_hides_company_costs_created_before(money):
    app, ids = money
    client = login(app, "finance")
    own_claim = claim(client, description="Meu almoço", supplier="Tasca Própria")
    company_cost = cost(client, description="Fatura confidencial", supplier="Fornecedor Secreto", file=(io.BytesIO(PDF), "doc.pdf"))
    with app.app_context():
        AreaAccess.query.filter_by(user_id=ids["finance"]).delete()
        db.session.commit()
    assert client.get(f"/despesas/{company_cost}").status_code == 403
    assert client.get(f"/despesas/{company_cost}/documento").status_code == 403
    assert "Fatura confidencial" not in client.get("/pesquisar/?q=confidencial").text
    assert "Fornecedor Secreto" not in client.get("/despesas/nova").text
    assert client.get(f"/despesas/{own_claim}").status_code == 200
    assert "Meu almoço" in client.get("/pesquisar/?q=almoço").text


def test_replacing_an_expense_receipt_removes_the_previous_file(money):
    app, _ids = money
    client = login(app, "finance")
    claim_id = claim(client, file=(io.BytesIO(PDF), "a.pdf"))
    assert client.post(f"/despesas/{claim_id}/editar", data=claim_form(version="1", file=(io.BytesIO(PDF), "b.pdf"))).status_code == 302
    cost_id = cost(client, file=(io.BytesIO(PDF), "c.pdf"))
    assert client.post(f"/despesas/empresa/{cost_id}/editar", data=cost_form(version="1", file=(io.BytesIO(PDF), "d.pdf"))).status_code == 302
    with app.app_context():
        from app.models import StoredFile
        assert sorted(item.name for item in StoredFile.query) == ["b.pdf", "d.pdf"]


def test_the_database_refuses_impossible_expenses(money):
    app, ids = money
    good = {"kind": "empresa", "person_id": ids["finance"], "description": "X", "category": "software", "spent_on": date(2026, 3, 1), "total_cents": 100, "vat_rate": "23",
            "vat_cents": 19, "status": "aprovada"}
    from sqlalchemy.exc import IntegrityError
    for wrong in ({"vat_cents": 101}, {"total_cents": 0}, {"status": "pendente", "paid_on": date(2026, 3, 1)}, {"kind": "deslocacao"}, {"eligible_cents": 5}):
        with app.app_context(), pytest.raises(IntegrityError):
            db.session.add(Expense(**{**good, **wrong}))
            db.session.commit()
    assert add(app, Expense(**good))


def test_expense_csv_export_neutralises_formula_like_custom_category(money):
    from app.models.finance import ExpenseCategory

    app, _ids = money
    with app.app_context():
        db.session.add(ExpenseCategory(code="formula", name="=SUM(1,1)"))
        db.session.commit()
    client = login(app, "finance")
    cost(client, category="formula", description="Serviço")
    csv_body = client.get("/despesas/empresa/exportar").text
    assert "'=SUM(1,1)" in csv_body and ";=SUM(1,1);" not in csv_body


def test_travel_claim_rejects_total_above_maximum(money):
    app, _ids = money
    with app.app_context():
        rate = TravelRate(name="Voo charter", unit="dia", cents=50_000_000_00)
        db.session.add(rate)
        db.session.commit()
        rate_id = rate.id
    client = login(app)
    res = client.post("/despesas/deslocacao", data={"description": "Deslocação", "rate_id": rate_id, "units": "1000", "spent_on": "2026-03-10"})
    assert res.status_code == 400 and "O valor é demasiado alto." in res.text
    with app.app_context():
        assert Expense.query.count() == 0


def test_expense_pay_distinguishes_old_and_future_dates(money):
    app, _ids = money
    client = login(app, "finance")
    cost(client, description="Servidor", paid_on="")
    with app.app_context():
        item = Expense.query.one()
        item_id, version = item.id, item.version
    old = client.post(f"/despesas/{item_id}/pagamento", data={"version": str(version), "paid_on": "1990-01-01"}, follow_redirects=True)
    assert "Indique uma data válida." in old.text and "não pode ser no futuro" not in old.text
    future = client.post(f"/despesas/{item_id}/pagamento", data={"version": str(version), "paid_on": "2099-01-01"}, follow_redirects=True)
    assert "A data não pode ser no futuro." in future.text
    with app.app_context():
        assert db.session.get(Expense, item_id).paid_on is None


def test_daily_check_batches_recurring_costs_with_the_same_dates(money):
    from conftest import daily_check_statements
    from app.services import expenses

    app, _ids = money
    client = login(app, "finance")

    assert client.post("/financas/recorrentes/nova", data=recurring_form()).status_code == 302
    before = daily_check_statements(app, expenses.bring_up_to_date, date(2026, 3, 11))
    for number in range(4):
        assert client.post("/financas/recorrentes/nova", data=recurring_form(description=f"Renda {number}")).status_code == 302
    after = daily_check_statements(app, expenses.bring_up_to_date, date(2026, 3, 12))
    with app.app_context():
        assert {item.filled_until for item in RecurringCost.query} == {date(2026, 4, 12)}
        assert {item.version for item in RecurringCost.query} == {1}
        # Two April expenses already exist beyond the last fill, for example after a schedule edit.
        april = date(2026, 4, 28)
        first, second = RecurringCost.query.order_by(RecurringCost.id).limit(2)
        for cost, state in ((first, Expense.APPROVED), (second, Expense.CANCELLED)):
            db.session.add(Expense(kind=Expense.COMPANY, person_id=cost.created_by_id, recurring_id=cost.id, spent_on=april,
                                   description=cost.description, total_cents=10000, vat_rate="0", vat_cents=0,
                                   status=state, paid_on=april if state == Expense.APPROVED else None))
        db.session.commit()
        expenses.bring_up_to_date(april)
        rows = Expense.query.filter_by(spent_on=april).order_by(Expense.recurring_id).all()
        assert [row.total_cents for row in rows] == [10000, 10000, 61500, 61500, 61500]
        assert rows[0].paid_on == april and rows[1].status == Expense.CANCELLED
    assert len(after) == len(before) == 3
    assert after.count("UPDATE") == 1
