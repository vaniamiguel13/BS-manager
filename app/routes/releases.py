"""What changed in each release, with a link to the page where it can be tried."""
from datetime import date

from flask import Blueprint, abort, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db
from ..models import Preference
from ..services import notices
from ..services.attendance import lock_users

bp = Blueprint("releases", __name__)

# Newest first. Each item: title, explanation, page to open, and who sees it: everyone (empty), "admin", or a business
# area with ":editar" when it needs edit access.
RELEASES = (
    {"number": 10, "date": date(2026, 12, 24), "items": (
        ("Novidades por experimentar", "Marque aqui o que já experimentou e veja o que falta. Em cada uma pode deixar um comentário.", None, ""),
    )},
    {"number": 9, "date": date(2026, 12, 24), "items": (
        ("Entrada em dois passos", "Além da palavra-passe, um código do seu telemóvel. Ative-a no seu perfil e guarde os códigos de recuperação.", "auth.two_step_page", ""),
        ("Sessões abertas", "Os dispositivos onde tem a sessão iniciada, no seu perfil. Termine a de um computador que já não usa.", "auth.profile", ""),
        ("Os meus dados numa cópia", "Descarregue no seu perfil tudo o que a aplicação guarda sobre si.", "auth.profile", ""),
        ("Categorias de despesa", "Mude os nomes, acrescente as que faltam e arquive as que não usa.", "finance.categories", "financas:editar"),
        ("Definições", "O nome da empresa e os valores com que as contas, faturas e subscrições novas começam. Também mostra a última cópia de segurança.", "settings.index", "admin"),
        ("Importar pessoas", "Crie várias contas a partir de uma tabela. Cada pessoa escolhe a sua palavra-passe com uma ligação.", "admin.import_file", "admin"),
        ("Dados pessoais", "Até quando se guardam os dados de quem saiu, e como os apagar depois.", "settings.personal_data", "admin"),
    )},
    {"number": 8, "date": date(2026, 12, 24), "items": (
        ("Notificações", "O sino mostra os pedidos, as respostas, as tarefas, os convites e os prazos que são consigo. Escolha os tipos que quer receber.", "notices.index", ""),
        ("Pesquisar em tudo", "Procure uma pessoa, uma tarefa, um projeto, um documento ou uma página. Só encontra o que pode abrir.", "search.index", ""),
        ("Filtros guardados", "Filtre uma lista, dê um nome a esses filtros e volte a eles com um toque.", "todo.index", ""),
        ("Escolher cartões", "Esconda da página inicial os cartões que não usa.", "dashboard.choose", ""),
        ("Imprimir relatórios", "Os relatórios têm um botão para imprimir ou guardar em PDF, com a empresa, o período e a data.", "attendance.balance", ""),
        ("Relatório semanal", "A semana ao lado da anterior: horas, trabalho, vendas e dinheiro, e o que está por tratar.", "reports.week", "admin"),
        ("Histórico de alterações", "Quem mudou o quê e quando, em toda a aplicação, incluindo contas e acessos.", "reports.changes", "admin"),
    )},
    {"number": 7, "date": date(2026, 12, 24), "items": (
        ("Dias no escritório", "Trabalhar à distância é o normal, por isso só se marcam os dias em que vai ao escritório. Veja quem também vai.", "office.index", ""),
        ("Fazer pausa", "Pare para almoçar sem terminar o dia. As pausas aparecem na folha do mês.", "dashboard.index", ""),
        ("Folha do mês", "Horas previstas e trabalhadas, dia a dia. No fim do mês, confirme-a. Também a pode imprimir.", "attendance.sheet", ""),
        ("Saldo do ano", "As horas a mais ou a menos em cada mês, sem contar feriados nem ausências aprovadas.", "attendance.balance", ""),
        ("Mapa de ausências", "O ano inteiro numa página, para escolher férias sem coincidir com os colegas.", "leave.team_map", ""),
        ("Meio dia de ausência", "Peça só a manhã ou só a tarde. Numa baixa médica, junte o comprovativo, que só a área Pessoas consegue abrir.", "leave.index", ""),
        ("Eventos que se repetem", "Marque uma reunião semanal, convide colegas e veja quem vai. Pode cancelar só um dia.", "calendar.index", ""),
        ("Ver noutro calendário", "Um endereço privado para juntar este calendário ao Google Calendar ou ao Outlook.", "calendar.subscribe", ""),
        ("Horas da equipa", "O saldo e as horas extra de cada pessoa, e o fecho do mês depois de confirmado.", "attendance.team", "admin"),
        ("Feriados da empresa", "Acrescente o feriado municipal ou uma ponte, e o número de pessoas fora a partir do qual quer um aviso.", "leave.holidays", "admin"),
        ("Dias transitados", "Os dias de férias que passam para o ano seguinte, e até quando podem ser gozados.", "leave.carryover", "admin"),
    )},
    {"number": 6, "date": date(2026, 12, 24), "items": (
        ("Equipa", "Quem é quem: função, departamento, contactos e a quem cada pessoa responde.", "people.index", ""),
        ("Os meus dados", "Escreva o seu telefone e um contacto de emergência. Se quiser, partilhe o aniversário com a equipa.", "people.edit_own", ""),
        ("Documentos", "As políticas da empresa num só sítio. Algumas pedem que confirme que as leu.", "documents.index", ""),
        ("Formação e certificados", "Guarde os seus na sua ficha. O aviso aparece 60 dias antes de deixarem de ser válidos.", "people.index", ""),
        ("Quem decide as férias", "A pessoa a quem alguém responde passa a decidir as férias e as correções de picagens. Numa baixa médica, só vê as datas.", "leave.index", ""),
        ("Avisos", "Mensagens para toda a equipa na página inicial, entre duas datas.", "people.announcements", ""),
        ("Fichas e prazos", "Os contratos, os períodos experimentais e os certificados que estão a terminar, e o que falta em cada ficha.", "people.overview", "pessoas"),
        ("Equipamento", "Quem tem cada portátil, telemóvel ou chave, desde quando, e o que falta devolver.", "equipment.index", "pessoas"),
        ("Entradas e saídas", "Uma lista de passos para quem chega ou sai. Comece-a na ficha da pessoa, em Mais ações.", "people.overview", "pessoas:editar"),
    )},
    {"number": 5, "date": date(2026, 12, 24), "items": (
        ("Projetos", "Junte pessoas, tarefas, marcos e horas. Os nomes que já escrevia no registo de trabalho passaram a projetos.", "projects.index", ""),
        ("Por fazer", "As tarefas atribuídas, com data, prioridade, lista de pontos e comentários. Escreva @ e o nome para avisar alguém.", "todo.index", ""),
        ("Contar tempo", "Comece e pare o temporizador numa tarefa. O tempo fica no registo de trabalho.", "todo.index", ""),
        ("Folha semanal", "As horas da semana numa só grelha, com uma linha por tarefa.", "tasks.week", ""),
        ("Cronograma", "Os projetos e os marcos ao longo dos meses. Os marcos também estão no calendário.", "projects.index", ""),
        ("Modelos de projeto", "Guarde um projeto como modelo e use-o de novo, por exemplo na instalação num novo hospital.", "projects.edit", ""),
        ("Carga de trabalho", "As horas previstas de cada pessoa nas próximas semanas, sem contar feriados nem ausências.", "projects.workload", ""),
        ("Resultado dos projetos", "Horas e despesas de cada projeto, comparadas com o previsto e com o valor acordado.", "projects.results", "financas"),
    )},
    {"number": 4, "date": date(2026, 12, 24), "items": (
        ("As minhas despesas", "Pagou algo pela empresa? Envie o recibo ou uma deslocação e acompanhe a aprovação e o reembolso.", "expenses.index", ""),
        ("Despesas e contas", "O que a empresa paga, os pedidos por aprovar e as despesas que se repetem, como a renda.", "expenses.company", "financas"),
        ("Faturas emitidas", "Registe as faturas do programa certificado e veja o que falta receber. A aplicação não emite faturas.", "invoices.index", "financas"),
        ("Visão mensal", "O que entrou, o que saiu e o que se espera nos próximos três meses. Inclui o ficheiro mensal para o contabilista.", "finance.index", "financas"),
        ("Extrato bancário", "Importe o CSV do banco e confirme a que fatura ou despesa corresponde cada movimento.", "finance.bank_lines", "financas"),
        ("Orçamentos", "Um limite por categoria ou projeto, com aviso a partir de 80%.", "finance.budgets", "financas"),
        ("Financiamentos", "Rubricas, despesas elegíveis e prazos dos relatórios de cada apoio.", "finance.grants", "financas"),
    )},
    {"number": 3, "date": date(2026, 12, 24), "items": (
        ("Subscrições", "Quem paga o quê, desde quando e quando renova. Pode começar com um teste gratuito.", "subscriptions.index", "comercial"),
        ("Planos", "Os preços de partida por mês, trimestre ou ano. Mudar um plano não altera o que já foi acordado.", "subscriptions.plans", "comercial"),
        ("Renovações a decidir", "Aparecem 60 dias antes, com o prazo para avisar o cliente, na página inicial e em Subscrições.", "subscriptions.index", "comercial"),
        ("Pagamentos previstos", "Um por período. Marque o que recebeu e veja o que está em atraso.", "subscriptions.charges", "financas"),
        ("Receita recorrente", "Receita mensal e anual, o que entrou, mudou ou se perdeu em cada mês, e a previsão para um ano.", "subscriptions.revenue", "financas"),
    )},
    {"number": 2, "date": date(2026, 12, 24), "items": (
        ("Organizações", "Hospitais, clínicas e parceiros numa só ficha: contactos, conversas, próximos passos, pilotos e ficheiros.", "customers.index", "comercial"),
        ("Oportunidades", "Acompanhe cada possível venda num quadro ou numa lista. Arraste o cartão ou use Mudar fase.", "opportunities.index", "comercial"),
        ("Relatório comercial", "Valor em aberto por fase e por mês, taxa de sucesso e motivos das perdas.", "opportunities.report", "comercial"),
        ("Organizações sem contacto", "Escolha Sem contacto há 30 dias em Situação para ver a quem convém ligar.", "customers.index", "comercial"),
        ("Importar uma lista", "Traga organizações e contactos de um ficheiro CSV. Vê o resultado antes de guardar.", "customers.import_file", "comercial:editar"),
        ("Próximos passos na página inicial", "O que tem para fazer com cada organização, e os documentos prestes a expirar.", "dashboard.index", "comercial"),
        ("Dar acesso à área comercial", "Em cada utilizador, escolha quem pode ver ou editar a área Comercial.", "admin.users", "admin"),
    )},
    {"number": 1, "date": date(2026, 12, 24), "items": (
        ("Enviar comentários", "Em qualquer página, diga o que falhou ou o que faria de outra forma. As respostas ficam nos seus comentários.", "feedback.new", ""),
        ("Menu reorganizado", "As páginas de administração estão juntas em Gestão, dentro de Mais. No telemóvel, o calendário também está em Mais.", None, ""),
        ("Pedir a correção de uma picagem", "Se se esqueceu de registar uma entrada ou saída, envie as horas certas. Um administrador aprova.", "attendance.index", ""),
        ("Teletrabalho visível", "Os colegas veem quem está em teletrabalho, em vez de «Indisponível».", "calendar.index", ""),
        ("Responder a comentários", "Leia o que a equipa enviou, responda e marque o que fica planeado ou feito.", "feedback.index", "admin"),
        ("Registar a ausência de outra pessoa", "Escolha a pessoa em Férias e registe, por exemplo, uma baixa médica. Fica logo aprovada.", "leave.index", "admin"),
        ("Acesso por área", "Em cada utilizador, escolha quem pode ver ou editar Comercial, Finanças e Pessoas.", "admin.users", "admin"),
    )},
)


def _key(release, title):
    """How the list of what a person tried names an item."""
    return f"{release['number']}:{title}"


def title_of(key):
    return next((title for release in RELEASES for title, _, _, audience in release["items"]
                 if _key(release, title) == key and _concerns(current_user, audience)), None)


def _releases():
    """The versions with something for this person, and what they already tried."""
    tried, shown = notices.chosen(current_user.id, Preference.TRIED), []
    for release in RELEASES:
        items = [{"key": _key(release, title), "title": title, "text": text, "endpoint": endpoint, "tried": _key(release, title) in tried}
                 for title, text, endpoint, audience in release["items"] if _concerns(current_user, audience)]
        if items:
            shown.append({**release, "items": items, "tried": sum(item["tried"] for item in items)})
    return shown


@bp.route("/novidades")
@login_required
def index():
    releases = _releases()
    # Open the version asked for, or the newest one with something left to try.
    opened = request.args.get("versao", type=int) or next((release["number"] for release in releases if release["tried"] < len(release["items"])), None)
    return render_template("releases.html", releases=releases, opened=opened)


@bp.route("/novidades/experimentadas", methods=["POST"])
@login_required
def mark():
    lock_users(current_user.id)
    key = request.form.get("item")
    number, position = next(((release["number"], position) for release in _releases() for position, item in enumerate(release["items"], 1) if item["key"] == key), None) or abort(400)
    tried = set(notices.chosen(current_user.id, Preference.TRIED))
    (tried.add if request.form.get("tried") else tried.discard)(key)
    notices.choose(current_user, Preference.TRIED, sorted(tried))
    db.session.commit()
    return redirect(url_for("releases.index", versao=number, _anchor=f"novidade-{number}-{position}"))


def _concerns(user, audience):
    if audience in ("", "admin"):
        return not audience or user.is_admin
    area, _, level = audience.partition(":")
    return user.can(area, edit=level == "editar")
