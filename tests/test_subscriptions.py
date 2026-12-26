"""Plans, agreements over time, renewals, expected payments and recurring revenue."""
import re
import threading
from datetime import date, datetime, timedelta

import pytest

from app import db
from app.models import AreaAccess, Charge, Organisation, Plan, RecordChange, Subscription, SubscriptionChange, User
from app.money import monthly_cents
from app.services import subscriptions
from app.services.subscriptions import add_months, period_amount

from test_customers import add, create, sales, version  # noqa: F401
from test_resilience import login, staff  # noqa: F401

DAY = date(2026, 3, 10)


@pytest.fixture
def shop(sales, monkeypatch):  # noqa: F811
    """It is 10 March 2026 and there is one plan and one possible customer."""
    app, ids = sales
    monkeypatch.setattr("app.utils.now", lambda: datetime(2026, 3, 10, 12))
    plan_id, = add(app, Plan(name="Base", monthly_cents=10000, yearly_cents=100000))
    return app, ids, plan_id, create(login(app))


def travel(monkeypatch, day):
    monkeypatch.setattr("app.utils.now", lambda: datetime(day.year, day.month, day.day, 12))


def terms(plan_id, **values):
    return {"plan_id": plan_id, "interval": "mensal", "quantity": "1", "unit": "", "discount": "", **values}


def new_form(plan_id, organisation_id, **values):
    return {**terms(plan_id), "organisation_id": organisation_id, "starts_on": "2026-03-10", "trial_ends_on": "", "term_months": "12",
            "notice_days": "30", "payment_days": "30", "charges_from": "", "note": "", **values}


def subscribe(client, plan_id, organisation_id, **values):
    response = client.post("/subscricoes/nova", data=new_form(plan_id, organisation_id, **values))
    assert response.status_code == 302, response.text
    return int(response.location.split("/")[-1])


def step(app, client, subscription_id, name, **values):
    return client.post(f"/subscricoes/{subscription_id}/{name}", data={"version": version(app, Subscription, subscription_id), "reason": "Porque sim", **values})


def charges(app, subscription_id):
    """(first day, amount, paid) of every payment, oldest first."""
    with app.app_context():
        return [(item.period_start.isoformat(), item.amount_cents, item.paid_on is not None)
                for item in Charge.query.filter_by(subscription_id=subscription_id).order_by(Charge.period_start)]


def agreed(app, subscription_id):
    with app.app_context():
        return [(item.action, item.effective_on.isoformat(), item.amount_cents) for item in db.session.get(Subscription, subscription_id).changes]


# ── Dates and amounts ──

def test_periods_keep_the_day_of_the_month():
    days = [date(2026, 1, 31)]
    for _ in range(4):
        days.append(add_months(days[-1], 1, 31))
    assert [day.isoformat() for day in days] == ["2026-01-31", "2026-02-28", "2026-03-31", "2026-04-30", "2026-05-31"]
    assert add_months(date(2024, 2, 29), 12, 29) == date(2025, 2, 28) and add_months(date(2026, 11, 15), 3, 15) == date(2027, 2, 15)


@pytest.mark.parametrize("quantity,unit,points,amount", [(3, 1000, 0, 3000), (1, 999, 5000, 500), (1, 101, 5000, 51), (3, 3333, 750, 9249), (2, 5000, 10000, 0)])
def test_discounts_round_to_the_cent(quantity, unit, points, amount):
    assert period_amount(quantity, unit, points) == amount


# ── Access ──

PAGES = ("/subscricoes/", "/subscricoes/{id}", "/subscricoes/planos", "/subscricoes/pagamentos", "/subscricoes/pagamentos/exportar", "/subscricoes/receita")
EDIT_PAGES = ("/subscricoes/nova", "/subscricoes/{id}/editar", "/subscricoes/{id}/alterar", "/subscricoes/{id}/cancelar", "/subscricoes/planos/novo")


def test_pages_follow_commercial_and_finance_access(shop):
    app, ids, plan_id, organisation_id = shop
    subscription_id = subscribe(login(app), plan_id, organisation_id)
    with app.app_context():
        secret = db.session.get(User, ids["other"]).password_hash
        for name, area, level in (("viewer", "financas", "ver"), ("finance", "financas", "editar"), ("staff", "pessoas", "editar")):
            db.session.add(User(name=name, email=f"{name}@example.invalid", password_hash=secret, areas=[AreaAccess(area=area, level=level)]))
        db.session.commit()
        charge_id = Charge.query.first().id
    # Who may open the pages, change agreements, and record payments.
    expected = {"admin": (200, 200, 200), "worker": (200, 200, 200), "other": (200, 403, 403), "viewer": (200, 403, 403),
                "finance": (200, 403, 200), "staff": (403, 403, 403)}
    for name, (view, edit, pay) in expected.items():
        client = login(app, name)
        assert {client.get(path.format(id=subscription_id)).status_code for path in PAGES} == {view}, name
        assert {client.get(path.format(id=subscription_id)).status_code for path in EDIT_PAGES} == {edit}, name
        assert client.get(f"/subscricoes/pagamentos/{charge_id}/editar").status_code == pay, name
        page = client.get(f"/subscricoes/{subscription_id}").text
        assert ("Recebido hoje" in page) == (pay == 200) and ("/alterar" in page) == (edit == 200), name
        assert (f'href="/organizacoes/{organisation_id}"' in page) == (name in ("admin", "worker", "other")), name
    refused = login(app, "finance")
    posts = ("/subscricoes/nova", f"/subscricoes/{subscription_id}/editar", f"/subscricoes/{subscription_id}/cancelar", f"/subscricoes/{subscription_id}/desfazer",
             f"/subscricoes/{subscription_id}/apagar", f"/subscricoes/{subscription_id}/renovacao", "/subscricoes/planos/novo", f"/subscricoes/planos/{plan_id}/arquivar")
    assert {refused.post(path, data={"version": "1"}).status_code for path in posts} == {403}
    assert login(app, "other").post(f"/subscricoes/pagamentos/{charge_id}/recebido", data={"version": "1"}).status_code == 403
    assert refused.post(f"/subscricoes/pagamentos/{charge_id}/recebido", data={"version": "1"}).status_code == 302
    assert app.test_client().get("/subscricoes/").status_code == 302


# ── Plans ──

def test_plan_needs_a_name_and_a_price(shop):
    app, *_ = shop
    client = login(app)
    prices = {"monthly": "", "quarterly": "", "yearly": ""}
    assert "Indique pelo menos um preço." in client.post("/subscricoes/planos/novo", data={"name": "Novo", "description": "", **prices}).text
    assert client.post("/subscricoes/planos/novo", data={"name": "", "description": "", **prices, "monthly": "5"}).status_code == 400
    assert client.post("/subscricoes/planos/novo", data={"name": "Novo", "description": "", **prices, "quarterly": "99,90"}).status_code == 302
    with app.app_context():
        assert Plan.query.filter_by(name="Novo").one().prices == {"trimestral": 9990}


def test_a_new_plan_price_never_changes_existing_agreements(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id)
    form = {"name": "Base", "description": "", "monthly": "250", "quarterly": "", "yearly": "", "version": "1"}
    assert client.post(f"/subscricoes/planos/{plan_id}/editar", data=form).status_code == 302
    assert client.post(f"/subscricoes/planos/{plan_id}/editar", data=form).status_code == 409  # Opened before that change.
    assert charges(app, subscription_id)[0][1] == 10000
    # Changing only the quantity keeps the agreed price, even with the plan's new price.
    assert step(app, client, subscription_id, "alterar", effective_on="2026-04-10", **terms(plan_id, quantity="2")).status_code == 302
    assert charges(app, subscription_id) == [("2026-03-10", 10000, False), ("2026-04-10", 20000, False)]
    # Going to yearly billing uses the plan's price, and there is none now.
    response = step(app, client, subscription_id, "alterar", effective_on="2026-05-10", **terms(plan_id, interval="anual"))
    assert response.status_code == 400 and "Este plano não tem preço para esta periodicidade" in response.text


def test_archived_plan_is_not_offered_again(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id)
    assert client.post(f"/subscricoes/planos/{plan_id}/arquivar", data={"version": "1"}).status_code == 302
    assert "Base ·" not in client.get("/subscricoes/nova").text
    assert client.post("/subscricoes/nova", data=new_form(plan_id, organisation_id)).status_code == 400
    # The customer who has it can still change quantity.
    assert step(app, client, subscription_id, "alterar", effective_on="2026-04-10", **terms(plan_id, quantity="2")).status_code == 302


# ── Starting ──

def test_subscription_is_checked_and_what_was_typed_stays(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    for change, message in (({"plan_id": "99"}, "Escolha uma opção da lista."), ({"organisation_id": ""}, "Escolha uma opção da lista."),
                            ({"interval": "diario"}, "Escolha uma opção da lista."), ({"interval": "trimestral"}, "Este plano não tem preço"),
                            ({"quantity": "0"}, "Indique um número entre 1 e 100000."), ({"quantity": "٣"}, "Indique um número"), ({"quantity": "1.5"}, "Indique um número"),
                            ({"discount": "101"}, "Indique uma percentagem"), ({"discount": "-1"}, "Indique uma percentagem"), ({"unit": "caro"}, "Indique um valor como"),
                            ({"unit": "999999999", "quantity": "100000"}, "O valor é demasiado alto."), ({"starts_on": "1950-01-01"}, "Indique uma data entre"),
                            ({"starts_on": ""}, "Indique a data."), ({"trial_ends_on": "2026-03-01"}, "O fim do teste não pode ser anterior"),
                            ({"term_months": "0"}, "Indique um número entre 1 e 120."), ({"notice_days": "x"}, "Indique um número"), ({"note": "x" * 1001}, "Use no máximo")):
        response = client.post("/subscricoes/nova", data=new_form(plan_id, organisation_id) | {"note": "Fica aqui"} | change)
        assert response.status_code == 400 and message in response.text, change
        assert "Fica aqui" in response.text or "note" in change
    with app.app_context():
        assert Subscription.query.count() == Charge.query.count() == 0


def test_paid_start_makes_a_customer_and_expects_payments(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id, quantity="3", discount="7,5", starts_on="2026-01-31")
    # One line per period that starts within the next 31 days, on the last day of shorter months.
    assert charges(app, subscription_id) == [("2026-01-31", 27750, False), ("2026-02-28", 27750, False), ("2026-03-31", 27750, False)]
    with app.app_context():
        assert db.session.get(Organisation, organisation_id).kind == "cliente"
        first = Charge.query.order_by(Charge.period_start).first()
        assert (first.period_end, first.due_on) == (date(2026, 2, 27), date(2026, 3, 2))
        assert RecordChange.query.filter_by(kind="subscription", record_id=subscription_id).one().action == "criou"
    page = client.get(f"/subscricoes/{subscription_id}").text
    assert "Em atraso" in page and "desconto de 7,5%" in page


def test_old_agreement_can_skip_payments_from_before_the_app(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id, starts_on="2024-01-05", charges_from="2026-03-01")
    assert charges(app, subscription_id) == [("2026-03-05", 10000, False), ("2026-04-05", 10000, False)]
    with app.app_context():
        # The revenue still counts it from the start.
        assert subscriptions.revenue(subscriptions.all_subscriptions(), DAY)[0].yearly == 120000


def test_trial_is_free_until_it_becomes_paid(shop, monkeypatch):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id, trial_ends_on="2026-04-08")
    assert charges(app, subscription_id) == []
    with app.app_context():
        assert db.session.get(Organisation, organisation_id).kind == "potencial"
        assert subscriptions.forecast(subscriptions.all_subscriptions(), DAY)[0].charged == 0
    travel(monkeypatch, date(2026, 4, 12))
    assert "Teste terminou em 08/04/2026" in client.get("/subscricoes/").text
    page = client.get(f"/subscricoes/{subscription_id}/converter").text
    assert 'value="2026-04-12"' in page  # The trial is over, so it can start today.
    assert step(app, client, subscription_id, "alterar", effective_on="2026-04-12", **terms(plan_id)).status_code == 302
    assert len(agreed(app, subscription_id)) == 1  # A trial is converted, not altered.
    assert step(app, client, subscription_id, "converter", effective_on="2026-04-09", **terms(plan_id, unit="80")).status_code == 302
    assert charges(app, subscription_id) == [("2026-04-09", 8000, False), ("2026-05-09", 8000, False)]
    with app.app_context():
        assert db.session.get(Organisation, organisation_id).kind == "cliente"


# ── Changes ──

def test_upgrade_starts_with_a_period_and_never_touches_what_was_paid(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id, starts_on="2026-01-10")
    with app.app_context():
        charge_id = Charge.query.filter_by(period_start=date(2026, 2, 10)).one().id
    assert client.post(f"/subscricoes/pagamentos/{charge_id}/recebido", data={"version": "1"}).status_code == 302
    page = client.get(f"/subscricoes/{subscription_id}/alterar").text
    assert 'value="2026-02-10"' not in page and 'value="2026-03-10"' in page and '<option value="2026-04-10" selected>' in page
    for effective_on in ("2026-02-10", "2026-03-15", "", "2036-03-10"):
        assert step(app, client, subscription_id, "alterar", effective_on=effective_on, **terms(plan_id, quantity="2")).status_code == 400
    assert step(app, client, subscription_id, "alterar", effective_on="2026-03-10", **{**terms(plan_id, quantity="2"), "reason": ""}).status_code == 400
    assert step(app, client, subscription_id, "alterar", effective_on="2026-03-10", **terms(plan_id, quantity="2")).status_code == 302
    assert charges(app, subscription_id) == [("2026-01-10", 10000, False), ("2026-02-10", 10000, True), ("2026-03-10", 20000, False), ("2026-04-10", 20000, False)]
    # The same day again corrects that change instead of adding another.
    assert step(app, client, subscription_id, "alterar", effective_on="2026-03-10", **terms(plan_id, quantity="4")).status_code == 302
    assert agreed(app, subscription_id) == [("inicio", "2026-01-10", 10000), ("alteracao", "2026-03-10", 40000)]
    with app.app_context():
        entry = RecordChange.query.filter_by(kind="subscription", action="corrigiu").one()
        assert entry.changes["quantity"] == [2, 4] and entry.changes["amount_cents"] == [20000, 40000]


def test_change_to_yearly_billing(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id)
    assert step(app, client, subscription_id, "alterar", effective_on="2026-04-10", **terms(plan_id, interval="anual")).status_code == 302
    assert charges(app, subscription_id) == [("2026-03-10", 10000, False), ("2026-04-10", 100000, False)]
    with app.app_context():
        assert Charge.query.order_by(Charge.id.desc()).first().period_end == date(2027, 4, 9)


def test_cancelling_takes_effect_at_the_end_of_the_period_and_can_be_undone(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id, starts_on="2026-02-20")
    assert '<option value="2026-03-20" selected>' in client.get(f"/subscricoes/{subscription_id}/cancelar").text
    assert step(app, client, subscription_id, "cancelar", effective_on="2026-03-20", reason="").status_code == 400
    assert step(app, client, subscription_id, "cancelar", effective_on="2026-03-20").status_code == 302
    assert charges(app, subscription_id) == [("2026-02-20", 10000, False)]
    page = client.get(f"/subscricoes/{subscription_id}").text
    assert "badge-sub-ativa" in page and "Não renova" in page and "marcado" in page
    # Nothing else can be changed until the cancellation is undone.
    assert step(app, client, subscription_id, "alterar", effective_on="2026-04-20", **terms(plan_id)).location.endswith(f"/subscricoes/{subscription_id}")
    assert client.post(f"/subscricoes/{subscription_id}/desfazer", data={"version": version(app, Subscription, subscription_id)}).status_code == 302
    assert agreed(app, subscription_id) == [("inicio", "2026-02-20", 10000)] and len(charges(app, subscription_id)) == 2
    # The start itself cannot be undone.
    client.post(f"/subscricoes/{subscription_id}/desfazer", data={"version": version(app, Subscription, subscription_id)})
    assert "O início não pode ser desfeito" in client.get("/").text and len(agreed(app, subscription_id)) == 1


def test_undo_is_refused_after_a_payment(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id, starts_on="2026-02-10")
    step(app, client, subscription_id, "alterar", effective_on="2026-03-10", **terms(plan_id, quantity="2"))
    with app.app_context():
        charge_id = Charge.query.filter_by(period_start=DAY).one().id
    client.post(f"/subscricoes/pagamentos/{charge_id}/recebido", data={"version": version(app, Charge, charge_id)})
    assert "/desfazer" not in client.get(f"/subscricoes/{subscription_id}").text
    client.post(f"/subscricoes/{subscription_id}/desfazer", data={"version": version(app, Subscription, subscription_id)})
    assert len(agreed(app, subscription_id)) == 2


def test_pause_and_resume(shop, monkeypatch):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id)
    assert step(app, client, subscription_id, "pausar", effective_on="2026-04-10").status_code == 302
    assert charges(app, subscription_id) == [("2026-03-10", 10000, False)]
    assert step(app, client, subscription_id, "retomar", effective_on="2026-04-10", **terms(plan_id)).status_code == 400
    assert step(app, client, subscription_id, "retomar", effective_on="2026-06-15", **terms(plan_id)).status_code == 302
    travel(monkeypatch, date(2026, 6, 20))
    client.get("/subscricoes/")
    # Periods count from the day it was resumed.
    assert charges(app, subscription_id) == [("2026-03-10", 10000, False), ("2026-06-15", 10000, False), ("2026-07-15", 10000, False)]


def test_conditions_change_without_touching_the_price(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id)
    form = {"term_months": "24", "notice_days": "90", "payment_days": "60", "charges_from": "", "note": "Fala com a Ana."}
    assert client.post(f"/subscricoes/{subscription_id}/editar", data={**form, "version": version(app, Subscription, subscription_id)}).status_code == 302
    with app.app_context():
        assert Charge.query.order_by(Charge.period_start).first().due_on == DAY + timedelta(days=60)
        assert RecordChange.query.filter_by(kind="subscription", action="alterou").one().changes["term_months"] == [12, 24]


def test_only_an_unpaid_mistake_can_be_deleted(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    mistake, real = subscribe(client, plan_id, organisation_id), subscribe(client, plan_id, organisation_id)
    with app.app_context():
        charge_id = Charge.query.filter_by(subscription_id=real).first().id
    client.post(f"/subscricoes/pagamentos/{charge_id}/recebido", data={"version": "1"})
    for subscription_id in (mistake, real):
        client.post(f"/subscricoes/{subscription_id}/apagar", data={"version": version(app, Subscription, subscription_id)})
    with app.app_context():
        assert [item.id for item in Subscription.query] == [real]
        assert Charge.query.filter_by(subscription_id=mistake).count() == SubscriptionChange.query.filter_by(subscription_id=mistake).count() == 0
        assert RecordChange.query.filter_by(kind="subscription", action="apagou").one().title == "Base"


# ── Renewals ──

def test_renewals_ask_for_a_decision_in_time(shop, monkeypatch):
    app, ids, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id, starts_on="2025-06-10")
    for day, shown in ((date(2026, 4, 10), False), (date(2026, 4, 11), True), (date(2026, 5, 12), True), (date(2026, 6, 10), True), (date(2026, 6, 11), False)):
        travel(monkeypatch, day)
        assert ("Renova em 10/06/2026" in client.get("/subscricoes/").text) == shown, day
        assert ("Renova em 10/06/2026" in client.get("/").text) == shown, day
    travel(monkeypatch, date(2026, 5, 12))
    page = client.get("/subscricoes/").text
    assert "badge-near" in page and "Prazo de aviso terminou em 11/05/2026" in page
    assert client.post(f"/subscricoes/{subscription_id}/renovacao?data=2026-06-10", data={"version": version(app, Subscription, subscription_id)}).status_code == 302
    assert "Renova em 10/06/2026" not in client.get("/subscricoes/").text and "Confirmada" in client.get(f"/subscricoes/{subscription_id}").text
    travel(monkeypatch, date(2027, 5, 1))
    assert "Renova em 10/06/2027" in client.get("/subscricoes/").text  # The next year asks again.


def test_an_open_renewal_form_cannot_confirm_the_following_period(shop, monkeypatch):
    from app.models import Notification

    app, ids, plan_id, organisation_id = shop
    client = login(app)
    sub_id = subscribe(client, plan_id, organisation_id, starts_on="2026-02-10", term_months="1")
    detail = f"/subscricoes/{sub_id}"
    target = f"{detail}/renovacao"
    data = {"version": version(app, Subscription, sub_id)}

    def action(path):
        return re.search(r'action="(' + target + r'[^"]*)"', client.get(path).text)[1]

    opened = action(detail)
    assert action("/subscricoes/") == opened
    travel(monkeypatch, date(2026, 3, 11))
    current = action("/subscricoes/")
    response = client.post(opened, data=data)
    with app.app_context():
        assert db.session.get(Subscription, sub_id).renewal_confirmed_on is None
    assert response.status_code == 409
    assert client.post(target, data=data).status_code == 409
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(
            Notification.key.startswith(f"renewal:{sub_id}:2026-04-10:")).count() == 1
    assert client.post(current, data=data).status_code == 302
    with app.app_context():
        assert db.session.get(Subscription, sub_id).renewal_confirmed_on == date(2026, 4, 10)


def test_home_page_shows_each_person_their_own_renewals(shop):
    app, ids, plan_id, organisation_id = shop
    subscribe(login(app), plan_id, organisation_id, starts_on="2025-04-01")
    other = login(app, "other")
    assert "Renova em 01/04/2026" in other.get("/").text  # Nobody is responsible, so everyone in the area is told.
    with app.app_context():
        db.session.get(Organisation, organisation_id).owner_id = ids["worker"]
        db.session.commit()
    assert "Renova em 01/04/2026" not in other.get("/").text and "Renova em 01/04/2026" in login(app).get("/").text
    # Overdue payments are for people who follow the money.
    assert "Subscrições em atraso" not in other.get("/").text and "Subscrições em atraso" in login(app, "admin").get("/").text


# ── Payments ──

def test_payment_can_be_received_corrected_and_voided(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscribe(client, plan_id, organisation_id, starts_on="2026-01-10")
    with app.app_context():
        charge_id = Charge.query.order_by(Charge.period_start).first().id
    late = client.get("/subscricoes/pagamentos?estado=atraso").text
    assert "10/01/2026 – 09/02/2026" in late and "10/02/2026 – 09/03/2026" not in late
    address = f"/subscricoes/pagamentos/{charge_id}"

    def edit(**values):
        return client.post(address + "/editar", data={"state": "paga", "paid_on": "2026-03-09", "note": "", "version": version(app, Charge, charge_id), **values}).status_code

    assert client.post(address + "/recebido", data={"version": "1"}).status_code == 302
    assert client.post(address + "/recebido", data={"version": version(app, Charge, charge_id)}).status_code == 409  # Already received.
    assert edit(paid_on="2026-03-11") == 400 and edit(paid_on="") == 400 and edit(state="anulada") == 400 and edit(version="1") == 409
    assert edit() == 302
    assert "10/01/2026" in client.get("/subscricoes/pagamentos?estado=paga").text
    assert edit(state="anulada", note="Mês oferecido") == 302
    assert "Mês oferecido" in client.get("/subscricoes/pagamentos?estado=anulada").text
    assert edit(state="prevista") == 302
    with app.app_context():
        item = db.session.get(Charge, charge_id)
        assert item.paid_on is None and item.voided_on is None
        assert [entry.changes.get("paid_on") for entry in RecordChange.query.filter_by(kind="charge").order_by(RecordChange.id)] == \
            [[None, "2026-03-10"], ["2026-03-10", "2026-03-09"], ["2026-03-09", None], None]
    csv = client.get("/subscricoes/pagamentos/exportar").text
    assert "2026-01-10;2026-02-09;2026-02-09;100,00;Em atraso" in csv
    # Spreadsheet formulas in customer, plan or payment notes are neutralised.
    formula_org = create(client, name="=Hospital")
    formula_plan = add(app, Plan(name="+Plano", monthly_cents=5000))[0]
    formula_sub = subscribe(client, formula_plan, formula_org, starts_on="2026-03-10")
    with app.app_context():
        formula_charge = Charge.query.filter_by(subscription_id=formula_sub).order_by(Charge.period_start).first().id
    assert client.post(f"/subscricoes/pagamentos/{formula_charge}/editar",
                       data={"state": "prevista", "note": "@SUM(A1)", "version": "1"}).status_code == 302
    exported = client.get("/subscricoes/pagamentos/exportar").text
    assert "'=Hospital;'+Plano;" in exported and ";'@SUM(A1)" in exported


def test_new_periods_appear_without_invalidating_an_open_form(shop, monkeypatch):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id)
    opened = version(app, Subscription, subscription_id)
    travel(monkeypatch, date(2026, 5, 20))
    client.get("/subscricoes/pagamentos")
    assert [start for start, *_ in charges(app, subscription_id)] == ["2026-03-10", "2026-04-10", "2026-05-10", "2026-06-10"]
    assert version(app, Subscription, subscription_id) == opened


# ── Two people at the same time ──

def test_form_opened_before_another_change_is_refused(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id)
    opened = version(app, Subscription, subscription_id)
    data = {"effective_on": "2026-04-10", "reason": "Cresceu", **terms(plan_id, quantity="2")}
    assert client.post(f"/subscricoes/{subscription_id}/alterar", data={**data, "version": opened}).status_code == 302
    for path, values in ((f"/subscricoes/{subscription_id}/alterar", {**data, "quantity": "9"}), (f"/subscricoes/{subscription_id}/cancelar", {"effective_on": "2026-05-10", "reason": "x"}),
                         (f"/subscricoes/{subscription_id}/desfazer", {}), (f"/subscricoes/{subscription_id}/apagar", {}), (f"/subscricoes/{subscription_id}/renovacao", {})):
        assert login(app, "admin").post(path, data={**values, "version": opened}).status_code == 409, path
    assert agreed(app, subscription_id)[-1] == ("alteracao", "2026-04-10", 20000)


def test_simultaneous_visits_add_each_payment_once(shop, monkeypatch):
    app, _, plan_id, organisation_id = shop
    if "postgresql" not in app.config["SQLALCHEMY_DATABASE_URI"]:
        pytest.skip("Row locks need PostgreSQL")
    client = login(app)
    ids = [subscribe(client, plan_id, organisation_id) for _ in range(3)]
    travel(monkeypatch, date(2026, 9, 20))
    clients = [login(app, name) for name in ("worker", "other", "admin", "worker")]
    barrier, statuses = threading.Barrier(len(clients)), []

    def visit(who):
        barrier.wait()
        statuses.append(who.get("/subscricoes/pagamentos").status_code)

    threads = [threading.Thread(target=visit, args=(who,)) for who in clients]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert statuses == [200] * len(clients)
    assert all(len(charges(app, item)) == 8 for item in ids)


# ── Revenue ──

@pytest.mark.parametrize("annual,monthly", [(5, 0), (6, 1), (-6, -1), (100000, 8333), (-100001, -8333)])
def test_monthly_revenue_rounds_once_to_cents(annual, monthly):
    assert monthly_cents(annual) == monthly


def test_revenue_by_month_and_forecast(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    grows = subscribe(client, plan_id, organisation_id, starts_on="2025-11-15")
    step(app, client, grows, "alterar", effective_on="2026-01-15", **terms(plan_id, quantity="3"))
    ends = subscribe(client, plan_id, organisation_id, starts_on="2026-01-20")
    step(app, client, ends, "cancelar", effective_on="2026-02-20")
    yearly = subscribe(client, plan_id, organisation_id, starts_on="2025-06-01", interval="anual")
    step(app, client, yearly, "cancelar", effective_on="2026-06-01")
    with app.app_context():
        everything = subscriptions.all_subscriptions()
        rows = {row.month.isoformat()[:7]: (row.yearly, row.new, row.changed, row.lost) for row in subscriptions.revenue(everything, DAY)}
        assert rows["2025-05"] == (0, 0, 0, 0) and rows["2025-06"] == (100000, 100000, 0, 0)
        assert rows["2025-11"] == (220000, 120000, 0, 0) and rows["2025-12"] == (220000, 0, 0, 0)
        assert rows["2026-01"] == (580000, 120000, 240000, 0) and rows["2026-02"] == (460000, 0, 0, 120000)
        assert list(rows)[-1] == "2026-03" and len(rows) == 12
        future = subscriptions.forecast(everything, DAY)
        assert [row.month.isoformat()[:7] for row in future][:: 11] == ["2026-04", "2027-03"]
        assert {row.charged for row in future} == {30000}  # The yearly one ends before its next payment.
        assert [row.yearly for row in future[:3]] == [460000, 460000, 360000]
    page = client.get("/subscricoes/receita").text
    monthly = "383,33\N{NO-BREAK SPACE}€"
    assert monthly in page and monthly in client.get("/subscricoes/").text
    assert monthly in login(app, "admin").get("/gestao/semana").text
    assert "3\N{NO-BREAK SPACE}600,00\N{NO-BREAK SPACE}€" in page
    assert "-100,00\N{NO-BREAK SPACE}€" in page


# ── With customers ──

def test_organisation_with_a_current_subscription_is_not_archived(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscription_id = subscribe(client, plan_id, organisation_id, starts_on="2026-02-10")
    assert "Base" in client.get(f"/organizacoes/{organisation_id}").text
    client.post(f"/organizacoes/{organisation_id}/arquivar", data={"version": version(app, Organisation, organisation_id)})
    with app.app_context():
        assert db.session.get(Organisation, organisation_id).archived_at is None
    step(app, client, subscription_id, "cancelar", effective_on="2026-03-10")
    client.post(f"/organizacoes/{organisation_id}/arquivar", data={"version": version(app, Organisation, organisation_id)})
    with app.app_context():
        assert db.session.get(Organisation, organisation_id).archived_at is not None
    page = client.get(f"/subscricoes/{subscription_id}")
    assert page.status_code == 200 and "Mais ações" not in page.text
    assert client.get(f"/subscricoes/{subscription_id}/editar").status_code == 409
    # What they still owe can be received.
    with app.app_context():
        charge_id = Charge.query.filter_by(subscription_id=subscription_id).one().id
    assert client.post(f"/subscricoes/pagamentos/{charge_id}/recebido", data={"version": "1"}).status_code == 302
    assert charges(app, subscription_id) == [("2026-02-10", 10000, True)]


def test_merging_organisations_keeps_their_subscriptions(shop):
    app, _, plan_id, organisation_id = shop
    client = login(app)
    other = create(client, name="Duplicado")
    subscription_id = subscribe(client, plan_id, other)
    data = {"other_id": other, "version": version(app, Organisation, organisation_id), "other_version": version(app, Organisation, other)}
    assert client.post(f"/organizacoes/{organisation_id}/juntar", data=data).status_code == 302
    with app.app_context():
        assert db.session.get(Subscription, subscription_id).organisation_id == organisation_id


def test_forecast_respects_future_charges_from(shop):
    from app.services import subscriptions as sub_service
    app, _, plan_id, organisation_id = shop
    client = login(app)
    subscribe(client, plan_id, organisation_id, starts_on="2026-03-10", charges_from="2026-06-10")
    with app.app_context():
        future = sub_service.forecast(sub_service.all_subscriptions(), DAY, months=4)
        # April and May are before charges_from, June and July are charged.
        assert [(row.month, row.charged) for row in future] == [
            (date(2026, 4, 1), 0), (date(2026, 5, 1), 0), (date(2026, 6, 1), 10000), (date(2026, 7, 1), 10000),
        ]


def test_sync_charges_forgets_late_charge_notices_when_removing_obsolete_charges(shop):
    from app.models import Notification
    from app.services import notices, subscriptions as sub_service

    app, ids, plan_id, organisation_id = shop
    client = login(app)
    sub_id = subscribe(client, plan_id, organisation_id, starts_on="2026-01-01", payment_days="15")
    with app.app_context():
        sub = db.session.get(Subscription, sub_id)
        charge = next(c for c in sub.charges if c.period_start == date(2026, 1, 1))
        notices.tell([db.session.get(User, ids["worker"])], Notification.DATE, f"charge-late:{charge.id}:2026-01-16",
                     "Por receber desde {date}: subscrição de {organisation}", "subscriptions.show", {"subscription_id": sub_id},
                     date="16/01/2026", organisation="Hospital")
        sub.charges_from = date(2026, 2, 1)
        sub_service.sync_charges(sub, DAY)
        db.session.commit()
        assert Notification.query.filter(Notification.key.startswith(f"charge-late:{charge.id}:")).count() == 0


def test_organisation_merge_and_trial_conversion_do_not_deadlock(shop):
    app, _, plan_id, keep_id = shop
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    clients = [login(app), login(app, "admin")]
    other_id = create(clients[0], name="Lead Duplicado", kind="potencial")
    sub_id = subscribe(clients[0], plan_id, other_id, starts_on="2026-03-01", trial_ends_on="2026-03-20")
    keep_ver, other_ver = version(app, Organisation, keep_id), version(app, Organisation, other_id)
    barrier, statuses, errors = threading.Barrier(2), [], []

    def run(fn):
        try:
            barrier.wait(timeout=10)
            statuses.append(fn())
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=(lambda: clients[0].post(
            f"/organizacoes/{keep_id}/juntar", data={"other_id": other_id, "version": keep_ver, "other_version": other_ver}).status_code,)),
        threading.Thread(target=run, args=(lambda: clients[1].post(
            f"/subscricoes/{sub_id}/converter", data={"effective_on": "2026-03-21", "plan_id": plan_id, "interval": "mensal", "quantity": "1", "version": "1"}).status_code,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert errors == [] and sorted(statuses) in ([302, 302], [302, 409])


def test_extending_trial_or_payment_days_settles_renewal_and_late_charge_notices(shop):
    from app.models import Notification

    app, ids, plan_id, org_id = shop
    sales, admin = login(app), login(app, "admin")
    # Trial ending soon triggers a renewal notice; extending trial_ends_on beyond 60 days settles it.
    trial_id = subscribe(sales, plan_id, org_id, starts_on="2026-03-01", trial_ends_on="2026-03-25")
    assert sales.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"renewal:{trial_id}:")).count() == 1
    assert sales.post(f"/subscricoes/{trial_id}/editar", data={
        "term_months": "12", "notice_days": "30", "payment_days": "30", "charges_from": "", "note": "", "trial_ends_on": "2026-08-01", "version": version(app, Subscription, trial_id),
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"renewal:{trial_id}:")).count() == 0

    # Active subscription with an overdue charge: increasing payment_days so due_on >= today settles charge-late.
    paid_id = subscribe(sales, plan_id, org_id, starts_on="2026-02-01", payment_days="10")
    assert admin.get("/").status_code == 200
    with app.app_context():
        late = Charge.query.filter_by(subscription_id=paid_id, period_start=date(2026, 2, 1)).one()
        late_id = late.id
        assert Notification.query.filter_by(user_id=ids["admin"], read_at=None).filter(Notification.key.startswith(f"charge-late:{late_id}:")).count() == 1
    assert sales.post(f"/subscricoes/{paid_id}/editar", data={
        "term_months": "12", "notice_days": "30", "payment_days": "60", "charges_from": "", "note": "", "version": version(app, Subscription, paid_id),
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["admin"], read_at=None).filter(Notification.key.startswith(f"charge-late:{late_id}:")).count() == 0


def test_subscription_detail_and_charges_stay_constant_queries_and_undo_settles_renewal(shop):
    from sqlalchemy import event
    from app.models import Invoice, Notification, User

    app, ids, plan_id, org_id = shop
    sales, admin = login(app), login(app, "admin")
    # Undoing a conversion back to a trial outside the 60-day alert window settles renewal notice immediately.
    sub_id = subscribe(sales, plan_id, org_id, starts_on="2026-03-01", trial_ends_on="2026-08-01", term_months="1")
    assert sales.post(f"/subscricoes/{sub_id}/converter", data={
        "effective_on": "2026-03-10", **terms(plan_id), "version": version(app, Subscription, sub_id),
    }).status_code == 302
    assert sales.get("/").status_code == 200
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"renewal:{sub_id}:")).count() == 1
    assert sales.post(f"/subscricoes/{sub_id}/desfazer", data={"version": version(app, Subscription, sub_id)}).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"renewal:{sub_id}:")).count() == 0

    # /subscricoes/<id> and /subscricoes/pagamentos stay constant-query as changes and invoiced charges grow.
    assert admin.get("/").status_code == 200
    qsub_id = subscribe(sales, plan_id, org_id, starts_on="2026-01-01")

    def seed(prefix, count, offset):
        with app.app_context():
            sub = db.session.get(Subscription, qsub_id)
            for i in range(count):
                actor = User(name=f"{prefix} Actor {i}", email=f"{prefix.lower()}sa{i}@example.invalid", password_hash="x")
                plan = Plan(name=f"{prefix} Plan {i}", monthly_cents=10000 + i * 100)
                db.session.add_all([actor, plan])
                db.session.flush()
                day_i = date(2026, 1, 2 + offset + i)
                sub.changes.append(SubscriptionChange(
                    action=SubscriptionChange.CHANGE, effective_on=day_i, plan_id=plan.id, interval="mensal",
                    quantity=1, unit_cents=plan.monthly_cents, discount_points=0, amount_cents=plan.monthly_cents, actor_id=actor.id,
                ))
                inv = Invoice(number=f"FT-{prefix}-{i}", organisation_id=org_id, subscription_id=qsub_id, issued_on=date(2026, 3, 1),
                              due_on=date(2026, 3, 30), net_cents=10000, vat_rate="0", vat_cents=0, total_cents=10000, paid_cents=0)
                db.session.add(inv)
                db.session.flush()
                sub.charges.append(Charge(period_start=date(2026, 5, 1 + offset + i),
                                          period_end=date(2026, 5, 2 + offset + i),
                                          due_on=date(2026, 5, 15 + offset + i), amount_cents=10000, invoice_id=inv.id))
            db.session.commit()

    def measure(path):
        seen = []
        listener = lambda *_a: seen.append(1)  # noqa: E731
        with app.app_context():
            engine = db.engine
        event.listen(engine, "before_cursor_execute", listener)
        try:
            assert admin.get(path).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        return len(seen)

    paths = (f"/subscricoes/{qsub_id}", "/subscricoes/pagamentos")
    seed("A", 2, 0)
    for path in paths:
        assert admin.get(path).status_code == 200
    before = {path: measure(path) for path in paths}
    seed("B", 5, 4)
    after = {path: measure(path) for path in paths}
    assert after == before


def test_rescheduling_in_window_renewal_or_late_charge_settles_old_notices(shop):
    from app.models import Notification

    app, ids, plan_id, org_id = shop
    sales, admin = login(app), login(app, "admin")
    # Trial ending soon: moving trial_ends_on to another date still within 60 days settles the old dated key.
    trial_id = subscribe(sales, plan_id, org_id, starts_on="2026-03-01", trial_ends_on="2026-03-20")
    # Active subscription with an overdue charge: increasing payment_days while due_on stays < today settles the old charge-late key.
    paid_id = subscribe(sales, plan_id, org_id, starts_on="2026-02-01", payment_days="10")
    assert sales.get("/").status_code == 200
    assert admin.get("/").status_code == 200
    with app.app_context():
        late = Charge.query.filter_by(subscription_id=paid_id, period_start=date(2026, 2, 1)).one()
        late_id, old_due = late.id, late.due_on
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"renewal:{trial_id}:2026-03-20:")).count() == 1
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"charge-late:{late_id}:{old_due}", read_at=None).count() == 1
    assert sales.post(f"/subscricoes/{trial_id}/editar", data={
        "term_months": "12", "notice_days": "30", "payment_days": "30", "charges_from": "", "note": "", "trial_ends_on": "2026-03-28", "version": version(app, Subscription, trial_id),
    }).status_code == 302
    assert sales.post(f"/subscricoes/{paid_id}/editar", data={
        "term_months": "12", "notice_days": "30", "payment_days": "20", "charges_from": "", "note": "", "version": version(app, Subscription, paid_id),
    }).status_code == 302
    with app.app_context():
        assert Notification.query.filter_by(user_id=ids["worker"], read_at=None).filter(Notification.key.startswith(f"renewal:{trial_id}:2026-03-20:")).count() == 0
        assert Notification.query.filter_by(user_id=ids["admin"], key=f"charge-late:{late_id}:{old_due}", read_at=None).count() == 0


def test_new_trial_too_far_in_future_shows_range_error_and_dashboard_avoids_post_commit_reloads(shop):
    from sqlalchemy import event as sa_event
    from app.models import Task

    app, ids, plan_id, org_id = shop
    sales, admin = login(app), login(app, "admin")
    # Trial end > 3 years after start should show a range message, not "cannot be before start".
    res = sales.post("/subscricoes/nova", data={
        "organisation_id": org_id, "starts_on": "2026-03-01", "trial_ends_on": "2035-01-01",
        "term_months": "12", "notice_days": "30", "payment_days": "30", **terms(plan_id),
    })
    assert res.status_code == 400 and "Indique uma data entre" in res.text and "anterior ao início" not in res.text
    # Dashboard runs finance.attention() (bring_up_to_date commit) before loading ORM cards, avoiding post-commit reloads.
    sub_id = subscribe(sales, plan_id, org_id, starts_on="2026-02-01")
    with app.app_context():
        for index in range(6):
            db.session.add(Task(title=f"Tarefa Painel {index}", assignee_id=ids["admin"], created_by_id=ids["admin"], due_on=DAY, status=Task.TODO, priority="normal"))
        db.session.get(Subscription, sub_id).charged_until = date(2026, 2, 1)
        db.session.commit()
    assert admin.get("/").status_code == 200  # Warm daily coming.look() once.
    with app.app_context():
        db.session.get(Subscription, sub_id).charged_until = date(2026, 2, 1)
        db.session.commit()
    queries = []
    listener = lambda *args: queries.append(args[2])  # noqa: E731
    with app.app_context():
        sa_event.listen(db.engine, "before_cursor_execute", listener)
    try:
        assert admin.get("/").status_code == 200
    finally:
        with app.app_context():
            sa_event.remove(db.engine, "before_cursor_execute", listener)
    assert sum("FROM task " in sql for sql in queries) <= 2


def test_first_finance_page_after_a_gap_includes_newly_overdue_charges_and_bills(shop, monkeypatch):
    from app.models import Notification
    from test_expenses import recurring_form

    app, ids, plan_id, organisation_id = shop
    admin = login(app, "admin")
    subscribe(admin, plan_id, organisation_id, payment_days="0")
    assert admin.post("/financas/recorrentes/nova", data=recurring_form()).status_code == 302
    travel(monkeypatch, date(2026, 5, 20))

    def due_dates(person):
        with app.app_context():
            return sorted(item.values["date"] for item in Notification.query.filter_by(user_id=ids[person], read_at=None)
                          if item.key.startswith(("charge-late:", "bill:")))

    dates = ["05/04/2026", "06/05/2026", "08/03/2026", "10/03/2026", "10/04/2026", "10/05/2026"]
    if "postgresql" in app.config["SQLALCHEMY_DATABASE_URI"]:
        from test_todo import together

        with app.app_context():
            db.session.add(AreaAccess(user_id=ids["worker"], area="financas", level="ver"))
            db.session.commit()
        worker = login(app)
        assert together([lambda: admin.get("/notificacoes/"), lambda: worker.get("/notificacoes/")]) == [200, 200]
        assert due_dates("worker") == dates
    else:
        assert admin.get("/notificacoes/").status_code == 200
    assert due_dates("admin") == dates
    assert admin.get("/").status_code == 200
    assert due_dates("admin") == dates


def test_daily_check_with_no_new_periods_batches_subscriptions_and_keeps_forms_valid(shop):
    from conftest import daily_check_statements

    app, _, plan_id, org_id = shop
    client = login(app)

    first = subscribe(client, plan_id, org_id)
    opened = version(app, Subscription, first)
    before = daily_check_statements(app, subscriptions.bring_up_to_date, date(2026, 3, 11))
    others = [subscribe(client, plan_id, org_id) for _ in range(4)]
    after = daily_check_statements(app, subscriptions.bring_up_to_date, date(2026, 3, 12))
    with app.app_context():
        assert {item.charged_until for item in Subscription.query} == {date(2026, 4, 12)}
        assert {item.version for item in Subscription.query} == {opened}
    for number in [first, *others]:
        assert [start for start, *_ in charges(app, number)] == ["2026-03-10", "2026-04-10"]
    assert after == before
    assert after.count("UPDATE") == 1
