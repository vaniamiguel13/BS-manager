"""What changed in each release, with a link to the page where it can be tried."""
from datetime import date

from flask import Blueprint, render_template
from flask_login import login_required

bp = Blueprint("releases", __name__)

# Newest first. Each item: title, explanation, page to open, only for administrators.
RELEASES = (
    {"number": 1, "date": date(2026, 12, 24), "items": (
        ("Enviar comentários", "Em qualquer página, diga o que falhou ou o que faria de outra forma. As respostas ficam nos seus comentários.", "feedback.new", False),
        ("Menu reorganizado", "No computador, as páginas de administração estão juntas em Gestão. No telemóvel, o calendário e as restantes páginas estão em Mais.", None, False),
        ("Pedir a correção de uma picagem", "Se se esqueceu de registar uma entrada ou saída, envie as horas certas. Um administrador aprova.", "attendance.index", False),
        ("Teletrabalho visível", "Os colegas veem quem está em teletrabalho, em vez de «Indisponível».", "calendar.index", False),
        ("Responder a comentários", "Leia o que a equipa enviou, responda e marque o que fica planeado ou feito.", "feedback.index", True),
        ("Registar a ausência de outra pessoa", "Escolha a pessoa em Férias e registe, por exemplo, uma baixa médica. Fica logo aprovada.", "leave.index", True),
        ("Acesso por área", "Em cada utilizador, escolha quem pode ver ou editar Comercial, Finanças e Pessoas. As páginas destas áreas chegam nas próximas versões.", "admin.users", True),
    )},
)


@bp.route("/novidades")
@login_required
def index():
    return render_template("releases.html", releases=RELEASES)
