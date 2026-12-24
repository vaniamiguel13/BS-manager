"""Invented people and records for a demo. Running it again adds only what is missing up to today."""
from datetime import datetime, time, timedelta
import random
import secrets
from types import SimpleNamespace

from . import db, history
from .attendance_time import local_to_utc, to_local, utc_now
from .holidays import holidays
from .models import (Activity, AreaAccess, AttendanceRequest, BankLine, Budget, Contact, Event, Expense, Feedback, FollowUp, Grant, GrantDeadline,
                     GrantLine, Invoice, LeaveRequest, Opportunity, Organisation, OrganisationFile, OrganisationTag, Payment, Pilot, Plan,
                     RecurringCost, StoredFile, Subscription, SubscriptionChange, TaskEntry, TravelRate, User, WorkSession)
from .money import edit_money, vat_added, vat_within
from .services import attendance, attendance_requests, bank, expenses, invoices, leave, subscriptions
from .utils import today

DOMAIN = "@sample.invalid"
HISTORY = timedelta(days=45)

# Address, name, calendar colour, projects, access by area.
PEOPLE = (
    ("ines", "Inês Falcão", "#0f766e", ("Website", "Comunicação"), {"comercial": "editar"}),
    ("rui", "Rui Tavares", "#b45309", ("Plataforma", "Testes"), {}),
    ("marta", "Marta Quintela", "#7c3aed", ("Plataforma", "Interface"), {}),
    ("tiago", "Tiago Bessa", "#be123c", ("Dados", "Plataforma"), {"financas": "ver"}),
    ("sofia", "Sofia Abrantes", "#1d4ed8", ("Investigação", "Dados"), {"pessoas": "editar"}),
    ("andre", "André Vilaça", "#4d7c0f", ("Infraestrutura", "Testes"), {}),
)
TASKS = ("Rever o plano da semana", "Corrigir erros reportados", "Preparar a apresentação", "Escrever documentação",
         "Testar a nova versão", "Reunião de acompanhamento", "Atualizar as páginas", "Analisar resultados")
# Person, type, first day counted from today, last day, reason, approved.
ABSENCES = (
    ("ines", "teletrabalho", -2, 12, "", True),
    ("rui", "ferias", 5, 9, "Viagem em família", True),
    ("marta", "baixa", 0, 1, "Consulta", True),
    ("tiago", "ferias", 16, 20, "", False),
    ("sofia", "teletrabalho", -1, 6, "", True),
    ("andre", "formacao", 8, 9, "Curso de segurança", False),
)
# Title, days from today, start hour, length in hours.
EVENTS = (("Reunião de equipa", 1, 10, 1), ("Demonstração interna", 3, 15, 1), ("Planeamento do mês", 7, 9, 2))
FEEDBACK = (
    ("marta", "problema", "/picagens/", "No telemóvel demorei a encontrar o botão para pedir uma correção."),
    ("tiago", "ideia", "/tarefas/", "Gostava de repetir as tarefas da semana passada com um só clique."),
)

# Name, type, country, address, tags, responsible person, contacts (name, role), created how many days ago.
ORGANISATIONS = (
    ("Hospital da Serra Alta", "cliente", "PT", "Avenida do Mirante, 12, Serra Alta", ("hospital público", "norte"), "ines",
     (("Teresa Valadão", "Direção de Radiologia"), ("Hugo Penedo", "Compras")), 420),
    ("Centro de Diagnóstico Marés Vivas", "potencial", "PT", "Rua da Foz, 3, Marés Vivas", ("clínica privada",), "ines",
     (("Leonor Sardinha", "Direção clínica"),), 95),
    ("Clínica do Vale Novo", "potencial", "PT", "Largo do Chafariz, 8, Vale Novo", ("clínica privada", "centro"), "ines",
     (("Duarte Meireles", "Gerência"),), 80),
    ("Hospital Santa Aurélia", "potencial", "PT", "Estrada Nova, 210, Santa Aurélia", ("hospital público", "sul"), None,
     (("Clara Bettencourt", "Informática"), ("Nuno Alvarenga", "Radiologia")), 60),
    ("Radiología Monte Azul", "potencial", "ES", "Calle del Faro, 41, Monte Azul", ("internacional",), "ines",
     (("Elena Rubial", "Dirección"),), 50),
    ("Unidade de Saúde Ribeira Clara", "cliente", "PT", "Praça da Ribeira, 1, Ribeira Clara", ("centro",), None,
     (("Sílvia Rebordão", "Coordenação"),), 300),
    ("Fundação Passo Largo", "parceiro", "PT", "Rua das Tílias, 55, Passo Largo", ("investigação",), "ines",
     (("Óscar Tavira", "Projetos"),), 200),
    ("Nuvem Costeira, Lda.", "fornecedor", "PT", "Parque Tecnológico, Lote 9, Costeira", (), None, (), 150),
)
# Organisation, title, stage, value in euros, expected or closed days from today, reason lost.
OPPORTUNITIES = (
    (0, "Renovação anual", "ganho", 18000, -40, None),
    (0, "Mais dois postos de leitura", "proposta", 7500, 25, None),
    (1, "Rastreio na unidade central", "demonstracao", 12000, 45, None),
    (2, "Leitura assistida", "contactado", 6400, 70, None),
    (3, "Piloto com a Radiologia", "piloto", 24000, 100, None),
    (4, "Entrada em Espanha", "novo", 30000, 150, None),
    (5, "Contrato inicial", "ganho", 9600, -200, None),
    (5, "Integração com o arquivo de imagem", "perdido", 5000, -75, "orcamento"),
    (2, "Formação da equipa", "perdido", 1800, -20, "momento"),
)
# Organisation, type, days ago, what was said.
ACTIVITIES = (
    (0, "reuniao", 6, "Reunião de acompanhamento. Pediram uma proposta para mais dois postos."),
    (0, "email", 20, "Enviado o resumo da utilização do trimestre."),
    (1, "chamada", 3, "Querem ver uma demonstração com a equipa clínica."),
    (1, "nota", 2, "Preferem reuniões à quinta-feira de manhã."),
    (3, "reuniao", 12, "Definidos os critérios de sucesso do piloto."),
    (4, "email", 9, "Primeiro contacto. Pediram informação em espanhol."),
    (5, "chamada", 41, "Tudo a funcionar. Voltar a falar antes da renovação."),
)
STEPS = ((0, "Enviar a proposta dos dois postos", 1, "ines"), (1, "Marcar a demonstração", -2, "ines"), (3, "Rever os resultados intermédios", 5, "ines"))
# Name, description, price in euros per month, quarter and year.
PLANS = (
    ("Essencial", "Um posto de leitura e apoio por email.", 290, 840, 3200),
    ("Profissional", "Postos partilhados, relatórios e apoio telefónico.", 690, 1980, 7600),
    ("Arquivo de imagem", "Ligação ao arquivo do hospital.", 120, None, None),
)
# Organisation, plan, billing, quantity, discount in %, started how many days ago, trial length in days, then what changed
# afterwards: action, period number, quantity, reason.
SUBSCRIPTIONS = (
    (0, 1, "mensal", 2, 10, 340, None, (("alteracao", 6, 3, "Mais um posto de leitura."),)),
    (5, 0, "trimestral", 1, 0, 200, None, ()),
    (1, 0, "mensal", 1, 0, 21, 30, ()),
    (2, 2, "mensal", 1, 0, 150, None, (("cancelamento", 3, 1, "Vão mudar de arquivo de imagem."),)),
)
# The organisation that pays late, so there is something to follow up.
LATE_PAYER = 5
# Organisation, issued how many days ago, euros before VAT, note, payments (days after the invoice, percent).
INVOICES = (
    (0, 75, 1500, "Formação da equipa de radiologia", ((28, 100),)),
    (5, 48, 980, "Instalação e configuração", ((25, 50),)),
    (0, 12, 640, "Dia adicional de apoio", ()),
)
# Description, supplier, category, project, days ago, euros with VAT, VAT rate, days until due (None when paid), grant line.
COSTS = (
    ("Portátil para desenvolvimento", "Loja Bits & Peças", "equipamento", "Plataforma", 64, 1390, "23", None, "Equipamento"),
    ("Servidor de testes, 3 meses", "Nuvem Atlântica", "software", "Plataforma", 41, 474, "23", None, "Serviços e software"),
    ("Stand na feira de saúde", "Eventos do Cais", "eventos", "Comunicação", 27, 1180, "23", None, None),
    ("Contabilidade do trimestre", "Contas Certas", "servicos", "", 18, 369, "23", 5, None),
    ("Auscultadores para a equipa", "Loja Bits & Peças", "equipamento", "", 33, 215, "23", -3, None),
)
# Person, description, supplier, category, project, days ago, cents with VAT, VAT rate, status, decision note.
CLAIMS = (
    ("rui", "Comboio para a demonstração", "Caminhos do Litoral", "deslocacoes", "Plataforma", 3, 3420, "6", "pendente", ""),
    ("tiago", "Livro de estatística", "Livraria do Largo", "formacao", "Dados", 9, 4890, "6", "pendente", ""),
    ("marta", "Almoço com o Hospital da Serra Alta", "Restaurante O Mirante", "refeicoes", "", 14, 6250, "13", "aprovada", ""),
    ("andre", "Teclado", "Loja Bits & Peças", "equipamento", "Infraestrutura", 22, 8900, "23", "rejeitada", "O equipamento é pedido à empresa. Fala comigo."),
)
# Description, supplier, category, euros with VAT, months ago.
RECURRING = (("Renda do escritório", "Imobiliária Pátio", "instalacoes", 615, 4), ("Alojamento da aplicação", "Nuvem Atlântica", "software", 148, 4))
BUDGETS = (("software", None, 1300), ("eventos", None, 1100), (None, "Plataforma", 6000))
GRANT_LINES = (("Equipamento", 4000), ("Serviços e software", 9000), ("Deslocações", 1500))
# What to deliver, days from today, already done.
GRANT_DEADLINES = (("Relatório de arranque", -110, True), ("Relatório intercalar", 18, False), ("Relatório final", 560, False))


class SampleDataError(RuntimeError):
    pass


def _people():
    people, created = {}, 0
    for key, name, color, _projects, areas in PEOPLE:
        user = User.query.filter_by(email=key + DOMAIN).first()
        if user is None:
            user = User(name=name, email=key + DOMAIN, color=color,
                        areas=[AreaAccess(area=area, level=level) for area, level in areas.items()])
            # Nobody knows this password. To sign in as this person, an administrator sets a new one.
            user.set_password(secrets.token_urlsafe(32))
            db.session.add(user)
            created += 1
        people[key] = user
    db.session.flush()
    return people, created


def _absences(admin, people, day):
    created = 0
    for key, kind, first, last, reason, approved in ABSENCES:
        user = people[key]
        if LeaveRequest.query.filter(LeaveRequest.user_id == user.id, LeaveRequest.kind == kind,
                                     LeaveRequest.end_date >= day).first():
            continue
        try:
            with db.session.begin_nested():
                record = leave.create(user.id, kind, day + timedelta(first), day + timedelta(last), reason)
                if approved:
                    leave.transition(admin, record, "aprovar")
            created += 1
        except leave.LeaveError:
            continue  # For example a holiday period, or a balance already used by earlier samples.
    return created


def _workdays(user, day):
    """Working days without a record since the last one, up to yesterday."""
    latest = WorkSession.query.filter_by(user_id=user.id).order_by(WorkSession.start.desc()).first()
    current = max(day - HISTORY, to_local(latest.start).date() + timedelta(1) if latest else day - HISTORY)
    weekdays = {int(value) for value in user.working_weekdays.split(",")}
    absences = [record for record in LeaveRequest.query.filter_by(user_id=user.id, status=LeaveRequest.APPROVED)
                if not record.is_remote]
    while current < day:
        if current.weekday() in weekdays and current not in holidays(current.year) and not any(a.overlaps(current, current) for a in absences):
            yield current
        current += timedelta(1)


def _work(user, projects, day):
    sessions = tasks = 0
    for current in _workdays(user, day):
        chance = random.Random(f"{user.email}:{current}")  # The same day always produces the same records.
        start = datetime.combine(current, time(8, 30)) + timedelta(minutes=chance.randrange(0, 60))
        lunch = datetime.combine(current, time(12, 30)) + timedelta(minutes=chance.randrange(0, 45))
        back = lunch + timedelta(minutes=chance.randrange(45, 75))
        end = datetime.combine(current, time(17, 15)) + timedelta(minutes=chance.randrange(0, 75))
        for begin, finish in ((start, lunch), (back, end)):
            record = WorkSession(user_id=user.id, start=local_to_utc(begin, fold=0), end=local_to_utc(finish, fold=0), note="")
            db.session.add(record)
            attendance.record_audit(record, user.id, "manual", "Dados de exemplo.", None)
            sessions += 1
        for title in chance.sample(TASKS, 2):
            db.session.add(TaskEntry(user_id=user.id, date=current, project=chance.choice(projects), title=title,
                                     hours=chance.choice((1.5, 2, 2.5, 3, 3.5))))
            tasks += 1
    return sessions, tasks


def _correction(user):
    """One request waiting for a decision: the employee stayed longer than recorded."""
    if AttendanceRequest.query.filter_by(user_id=user.id, status=AttendanceRequest.PENDING).first():
        return 0
    record = WorkSession.query.filter(WorkSession.user_id == user.id, WorkSession.end.is_not(None),
                                      WorkSession.voided_at.is_(None)).order_by(WorkSession.start.desc()).first()
    if record is None:
        return 0
    attendance_requests.propose(user.id, record.start, record.end + timedelta(minutes=30), record.note or "",
                                "Fiquei mais meia hora a terminar um teste.", record.id, record.version)
    return 1


def _document(text):
    """A one-page PDF, so the sample document opens like a real one."""
    page = f"BT /F1 20 Tf 60 760 Td ({text}) Tj ET".encode("latin-1", "replace")
    parts = (b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
             b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
             b"<< /Length %d >>\nstream\n%s\nendstream" % (len(page), page),
             b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    data, offsets = b"%PDF-1.4\n", []
    for number, part in enumerate(parts, 1):
        offsets.append(len(data))
        data += b"%d 0 obj\n%s\nendobj\n" % (number, part)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    return data + b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(parts) + 1, table, len(parts) + 1, len(data))


def _customers(admin, people, day):
    """Organisations with everything a sale goes through. Repeating only plans new steps when none are left."""
    created, by_index = 0, {}

    def moment(days_ago, hour=11):
        return local_to_utc(datetime.combine(day - timedelta(days_ago), time(hour)), fold=0)

    for index, (name, kind, country, address, tags, owner, contacts, age) in enumerate(ORGANISATIONS):
        organisation = Organisation.query.filter_by(name=name).first()
        if organisation is None:
            organisation = Organisation(created_at=moment(age), tag_rows=[OrganisationTag(tag=tag) for tag in tags])
            history.save(organisation, name=name, kind=kind, country=country, address=address, owner=people.get(owner))
            for number, (person, role) in enumerate(contacts):
                db.session.add(Contact(organisation_id=organisation.id, name=person, role=role, phone="",
                                       email=f"contacto{number + 1}@organizacao{index + 1}.invalid", do_not_contact=number == 1))
            by_index[index] = organisation
            created += 1
    if created == len(ORGANISATIONS):
        for index, title, stage, euros, offset, reason in OPPORTUNITIES:
            closed = stage in (Opportunity.WON, Opportunity.LOST)
            when = day + timedelta(offset)
            history.save(Opportunity(organisation_id=by_index[index].id, created_at=moment(max(1, 30 - offset))),
                         title=title, stage=stage, value_cents=euros * 100, owner=by_index[index].owner, lost_reason=reason,
                         closed_on=when if closed else None, expected_on=None if closed else when)
        for index, kind, days_ago, body in ACTIVITIES:
            db.session.add(Activity(organisation_id=by_index[index].id, kind=kind, happened_at=moment(days_ago), body=body, author_id=people["ines"].id))
        history.save(Pilot(organisation_id=by_index[3].id), title="Piloto na Radiologia", sites="Edifício principal\nUnidade de rastreio",
                     starts_on=day - timedelta(20), ends_on=day + timedelta(40), status="curso",
                     criteria="Leitura em menos de 24 horas em 90% dos dias e avaliação positiva da equipa.")
        for index, name, kind, days in ((0, "contrato-exemplo.pdf", "contrato", 21), (5, "confidencialidade-exemplo.pdf", "confidencialidade", 200)):
            data = _document("Documento de exemplo")
            stored = StoredFile(name=name, content_type="application/pdf", size=len(data), data=data, uploaded_by_id=people["ines"].id)
            db.session.add(OrganisationFile(organisation_id=by_index[index].id, file=stored, kind=kind, expires_on=day + timedelta(days)))
        start = datetime.combine(day + timedelta(4), time(11))
        db.session.add(Event(title="Demonstração a um possível cliente", start=start, end=start + timedelta(hours=1),
                             created_by_id=people["ines"].id, organisation_id=by_index[1].id))
    organisations = {item.name: item for item in Organisation.query}
    for index, title, days, person in (*STEPS, (4, "Responder ao pedido de informação", 0, "admin")):
        organisation = organisations.get(ORGANISATIONS[index][0])
        assignee = admin if person == "admin" else people[person]
        if organisation and not organisation.archived_at and not FollowUp.query.filter(
                FollowUp.organisation_id == organisation.id, FollowUp.assignee_id == assignee.id, FollowUp.done_at.is_(None)).first():
            db.session.add(FollowUp(organisation_id=organisation.id, title=title, due_on=day + timedelta(days), assignee_id=assignee.id))
    return created


def _subscriptions(day):
    """Plans and agreements in every state. Repeating only records the payments that arrived meanwhile."""
    organisations = {item.name: item for item in Organisation.query}
    created = 0
    if not Plan.query.first():
        plans = []
        for name, description, *prices in PLANS:
            monthly, quarterly, yearly = (euros and euros * 100 for euros in prices)
            plans.append(Plan())
            history.save(plans[-1], name=name, description=description, monthly_cents=monthly, quarterly_cents=quarterly, yearly_cents=yearly)
        for index, plan, interval, quantity, discount, age, trial, later in SUBSCRIPTIONS:
            organisation, start = organisations.get(ORGANISATIONS[index][0]), day - timedelta(age)
            if organisation is None or organisation.archived_at:
                continue
            item = Subscription(organisation=organisation, trial_ends_on=start + timedelta(trial) if trial else None,
                                term_months=12, notice_days=30, payment_days=30)
            db.session.add(item)
            db.session.flush()
            terms = SimpleNamespace(plan=plans[plan], interval=interval, quantity=quantity, unit_cents=plans[plan].prices[interval], discount_points=discount * 100)
            subscriptions.add_change(item, SubscriptionChange.TRIAL if trial else SubscriptionChange.START, start, terms)
            for action, period, terms.quantity, reason in later:
                subscriptions.add_change(item, action, subscriptions.change_days(item, day)[period - 1], terms, reason)
            history.record("criou", item)
            created += 1
    for name in {ORGANISATIONS[row[0]][0] for row in SUBSCRIPTIONS}:
        for item in organisations[name].subscriptions if name in organisations else ():
            subscriptions.sync_charges(item, day)
            for charge in item.charges:
                patience = 100 if name == ORGANISATIONS[LATE_PAYER][0] else 0
                if not charge.settled and charge.due_on < day - timedelta(patience):
                    charge.paid_on = charge.due_on
    return created


def _paper(person, name, text):
    data = _document(text)
    return StoredFile(name=name, content_type="application/pdf", size=len(data), data=data, uploaded_by_id=person.id)


def _bill(admin, organisation, issued_on, net, note, charge=None):
    vat = vat_added(net, 23) if organisation.country == "PT" else 0
    invoice = Invoice(paid_cents=0, subscription=charge.subscription if charge else None)
    history.save(invoice, number=f"DEMO {issued_on.year}/{Invoice.query.count() + 1}", organisation=organisation, issued_on=issued_on,
                 due_on=max(issued_on, charge.due_on) if charge else issued_on + timedelta(30), net_cents=net, vat_rate="23" if vat else "0", vat_cents=vat,
                 total_cents=net + vat, note=note, file=_paper(admin, "fatura.pdf", f"Fatura fictícia: {note}"))
    if charge:
        invoices.link_charge(invoice, charge)
    return invoice


def _money(admin, people, day):
    """Invoices, costs, budgets, a grant and a bank statement that mostly agrees with them."""
    if Expense.query.first() or Invoice.query.first():
        return 0
    organisations = {item.name: item for item in Organisation.query}

    for index, age, euros, note, paid in INVOICES:
        organisation = organisations.get(ORGANISATIONS[index][0])
        if organisation is None:
            continue
        invoice = _bill(admin, organisation, day - timedelta(age), euros * 100, note)
        for after, percent in paid:
            invoices.add_payment(invoice, Payment.RECEIVED, invoice.issued_on + timedelta(after), invoice.total_cents * percent // 100, "", admin, day)
    # One period of the late subscription was invoiced and the others were not.
    late = organisations.get(ORGANISATIONS[LATE_PAYER][0])
    charge = next((item for agreement in (late.subscriptions if late else ()) for item in reversed(agreement.charges) if not item.settled), None)
    if charge:
        _bill(admin, late, min(day, charge.period_start), charge.amount_cents, "Subscrição", charge)

    grant = Grant()
    history.save(grant, name="Projeto Rastreio Mais Perto", funder="Agência fictícia para a inovação", reference="DEMO-0042", starts_on=day - timedelta(200), ends_on=day + timedelta(530),
                 note="Financiamento inventado para a demonstração.")
    lines = {}
    for name, euros in GRANT_LINES:
        lines[name] = GrantLine(grant_id=grant.id)
        history.save(lines[name], name=name, amount_cents=euros * 100)
    for title, offset, done in GRANT_DEADLINES:
        history.save(GrantDeadline(grant_id=grant.id, done_on=day + timedelta(offset) if done else None), title=title, due_on=day + timedelta(offset))

    def cost(description, supplier, category, project, age, cents, rate, **values):
        item = Expense(vat_rate=rate, vat_cents=vat_within(cents, int(rate)), **values)
        history.save(item, description=description, supplier=supplier, category=category, project=project, spent_on=day - timedelta(age), total_cents=cents)
        return item

    for description, supplier, category, project, age, euros, rate, due, line in COSTS:
        paid = due is None
        cost(description, supplier, category, project, age, euros * 100, rate, kind=Expense.COMPANY, status=Expense.APPROVED, person_id=admin.id, grant_line=lines.get(line),
             due_on=day - timedelta(age) if paid else day + timedelta(due), paid_on=day - timedelta(age) if paid else None, file=_paper(admin, "fatura.pdf", f"Fatura fictícia: {description}"))
    for key, description, supplier, category, project, age, cents, rate, status, note in CLAIMS:
        decided = status != Expense.PENDING
        cost(description, supplier, category, project, age, cents, rate, kind=Expense.CLAIM, status=status, person_id=people[key].id, decision_note=note,
             decided_by_id=admin.id if decided else None, decided_at=utc_now() if decided else None, file=_paper(people[key], "recibo.pdf", f"Recibo fictício: {description}"))
    # An invented amount, not a legal value.
    rate = TravelRate()
    history.save(rate, name="Viatura própria", unit="km", cents=30)
    cost("Serra Alta, instalação do piloto", "", "deslocacoes", "Plataforma", 6, 23400 * 30 // 100, "0", kind=Expense.TRAVEL, status=Expense.PENDING, person_id=people["ines"].id,
         travel_rate=rate, travel_units=23400, travel_cents=30)

    for description, supplier, category, euros, months in RECURRING:
        repeating = RecurringCost(created_by_id=admin.id)
        cents = euros * 100
        history.save(repeating, description=description, supplier=supplier, category=category, project="", total_cents=cents, vat_rate="23", vat_cents=vat_within(cents, 23), interval="mensal",
                     starts_on=subscriptions.add_months(day, -months, 1), ends_on=None, payment_days=8)
        expenses.refill(repeating, day)
        for item in Expense.query.filter(Expense.recurring_id == repeating.id, Expense.due_on < day):
            item.paid_on = item.due_on
    for category, project, euros in BUDGETS:
        history.save(Budget(), category=category, project=project, first_on=day.replace(month=1, day=1), last_on=day.replace(month=12, day=31), amount_cents=euros * 100)
    db.session.flush()

    # The statement of the last month: what was paid and received, and movements nobody has looked at yet.
    moved = [(item.paid_on, f"TRF {item.supplier or item.description}", -item.total_cents, item) for item in Expense.query.filter(Expense.paid_on >= day - timedelta(35))]
    moved += [(item.paid_on, f"TRF DE {item.invoice.organisation.name}", item.amount_cents, item) for item in Payment.query.filter(Payment.paid_on >= day - timedelta(35))]
    waiting = Invoice.query.filter(Invoice.paid_cents == 0).order_by(Invoice.issued_on.desc()).first()
    if waiting:
        moved.append((day - timedelta(1), f"TRF DE {waiting.organisation.name}", waiting.total_cents, None))
    moved += [(day - timedelta(4), "COMISSAO DE MANUTENCAO", -520, None), (day - timedelta(2), "COMPRA PAPELARIA CENTRAL", -3875, None)]
    moved.sort(key=lambda item: item[0])
    balance, rows = 1_850_000, ["Data;Descrição;Montante;Saldo"]
    for booked_on, description, cents, _record in moved:
        balance += cents
        rows.append(f"{booked_on};{description};{'-' if cents < 0 else ''}{edit_money(abs(cents))};{edit_money(balance)}")
    bank.save(bank.read_statement("\n".join(rows)), admin)
    for line, (_booked_on, _description, _cents, record) in zip(BankLine.query.order_by(BankLine.id), moved):
        if record is not None:
            bank.match(line, "expense" if isinstance(record, Expense) else "payment", record, admin, day)
    return Expense.query.count() + Invoice.query.count()


def fill():
    admin = User.query.filter_by(is_admin=True, active=True).order_by(User.id).first()
    if admin is None:
        raise SampleDataError("Create an administrator first: flask --app wsgi create-admin")
    day = today()
    people, accounts = _people()
    counts = {"new people": accounts, "absences": _absences(admin, people, day), "attendance records": 0, "work logs": 0}
    for key, _name, _color, projects, _areas in PEOPLE:
        sessions, tasks = _work(people[key], projects, day)
        counts["attendance records"] += sessions
        counts["work logs"] += tasks
    counts["correction requests"] = _correction(people["rui"])

    counts["organisations"] = _customers(admin, people, day)
    counts["subscriptions"] = _subscriptions(day)
    counts["invoices and expenses"] = _money(admin, people, day)

    ids = [user.id for user in people.values()]
    counts["events"] = counts["feedback"] = 0
    if not Event.query.filter(Event.created_by_id.in_(ids), Event.organisation_id.is_(None), Event.start >= datetime.combine(day, time.min)).first():
        for title, offset, hour, length in EVENTS:
            start = datetime.combine(day + timedelta(offset), time(hour))
            db.session.add(Event(title=title, start=start, end=start + timedelta(hours=length), created_by_id=people["ines"].id))
            counts["events"] += 1
    if not Feedback.query.filter(Feedback.user_id.in_(ids)).first():
        for key, kind, page, body in FEEDBACK:
            db.session.add(Feedback(user_id=people[key].id, kind=kind, page=page, body=body))
            counts["feedback"] += 1
    db.session.flush()
    return counts
