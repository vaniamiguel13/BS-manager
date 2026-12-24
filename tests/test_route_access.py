"""Who may open or send each address. A new address fails here until it is given a rule."""
import re
from urllib.parse import urlsplit

import pytest

from app import db, models
from app.models import AreaAccess, User
from app.utils import today

from test_resilience import PASSWORD_HASH, login
from test_sample_data import demo, run  # noqa: F401

AREAS = ("comercial", "financas", "pessoas")
SEES = {area: {f"{area}-ver", f"{area}-editar", "admin"} for area in AREAS}
EDITS = {area: {f"{area}-editar", "admin"} for area in AREAS}
SIGNED_IN = {"plain", "admin"}.union(*SEES.values())  # "plain" has no area, answers to nobody and leads nobody
WHO = {
    "anyone, signed in or not": {"signed out", *SIGNED_IN},
    "everyone signed in": SIGNED_IN,
    **{f"sees {area}": SEES[area] for area in AREAS},
    **{f"edits {area}": EDITS[area] for area in AREAS},
    "sees comercial or financas": SEES["comercial"] | SEES["financas"],
    "edits comercial or financas": EDITS["comercial"] | EDITS["financas"],
    "administrators only": {"admin"},
    "administrators, on a record of someone else": {"admin"},
    "nobody without the secret in its address": set(),
    "only the person": set(),
}
RULES = {
    "anyone, signed in or not": """
        GET
            /health/ready
        GET+POST
            /entrar/<token>  /login
        POST
            /language""",
    "everyone signed in": """
        GET
            /  /a-fazer/  /calendario/  /calendario/evento/<int:event_id>  /calendario/eventos  /comentarios/  /despesas/  /documentos/
            /documentos/<int:document_id>  /equipa/  /equipa/<int:user_id>  /equipa/avisos  /escritorio/  /ferias/  /ferias/feriados  /ferias/mapa  /notificacoes/
            /novidades  /perfil/copia  /pesquisar/  /picagens/  /picagens/exportar  /picagens/folha  /picagens/saldo  /projetos/  /projetos/carga  /tarefas/
            /tarefas/exportar
        GET+POST
            /a-fazer/nova  /calendario/evento/novo  /calendario/subscrever  /comentarios/novo  /despesas/deslocacao  /despesas/nova  /equipa/os-meus-dados
            /inicio/cartoes  /login/codigo  /notificacoes/escolher  /perfil  /perfil/dois-passos  /picagens/pedir  /projetos/novo  /tarefas/nova  /tarefas/semana
        POST
            /a-fazer/temporizador/parar  /calendario/evento  /calendario/subscrever/terminar  /documentos/<int:document_id>/confirmar  /escritorio/dia
            /escritorio/habituais  /ferias/pedir  /ferias/prever  /filtros/  /notificacoes/lidas  /novidades/experimentadas  /perfil/sessoes  /picagens/entrada  /picagens/folha/confirmar
            /picagens/saida
        GET
            /documentos/<int:document_id>/ficheiro/<int:number>""",
    "sees comercial": """
        GET
            /oportunidades/  /oportunidades/relatorio  /organizacoes/  /organizacoes/<int:organisation_id>  /organizacoes/exportar
            /organizacoes/ficheiros/<int:item_id>""",
    "edits comercial": """
        GET
            /organizacoes/importar/modelo
        GET+POST
            /oportunidades/<int:opportunity_id>/editar  /oportunidades/nova  /organizacoes/<int:organisation_id>/contactos/novo
            /organizacoes/<int:organisation_id>/editar  /organizacoes/<int:organisation_id>/ficheiros/novo  /organizacoes/<int:organisation_id>/juntar
            /organizacoes/<int:organisation_id>/passos/novo  /organizacoes/<int:organisation_id>/pilotos/novo  /organizacoes/<int:organisation_id>/registos
            /organizacoes/contactos/<int:contact_id>/editar  /organizacoes/importar  /organizacoes/nova  /organizacoes/passos/<int:step_id>/editar
            /organizacoes/pilotos/<int:pilot_id>/editar  /subscricoes/<int:subscription_id>/<any(alterar,converter,pausar,retomar,cancelar):step>
            /subscricoes/<int:subscription_id>/editar  /subscricoes/nova  /subscricoes/planos/<int:plan_id>/editar  /subscricoes/planos/novo
        POST
            /oportunidades/<int:opportunity_id>/fase  /organizacoes/<int:organisation_id>/arquivar  /organizacoes/contactos/<int:contact_id>/apagar
            /organizacoes/ficheiros/<int:item_id>/apagar  /organizacoes/passos/<int:step_id>/concluir  /subscricoes/<int:subscription_id>/apagar
            /subscricoes/<int:subscription_id>/desfazer  /subscricoes/<int:subscription_id>/renovacao  /subscricoes/planos/<int:plan_id>/arquivar""",
    "sees financas": """
        GET
            /despesas/<int:expense_id>  /despesas/<int:expense_id>/documento  /despesas/empresa  /despesas/empresa/exportar  /faturas/  /faturas/<int:invoice_id>
            /faturas/<int:invoice_id>/documento  /faturas/exportar  /financas/  /financas/banco  /financas/categorias  /financas/contabilista
            /financas/deslocacoes  /financas/financiamentos  /financas/financiamentos/<int:grant_id>  /financas/orcamentos  /financas/recorrentes
            /projetos/resultados""",
    "edits financas": """
        GET+POST
            /despesas/<int:expense_id>/classificar  /despesas/empresa/<int:expense_id>/editar  /despesas/empresa/nova  /faturas/<int:invoice_id>/editar
            /faturas/nova  /financas/banco/importar  /financas/categorias/<int:category_id>/editar  /financas/categorias/nova
            /financas/deslocacoes/<int:rate_id>/editar  /financas/deslocacoes/nova  /financas/financiamentos/<int:grant_id>/editar
            /financas/financiamentos/<int:grant_id>/prazos/novo  /financas/financiamentos/<int:grant_id>/rubricas/nova  /financas/financiamentos/novo
            /financas/orcamentos/<int:budget_id>/editar  /financas/orcamentos/novo  /financas/prazos/<int:deadline_id>/editar
            /financas/recorrentes/<int:cost_id>/editar  /financas/recorrentes/nova  /financas/rubricas/<int:line_id>/editar
        POST
            /despesas/<int:expense_id>/cancelar  /despesas/<int:expense_id>/pagamento  /faturas/<int:invoice_id>/anular  /faturas/<int:invoice_id>/apagar
            /faturas/<int:invoice_id>/pagamentos  /faturas/pagamentos/<int:payment_id>/apagar  /financas/banco/<int:line_id>/conferir
            /financas/banco/<int:line_id>/desligar  /financas/banco/<int:line_id>/ignorar  /financas/categorias/<int:category_id>/arquivar
            /financas/deslocacoes/<int:rate_id>/arquivar  /financas/financiamentos/<int:grant_id>/arquivar  /financas/orcamentos/<int:budget_id>/apagar
            /financas/prazos/<int:deadline_id>/concluir
        POST
            /despesas/<int:expense_id>/decidir""",
    "sees pessoas": """
        GET
            /equipa/prazos  /equipamento/  /equipamento/<int:equipment_id>  /ferias/comprovativos/<int:document_id>
        GET
            /equipa/formacao/<int:training_id>/ficheiro""",
    "edits pessoas": """
        GET+POST
            /documentos/<int:document_id>/editar  /documentos/novo  /equipa/<int:user_id>/ficha  /equipa/<int:user_id>/formacao/nova
            /equipa/<int:user_id>/listas/<any(entrada,saida):kind>  /equipa/avisos/<int:item_id>/editar  /equipa/avisos/novo
            /equipa/formacao/<int:training_id>/editar  /equipamento/<int:equipment_id>/editar  /equipamento/novo
        POST
            /documentos/<int:document_id>/arquivar  /equipa/avisos/<int:item_id>/apagar  /equipa/formacao/<int:training_id>/apagar
            /equipa/listas/<int:checklist_id>/apagar  /equipa/passos/<int:step_id>  /equipamento/<int:equipment_id>/abater  /equipamento/<int:equipment_id>/apagar
            /equipamento/<int:equipment_id>/entregar  /equipamento/<int:equipment_id>/receber""",
    "sees comercial or financas": """
        GET
            /subscricoes/  /subscricoes/<int:subscription_id>  /subscricoes/pagamentos  /subscricoes/pagamentos/exportar  /subscricoes/planos
            /subscricoes/receita""",
    "edits comercial or financas": """
        GET+POST
            /subscricoes/pagamentos/<int:charge_id>/editar
        POST
            /subscricoes/pagamentos/<int:charge_id>/recebido""",
    "administrators only": """
        GET
            /admin/utilizadores  /admin/utilizadores/importar/modelo  /admin/utilizadores/ligacoes  /gestao/dados-pessoais  /gestao/historico  /gestao/semana
            /picagens/<int:session_id>/historico  /picagens/equipa
        GET+POST
            /admin/utilizadores/<int:user_id>  /admin/utilizadores/importar  /admin/utilizadores/novo  /ferias/feriados/<int:holiday_id>  /ferias/feriados/novo
            /ferias/transitar  /gestao/dados-pessoais/<int:user_id>/anonimizar  /gestao/definicoes  /picagens/<int:session_id>/apagar
            /picagens/<int:session_id>/editar  /picagens/nova  /projetos/<int:project_id>/juntar
        POST
            /admin/utilizadores/<int:user_id>/dois-passos  /admin/utilizadores/<int:user_id>/ligacao  /ferias/feriados/<int:holiday_id>/apagar
            /ferias/feriados/limite  /picagens/equipa/fechar
        GET
            /gestao/dados-pessoais/copia
        POST
            /picagens/folha/fechar  /picagens/folha/reabrir""",
    "administrators, on a record of someone else": """
        GET
            /a-fazer/<int:task_id>  /ferias/<int:leave_id>/historico  /picagens/equipa/exportar  /projetos/<int:project_id>
        GET+POST
            /a-fazer/<int:task_id>/editar  /calendario/evento/<int:event_id>/editar  /projetos/<int:project_id>/editar  /projetos/<int:project_id>/marcos/novo
            /projetos/marcos/<int:milestone_id>/editar  /tarefas/<int:task_id>/editar
        POST
            /a-fazer/<int:task_id>/apagar  /a-fazer/<int:task_id>/comentarios  /a-fazer/<int:task_id>/estado  /a-fazer/<int:task_id>/pontos
            /a-fazer/<int:task_id>/temporizador  /a-fazer/comentarios/<int:comment_id>/apagar  /a-fazer/pontos/<int:item_id>  /a-fazer/pontos/<int:item_id>/apagar
            /calendario/evento/<int:event_id>/apagar  /calendario/evento/<int:event_id>/dia  /comentarios/<int:feedback_id>/rever  /ferias/<int:leave_id>/cancelar
            /ferias/<int:leave_id>/rever  /ferias/comprovativos/<int:document_id>/apagar  
            /organizacoes/registos/<int:activity_id>/apagar  /picagens/pedidos/<int:request_id>/rever  /projetos/<int:project_id>/apagar
            /projetos/marcos/<int:milestone_id>/apagar  /projetos/marcos/<int:milestone_id>/concluir  /tarefas/<int:task_id>/apagar
        POST
            /ferias/<int:leave_id>/comprovativos""",
    "nobody without the secret in its address": """
        GET
            /calendario/ics/<token>.ics""",
    "only the person": """
        GET+POST
            /despesas/<int:expense_id>/deslocacao  /despesas/<int:expense_id>/editar  /picagens/<int:session_id>/pedir
        POST
            /calendario/evento/<int:event_id>/resposta  /filtros/<int:filter_id>/apagar  /picagens/pedidos/<int:request_id>/cancelar""",
}

# The model behind an address, where its name does not say it.
MODELS = {
    "activity_id": "Activity", "category_id": "ExpenseCategory", "checklist_id": "StaffChecklist", "comment_id": "TaskComment", "cost_id": "RecurringCost",
    "deadline_id": "GrantDeadline", "filter_id": "SavedFilter", "holiday_id": "CompanyHoliday", "leave_id": "LeaveRequest", "rate_id": "TravelRate",
    "request_id": "AttendanceRequest", "session_id": "WorkSession",
    "/tarefas/ task_id": "TaskEntry", "/a-fazer/pontos/ item_id": "ChecklistItem", "/organizacoes/ficheiros/ item_id": "OrganisationFile",
    "/equipa/avisos/ item_id": "Announcement", "/equipa/passos/ step_id": "StaffStep", "/organizacoes/passos/ step_id": "FollowUp",
    "/financas/banco/ line_id": "BankLine", "/financas/rubricas/ line_id": "GrantLine", "/ferias/comprovativos/ document_id": "LeaveDocument",
}
OWNERS = ("user_id", "person_id", "created_by_id", "author_id", "owner_id", "assignee_id")


def rules():
    """Every address and method with the accounts that may use it."""
    for who, text in RULES.items():
        methods = ()
        for word in text.split():
            if word.startswith("/"):
                yield from ((method, word, WHO[who]) for method in methods)
            else:
                methods = word.split("+")


def test_every_address_has_exactly_one_rule(database_url):
    from app import create_app
    app = create_app({"TESTING": True, "SECRET_KEY": "x" * 40, "SQLALCHEMY_DATABASE_URI": database_url})
    there = [(method, rule.rule.replace(" ", "")) for rule in app.url_map.iter_rules() for method in rule.methods & {"GET", "POST"} if rule.endpoint not in ("static", "auth.logout")]
    listed = [(method, address) for method, address, _ in rules()]
    assert set(listed) ^ set(there) == set() and len(listed) == len(set(listed))


def example(model, address, admin):
    """A record this address accepts, and of someone else where there is one."""
    found = model.query.order_by(model.id)
    if model is models.Document:
        found = found.filter_by(user_id=None)
    elif model is models.Expense:
        found = found.filter_by(kind=model.COMPANY) if "/empresa/" in address or address.endswith("/cancelar") else found.filter_by(status=model.PENDING)
    elif model is models.LeaveRequest and address.endswith("/comprovativos"):
        found = found.filter_by(kind=model.MEDICAL)
    return found.filter(*(getattr(model, owner) != admin for owner in OWNERS if model is not models.Document and hasattr(model, owner))).first() or found.first()


@pytest.fixture
def visitors(demo):  # noqa: F811
    """One client for each kind of account and an example record for every address, none of which is theirs."""
    app, ids = demo
    assert run(app).exit_code == 0
    with app.app_context():
        admin = ids["admin"]
        for name in SIGNED_IN - {"admin"}:
            area, _, level = name.partition("-")
            db.session.add(User(name=name, email=name + "@example.invalid", password_hash=PASSWORD_HASH, areas=[AreaAccess(area=area, level=level)] if level else []))
        person = User.query.filter_by(email="marta@sample.invalid").one()
        paper = models.StoredFile(name="exemplo.pdf", content_type="application/pdf", size=3, data=b"PDF", uploaded_by_id=person.id)
        medical = models.LeaveRequest.query.filter_by(kind=models.LeaveRequest.MEDICAL).first()
        db.session.add(models.LeaveDocument(leave_id=medical.id, file=paper))
        models.Training.query.first().file = paper
        models.Document.query.first().editions[0].file = paper
        db.session.add(models.SavedFilter(user_id=person.id, page="tarefas", name="Exemplo", filters="estado=curso"))
        db.session.commit()
        records = {}
        for rule in app.url_map.iter_rules():
            for name in rule.arguments:
                key = next((key for key in MODELS if key.endswith(" " + name) and rule.rule.startswith(key.split()[0])), name)
                model = getattr(models, MODELS.get(key) or "".join(part.title() for part in name.removesuffix("_id").split("_")), None)
                if model is None:
                    continue
                records[rule.rule, name] = example(model, rule.rule, admin).id
        records.update({(rule, "user_id"): person.id for rule, name in [*records] if name == "user_id"})
        records["person"] = person.id
    yield app, {"signed out": app.test_client(), **{name: login(app, name) for name in SIGNED_IN}}, records


def address(rule, records):
    def value(match):
        choice, name = match.groups()
        return choice or str(records.get((rule, name), 1))
    return re.sub(r"<(?:any\((\w+)[^>]*:|[^:>]*:)?(\w+)>", value, rule)


def refused(response):
    return response.status_code in (403, 404) or response.status_code == 302 and urlsplit(response.location).path == "/login"


def test_each_address_refuses_everyone_else(visitors):
    app, clients, records = visitors
    wrong = []
    for method, rule, allowed in rules():
        for name, client in clients.items():
            if name not in allowed:
                response = client.open(address(rule, records), method=method)
                if not refused(response):
                    wrong.append((method, rule, name, response.status_code))
                response.close()
    assert not wrong, "\n".join(map(str, wrong))


def test_each_address_lets_in_the_people_it_is_for(visitors):
    app, clients, records = visitors
    person = {"user": records["person"], "month": f"{today():%Y-%m}"}
    sends = {"/gestao/dados-pessoais/copia": {"query_string": {"pessoa": person["user"]}}, "/picagens/folha/fechar": {"data": person}, "/picagens/folha/reabrir": {"data": person}}
    wrong = []
    # What deletes goes last, so that the others still find their records. One person sends each form: the first of those with the least access.
    for method, rule, allowed in sorted(rules(), key=lambda item: (item[0] == "POST", item[1].endswith("/apagar"))):
        for name in sorted(allowed, key=lambda name: (name == "admin", name))[:None if method == "GET" else 1]:
            response = clients[name].open(address(rule, records), method=method, **sends.get(rule, {}))
            if refused(response) or response.status_code >= 500:
                wrong.append((method, rule, name, response.status_code))
            response.close()
    assert not wrong, "\n".join(map(str, wrong))
