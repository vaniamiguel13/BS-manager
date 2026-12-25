"""The register of invoices: amounts, payments, credit notes and the subscription periods they settle."""
import io
import threading
from datetime import date

import pytest

from app import db
from app.models import Charge, Invoice, Organisation, Payment, Plan, RecordChange, User

from test_customers import PDF, add, version  # noqa: F401
from test_expenses import money  # noqa: F401
from test_resilience import login, staff  # noqa: F401
from test_subscriptions import subscribe


@pytest.fixture
def books(money):  # noqa: F811
    """Two customers, the second one abroad."""
    app, ids = money
    first, second = add(app, Organisation(name="Hospital Norte", name_key="hospital norte", kind="cliente", country="PT", tax_number="501442600"),
                        Organisation(name="Clínica Sur", name_key="clinica sur", kind="cliente", country="ES"))
    return app, ids, first, second


def invoice_form(organisation_id, **values):
    return {"number": "FT 2026/1", "organisation_id": organisation_id, "issued_on": "2026-03-01", "due_on": "2026-03-31", "net": "100", "vat_rate": "23", "vat": "", "note": "", **values}


def register(client, organisation_id, **values):
    response = client.post("/faturas/nova", data=invoice_form(organisation_id, **values))
    assert response.status_code == 302, response.text
    return int(response.location.split("/")[-1])


def receive(app, client, invoice_id, amount, **values):
    return client.post(f"/faturas/{invoice_id}/pagamentos", data={"version": version(app, Invoice, invoice_id), "kind": "recebido", "amount": amount, "paid_on": "2026-03-10", "note": "", **values})


def post(app, client, invoice_id, name):
    return client.post(f"/faturas/{invoice_id}/{name}", data={"version": version(app, Invoice, invoice_id)})


def state(app, invoice_id):
    with app.app_context():
        item = db.session.get(Invoice, invoice_id)
        return item.state(date(2026, 3, 10)), item.total_cents, item.balance_cents


def test_invoices_follow_finance_access(books):
    app, _ids, first, _second = books
    invoice_id = register(login(app, "finance"), first, file=(io.BytesIO(PDF), "fatura.pdf"))
    for name, status in {"admin": 200, "finance": 200, "viewer": 200, "seller": 403, "worker": 403}.items():
        client = login(app, name)
        assert {client.get(f"/faturas/{invoice_id}{path}").status_code for path in ("", "/documento")} == {status}, name
    for name in ("viewer", "seller", "worker"):
        client = login(app, name)
        paths = ("/faturas/nova", *(f"/faturas/{invoice_id}/{path}" for path in ("editar", "pagamentos", "anular", "apagar")))
        assert {client.post(path, data={"version": "1"}).status_code for path in paths} == {403}, name
    page = login(app, "viewer").get(f"/faturas/{invoice_id}").text
    assert "Registar pagamento" not in page and "Marcar como anulada" not in page and "NIF 501442600" in page


def test_invoice_adds_the_vat_and_keeps_numbers_unique(books):
    app, _ids, first, second = books
    client = login(app, "finance")
    invoice_id = register(client, first, net="33,33")
    assert state(app, invoice_id) == ("porreceber", 4100, 4100)  # 7,6659 of VAT rounds to 7,67.
    wrong = ({"number": "ft  2026/1"}, {"number": ""}, {"net": "0"}, {"due_on": "2026-02-28"}, {"issued_on": "2026-03-11"}, {"organisation_id": "999"}, {"vat_rate": "outra"})
    for values in wrong:
        response = client.post("/faturas/nova", data=invoice_form(first, number="FT 2026/2") | values)
        assert response.status_code == 400, values
    assert "Já existe uma fatura com este número." in client.post("/faturas/nova", data=invoice_form(first, number="ft 2026/1")).text
    assert state(app, register(client, second, number="FT 2026/2", vat_rate="0"))[1] == 10000
    assert state(app, register(client, second, number="FT 2026/3", vat_rate="outra", vat="4"))[1] == 10400


def test_payments_and_credit_notes_settle_an_invoice(books):
    app, _ids, first, _second = books
    client = login(app, "finance")
    invoice_id = register(client, first)
    assert receive(app, client, invoice_id, "23").status_code == 302
    assert state(app, invoice_id) == ("parcial", 12300, 10000)
    refused = receive(app, client, invoice_id, "100,01")
    assert refused.status_code == 400 and "O valor é maior do que o que falta receber." in refused.text and 'value="100,01"' in refused.text
    assert receive(app, client, invoice_id, "10", paid_on="2026-03-11").status_code == receive(app, client, invoice_id, "0").status_code == 400
    assert receive(app, client, invoice_id, "10", version="1").status_code == 409
    assert receive(app, client, invoice_id, "100", kind="credito", note="NC 2026/1").status_code == 302
    assert state(app, invoice_id) == ("paga", 12300, 0)
    page = client.get(f"/faturas/{invoice_id}").text
    assert "Registar pagamento" not in page and "Nota de crédito" in page and "finance registou uma nota de crédito" in page
    # The total cannot drop below what was received, and a paid invoice cannot be voided or deleted.
    assert client.post(f"/faturas/{invoice_id}/editar", data=invoice_form(first, net="50", version=version(app, Invoice, invoice_id))).status_code == 400
    assert post(app, client, invoice_id, "anular").status_code == post(app, client, invoice_id, "apagar").status_code == 302
    assert state(app, invoice_id)[0] == "paga"
    with app.app_context():
        payments = [item.id for item in Payment.query.order_by(Payment.id)]
    for payment_id in payments:
        assert client.post(f"/faturas/pagamentos/{payment_id}/apagar").status_code == 302
    assert state(app, invoice_id) == ("porreceber", 12300, 12300)
    assert client.post(f"/faturas/pagamentos/{payments[0]}/apagar").status_code == 404


def test_voided_invoice_can_be_restored_and_a_mistake_deleted(books):
    app, _ids, first, _second = books
    client = login(app, "finance")
    invoice_id = register(client, first)
    assert post(app, client, invoice_id, "anular").status_code == 302 and state(app, invoice_id) == ("anulada", 12300, 0)
    assert client.get(f"/faturas/{invoice_id}/editar").status_code == 409
    assert receive(app, client, invoice_id, "10").status_code == 409
    assert "FT 2026/1" not in client.get("/faturas/?estado=porreceber").text and "FT 2026/1" in client.get("/faturas/?estado=anulada").text
    assert post(app, client, invoice_id, "anular").status_code == 302 and state(app, invoice_id)[0] == "porreceber"
    assert post(app, client, invoice_id, "apagar").status_code == 302
    register(client, first)  # The number is free again.
    with app.app_context():
        assert Invoice.query.count() == 1 and RecordChange.query.filter_by(kind="invoice", action="apagou").count() == 1


def test_replacing_or_deleting_an_invoice_cleans_up_its_file_and_voided_invoice_blocks_subscription_delete(books):
    app, _ids, first, _second = books
    client, admin = login(app, "finance"), login(app, "admin")
    plan_id, = add(app, Plan(name="Base", monthly_cents=10000))
    subscription_id = subscribe(admin, plan_id, first)
    with app.app_context():
        charge_id = Charge.query.filter_by(subscription_id=subscription_id).order_by(Charge.period_start).first().id
    invoice_id = register(client, first, pagamento=charge_id, file=(io.BytesIO(PDF), "v1.pdf"))
    assert client.post(f"/faturas/{invoice_id}/editar", data=invoice_form(first, version="1", file=(io.BytesIO(PDF), "v2.pdf"))).status_code == 302
    with app.app_context():
        from app.models import StoredFile
        assert [item.name for item in StoredFile.query] == ["v2.pdf"]
    assert post(app, client, invoice_id, "anular").status_code == 302
    # Voiding releases the charge, but the voided invoice still references the subscription.
    with app.app_context():
        from app.models import Subscription
        sub_version = db.session.get(Subscription, subscription_id).version
    refused = admin.post(f"/subscricoes/{subscription_id}/apagar", data={"version": sub_version}, follow_redirects=True)
    assert refused.status_code == 200 and "Já há faturas ou pagamentos ligados" in refused.text
    assert post(app, client, invoice_id, "apagar").status_code == 302
    with app.app_context():
        from app.models import StoredFile, Subscription
        assert StoredFile.query.count() == 0
        sub_version = db.session.get(Subscription, subscription_id).version
    assert admin.post(f"/subscricoes/{subscription_id}/apagar", data={"version": sub_version}).status_code == 302


def test_list_finds_and_adds_up_invoices(books):
    app, _ids, first, second = books
    client = login(app, "finance")
    late = register(client, first, issued_on="2026-01-01", due_on="2026-02-01")
    register(client, second, number="FT 2026/2", vat_rate="0")
    receive(app, client, late, "23")
    page = client.get("/faturas/").text
    assert "200,00\N{NO-BREAK SPACE}€" in page and "Ver faturas em atraso" in page
    assert "FT 2026/2" not in client.get("/faturas/?estado=atraso").text
    assert "FT 2026/1" not in client.get("/faturas/?q=sur").text
    assert "FT 2026/2" not in client.get(f"/faturas/?organizacao={first}").text
    rows = client.get("/faturas/exportar").data.decode("utf-8-sig").splitlines()
    assert rows[0].startswith("Número;Data;Vencimento;Cliente") and rows[2] == "FT 2026/1;2026-01-01;2026-02-01;Hospital Norte;100,00;23,00;123,00;100,00;Em atraso"


# ── Subscriptions ──

def test_invoice_for_a_subscription_period_settles_it(books):
    app, _ids, first, second = books
    admin, client = login(app, "admin"), login(app, "finance")
    plan_id, = add(app, Plan(name="Base", monthly_cents=10000))
    subscription_id = subscribe(admin, plan_id, first)
    with app.app_context():
        charge_id = Charge.query.order_by(Charge.period_start).first().id
    assert f"/faturas/nova?pagamento={charge_id}" in client.get("/subscricoes/pagamentos").text
    assert "/faturas/nova" not in login(app, "seller").get(f"/subscricoes/{subscription_id}").text
    page = client.get(f"/faturas/nova?pagamento={charge_id}").text
    assert 'value="100,00"' in page and "Base, 10/03/2026 – 09/04/2026" in page and f'<option value="{first}" selected>' in page
    values = invoice_form(first, pagamento=charge_id, issued_on="2026-03-10", due_on="2026-04-09")
    assert client.post("/faturas/nova", data=values | {"organisation_id": second}).status_code == 400
    invoice_id = int(client.post("/faturas/nova", data=values).location.split("/")[-1])
    assert client.get(f"/faturas/nova?pagamento={charge_id}").status_code == 409  # One invoice for each period.
    assert client.post(f"/faturas/{invoice_id}/editar", data=invoice_form(second, version=version(app, Invoice, invoice_id))).status_code == 400

    def charge():
        with app.app_context():
            item = db.session.get(Charge, charge_id)
            return item.invoice_id, item.paid_on

    assert charge() == (invoice_id, None)
    # From now on the payment belongs to the invoice.
    assert client.post(f"/subscricoes/pagamentos/{charge_id}/recebido", data={"version": version(app, Charge, charge_id)}).status_code == 409
    assert client.get(f"/subscricoes/pagamentos/{charge_id}/editar").location == f"/faturas/{invoice_id}"
    receive(app, client, invoice_id, "100")
    assert charge() == (invoice_id, None)
    receive(app, client, invoice_id, "23", paid_on="2026-03-09")
    assert charge() == (invoice_id, date(2026, 3, 10))
    with app.app_context():
        payment_id = Payment.query.first().id
    client.post(f"/faturas/pagamentos/{payment_id}/apagar")
    assert charge() == (invoice_id, None)
    with app.app_context():
        for item in Payment.query:
            other = item.id
    client.post(f"/faturas/pagamentos/{other}/apagar")
    # A new price does not touch the invoiced period, and voiding the invoice gives the period back.
    post(app, client, invoice_id, "anular")
    with app.app_context():
        assert Charge.query.filter_by(invoice_id=None, paid_on=None).order_by(Charge.period_start).first().period_start == date(2026, 3, 10)


def test_a_price_change_leaves_the_invoiced_period_alone(books):
    app, _ids, first, _second = books
    admin, client = login(app, "admin"), login(app, "finance")
    plan_id, = add(app, Plan(name="Base", monthly_cents=10000))
    subscription_id = subscribe(admin, plan_id, first)
    with app.app_context():
        charge = Charge.query.order_by(Charge.period_start.desc()).first()
        charge_id, start = charge.id, charge.period_start
    register(client, first, pagamento=charge_id, issued_on="2026-03-10", due_on="2026-05-09")
    response = admin.get(f"/subscricoes/{subscription_id}/alterar")
    assert response.status_code == 200 and f'value="{start.isoformat()}"' not in response.text


# ── Two people at the same time ──

def test_simultaneous_payments_never_pass_the_total(books):
    app, _ids, first, _second = books
    clients = [login(app, "finance"), login(app, "admin")]
    invoice_id = register(clients[0], first)
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
    barrier, statuses, current = threading.Barrier(2), [], version(app, Invoice, invoice_id)

    def pay(client):
        barrier.wait()
        statuses.append(client.post(f"/faturas/{invoice_id}/pagamentos", data={"version": current, "kind": "recebido", "amount": "123", "paid_on": "2026-03-10", "note": ""}).status_code)

    threads = [threading.Thread(target=pay, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses)[0] == 302 and sorted(statuses)[1] in (400, 409)
    with app.app_context():
        assert Payment.query.count() == 1 and db.session.get(Invoice, invoice_id).balance_cents == 0


def test_voiding_invoiced_charge_and_editing_subscription_do_not_deadlock(books):
    from app.models import Plan, Subscription, SubscriptionChange

    app, ids, first, _second = books
    with app.app_context():
        if db.engine.dialect.name != "postgresql":
            pytest.skip("Needs simultaneous connections")
        plan = Plan(name="Plano Race", monthly_cents=10000)
        sub = Subscription(organisation_id=first, term_months=12, notice_days=30, payment_days=15, charged_until=date(2026, 4, 15))
        db.session.add_all([plan, sub])
        db.session.flush()
        db.session.add(SubscriptionChange(subscription_id=sub.id, action=SubscriptionChange.START, effective_on=date(2026, 1, 1),
                                          plan_id=plan.id, quantity=1, unit_cents=10000, discount_points=0, interval="mensal",
                                          amount_cents=10000, actor_id=ids["admin"]))
        inv = Invoice(number="FT-RACE/1", organisation_id=first, subscription_id=sub.id, issued_on=date(2026, 2, 1), due_on=date(2026, 2, 20),
                      net_cents=10000, vat_rate="23", vat_cents=2300, total_cents=12300)
        db.session.add(inv)
        db.session.flush()
        db.session.add(Charge(subscription_id=sub.id, period_start=date(2026, 2, 1), period_end=date(2026, 2, 28),
                              due_on=date(2026, 2, 16), amount_cents=10000, invoice_id=inv.id))
        db.session.commit()
        sub_id, inv_id = sub.id, inv.id
    clients, barrier, statuses, errors = [login(app, "finance"), login(app, "admin")], threading.Barrier(2), [], []

    def run(fn):
        try:
            barrier.wait(timeout=10)
            statuses.append(fn())
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [
        threading.Thread(target=run, args=(lambda: clients[0].post(f"/faturas/{inv_id}/anular", data={"version": 1}).status_code,)),
        threading.Thread(target=run, args=(lambda: clients[1].post(
            f"/subscricoes/{sub_id}/editar", data={"term_months": "12", "notice_days": "30", "payment_days": "30", "version": 1}).status_code,)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert errors == [] and sorted(statuses) == [302, 302]


# ── The customer's page ──

def test_customer_page_shows_invoices_only_to_finance(books):
    app, ids, first, second = books
    client = login(app, "finance")
    invoice_id = register(client, first)
    receive(app, client, invoice_id, "23")
    page = login(app, "admin").get(f"/organizacoes/{first}").text
    assert "FT 2026/1" in page and "registou um pagamento" in page
    page = login(app, "seller").get(f"/organizacoes/{first}").text
    assert "FT 2026/1" not in page and "registou um pagamento" not in page and "Faturas" not in page
    # Merging moves the invoices too.
    admin = login(app, "admin")
    response = admin.post(f"/organizacoes/{second}/juntar", data={"other_id": first, "version": version(app, Organisation, second), "other_version": version(app, Organisation, first), "confirmed": "1"})
    assert response.status_code == 302, response.text
    with app.app_context():
        assert db.session.get(Invoice, invoice_id).organisation_id == second
        assert User.query.count() == 6


def test_finance_can_invoice_open_charge_of_archived_former_customer(books):
    from datetime import datetime, timezone
    from app.models import Plan, Subscription, SubscriptionChange

    app, ids, first, _second = books
    with app.app_context():
        plan = Plan(name="Plano Antigo", monthly_cents=10000)
        sub = Subscription(organisation_id=first, term_months=12, notice_days=30, payment_days=30, charged_until=date(2026, 4, 15))
        db.session.add_all([plan, sub])
        db.session.flush()
        db.session.add_all([
            SubscriptionChange(subscription_id=sub.id, action=SubscriptionChange.START, effective_on=date(2026, 1, 1),
                               plan_id=plan.id, quantity=1, unit_cents=10000, discount_points=0, interval="mensal",
                               amount_cents=10000, actor_id=ids["admin"]),
            SubscriptionChange(subscription_id=sub.id, action=SubscriptionChange.CANCEL, effective_on=date(2026, 2, 1),
                               plan_id=plan.id, quantity=1, unit_cents=10000, discount_points=0, interval="mensal",
                               amount_cents=0, actor_id=ids["admin"]),
        ])
        charge = Charge(subscription_id=sub.id, period_start=date(2026, 1, 1), period_end=date(2026, 1, 31), due_on=date(2026, 1, 31), amount_cents=10000)
        db.session.add(charge)
        db.session.get(Organisation, first).archived_at = datetime(2026, 2, 15, tzinfo=timezone.utc)
        db.session.commit()
        charge_id = charge.id
    client = login(app, "finance")
    page = client.get(f"/faturas/nova?pagamento={charge_id}")
    assert page.status_code == 200 and f'value="{first}"' in page.text
    res = client.post(f"/faturas/nova?pagamento={charge_id}", data={
        "number": "FT-ANTIGO/1", "organisation_id": first, "issued_on": "2026-03-01", "due_on": "2026-03-31",
        "net": "100", "vat_rate": "23", "note": "",
    })
    assert res.status_code == 302, res.text
    with app.app_context():
        inv = Invoice.query.filter_by(number="FT-ANTIGO/1").one()
        assert inv.organisation_id == first and db.session.get(Charge, charge_id).invoice_id == inv.id
