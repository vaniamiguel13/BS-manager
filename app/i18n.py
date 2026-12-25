"""Small explicit PT/EN catalog for the staff interface; no record translation."""
import json
from pathlib import Path
from urllib.parse import unquote, urlsplit

from flask import Blueprint, abort, current_app, flash as flask_flash, has_request_context, redirect, request, url_for
from werkzeug.exceptions import HTTPException, MethodNotAllowed

from .assets import is_file


CATALOG = {}
for path in sorted((Path(__file__).parent / 'translations').glob('*.en.json')):
    CATALOG.update(json.loads(path.read_text(encoding='utf-8')))

bp = Blueprint('language', __name__)

CLIENT_MESSAGES = [
    'Sessão expirada', 'Guarde as suas observações e volte a iniciar sessão.',
    'Reveja as datas', 'Não foi possível calcular este período. Atualize a página e tente novamente.',
    'Este tipo de ausência não desconta dias do saldo de férias.',
    '{year}: {days} dia de férias · {remaining} dia disponível após o pedido.',
    '{year}: {days} dia de férias · {remaining} dias disponíveis após o pedido.',
    '{year}: {days} dias de férias · {remaining} dia disponível após o pedido.',
    '{year}: {days} dias de férias · {remaining} dias disponíveis após o pedido.',
    '{days} dia de trabalho', '{days} dias de trabalho', 'Resumo indisponível',
    'Pode continuar a preencher. As datas e o saldo serão verificados ao submeter.',
    'Escolha as datas', 'Vamos contar os dias de trabalho e mostrar o efeito no saldo.',
    'A calcular…', 'A verificar os dias de trabalho, feriados e saldo disponível.',
]


def get_language():
    choice = request.cookies.get('bs_language') if has_request_context() else None
    return choice if choice in ('pt', 'en') else 'pt'


def gettext(message, **values):
    text = CATALOG.get(message, message) if get_language() == 'en' else message
    return text.format(**values) if values else text


def flash(message, category='message'):
    flask_flash(gettext(message), category)


def language_return_url():
    if request.url_rule and 'GET' in request.url_rule.methods:
        return request.full_path if request.query_string else request.path
    index = f'{request.blueprint}.index'
    return url_for(index) if index in current_app.view_functions else '/'


def local_target(target, default='/'):
    """Return target only when it is a path on this site; otherwise the default."""
    raw = target or ''
    decoded = unquote(raw)
    if (not raw.startswith('/') or not decoded.startswith('/') or decoded.startswith('//') or '\\' in decoded
            or any(ord(c) < 32 or ord(c) == 127 for c in decoded) or urlsplit(decoded).netloc):
        return default
    try:
        # A form's POST-only address cannot be opened as a page.
        current_app.create_url_adapter(request).match(urlsplit(target).path, method='GET')
    except MethodNotAllowed:
        return default
    except HTTPException:
        pass
    return target


@bp.post('/language')
def change_language():
    language = request.form.get('language')
    if language not in ('pt', 'en'):
        abort(400)
    response = redirect(local_target(request.form.get('next', '/')))
    response.set_cookie('bs_language', language, max_age=365 * 24 * 60 * 60,
                        secure=current_app.config['SESSION_COOKIE_SECURE'],
                        httponly=True, samesite='Lax')
    return response


def init_app(app):
    app.register_blueprint(bp)
    app.jinja_env.globals['_'] = gettext
    app.jinja_env.globals['language_return_url'] = language_return_url
    app.jinja_env.globals['local_target'] = local_target

    @app.context_processor
    def language_context():
        language = get_language()
        return {'language': language, 'html_language': 'pt-PT' if language == 'pt' else 'en',
                'client_messages': {key: gettext(key) for key in CLIENT_MESSAGES}}

    @app.after_request
    def language_headers(response):
        if not is_file(response):
            response.headers['Content-Language'] = 'pt-PT' if get_language() == 'pt' else 'en'
            response.vary.add('Cookie')
        return response
