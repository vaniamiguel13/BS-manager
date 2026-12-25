import mimetypes
import os
import secrets
from pathlib import Path
from datetime import timedelta
from zoneinfo import ZoneInfo

import click
from flask import Flask, flash, g, redirect, request, url_for
from flask_login import LoginManager
from flask_migrate import Migrate, upgrade
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from sqlalchemy.engine import URL
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from alembic.script import ScriptDirectory
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


db = SQLAlchemy(model_class=Base)
migrate = Migrate()
login_manager = LoginManager()
csrf = CSRFProtect()


mimetypes.add_type('application/manifest+json', '.webmanifest')


def create_app(config_overrides=None):
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)

    database_url = os.environ.get(
        "DATABASE_URL", "sqlite:///" + os.path.join(app.instance_path, "bs-manager.db")
    )
    if not os.environ.get("DATABASE_URL") and os.environ.get("DATABASE_HOST"):
        database_url = URL.create(
            "postgresql+psycopg", username=os.environ["DATABASE_USER"],
            password=os.environ["DATABASE_PASSWORD"], host=os.environ["DATABASE_HOST"],
            database=os.environ.get("DATABASE_NAME", "bsmanager"),
        ).render_as_string(hide_password=False)
    # Usar o driver psycopg 3 também para URLs "postgres://" ou "postgresql://" (Render, Railway, etc.).
    for prefix in ("postgres://", "postgresql://"):
        if database_url.startswith(prefix):
            database_url = "postgresql+psycopg://" + database_url[len(prefix):]

    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        SQLALCHEMY_DATABASE_URI=database_url,
        # Replace connections dropped by a database restart instead of failing the next request.
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "0") == "1",
        MAX_CONTENT_LENGTH=128 * 1024,
        # Tokens last as long as the session: a dashboard left open all day must still clock out.
        WTF_CSRF_TIME_LIMIT=None,
        REMEMBER_COOKIE_HTTPONLY=True,
        REMEMBER_COOKIE_SAMESITE="Lax",
        REMEMBER_COOKIE_DURATION=timedelta(days=7),
        REMEMBER_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "0") == "1",
        APP_TIMEZONE=os.environ.get("APP_TIMEZONE", "Europe/Lisbon"),
        COMPANY_NAME=os.environ.get("COMPANY_NAME", "BS Manager"),
        DEFAULT_VACATION_DAYS=int(os.environ.get("DEFAULT_VACATION_DAYS", "22")),
        # Feriados extra (municipais, tolerâncias), formato "MM-DD", separados por vírgula.
        EXTRA_HOLIDAYS=os.environ.get("EXTRA_HOLIDAYS", ""),
        # Marks an instance that holds invented data only; sample data is refused anywhere else.
        DEMO_INSTANCE=os.environ.get("DEMO_INSTANCE", "0") == "1",
    )
    if config_overrides:
        app.config.update(config_overrides)

    secret_key = app.config["SECRET_KEY"]
    if not secret_key and (app.debug or app.testing):
        # Development and test sessions use an ephemeral key, never a public default.
        secret_key = app.config["SECRET_KEY"] = secrets.token_hex(32)
    if not isinstance(secret_key, (str, bytes)) or len(secret_key.strip()) < 32:
        raise RuntimeError(
            "Set SECRET_KEY to a randomly generated value of at least 32 characters "
            "before starting the application."
        )

    ZoneInfo(app.config["APP_TIMEZONE"])
    db.init_app(app)
    migrate.init_app(app, db, directory=str(Path(app.root_path).parent / "migrations"))
    from . import files
    files.init_app(app)
    csrf.init_app(app)
    from . import assets, i18n
    app.session_interface = assets.SessionInterface()
    app.jinja_env.globals["asset"] = assets.asset
    app.jinja_env.globals["csp_nonce"] = _csp_nonce
    i18n.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = "Inicie sessão para continuar."
    login_manager.localize_callback = i18n.gettext
    login_manager.login_message_category = "info"
    login_manager.unauthorized_handler(_request_login)

    from . import models  # noqa: F401
    from .routes import (admin, attendance, auth, calendar, customers, dashboard, documents, equipment, expenses, feedback, filters, finance, invoices, leave, notices, office, opportunities, people, projects, releases, reports, search, settings, subscriptions, tasks, todo)

    for module in (auth, dashboard, attendance, tasks, todo, projects, leave, calendar, customers, opportunities, subscriptions, expenses, invoices, finance, people, office, documents, equipment, admin, feedback, reports, settings, notices, search, filters, releases):
        app.register_blueprint(module.bp)

    from . import navigation
    from .utils import register_template_helpers

    register_template_helpers(app)
    navigation.init_app(app)
    _register_error_handlers(app)

    _register_cli(app)

    @app.after_request
    def response_security(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
        response.headers['Cache-Control'] = assets.cache_policy() if assets.is_file(response) else 'no-store'
        # Only this response's own inline script may run. Inline styles remain: bar sizes and
        # calendar colours are style attributes. No third-party connections required.
        nonce = f" 'nonce-{g.csp_nonce}'" if 'csp_nonce' in g else ''
        response.headers['Content-Security-Policy'] = f"default-src 'self'; script-src 'self'{nonce}; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        if app.config['SESSION_COOKIE_SECURE']:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000'
        return response

    @app.get("/health/ready")
    def readiness():
        try:
            with db.engine.connect() as connection:
                current = set(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())
            expected = set(ScriptDirectory(str(Path(app.root_path).parent / "migrations")).get_heads())
            ready = current == expected
        except SQLAlchemyError:
            ready = False
        return {"status": "ok" if ready else "not-ready"}, 200 if ready else 503, {"Cache-Control": "no-store"}

    return app


def _csp_nonce():
    if 'csp_nonce' not in g:
        g.csp_nonce = secrets.token_urlsafe(16)
    return g.csp_nonce


def _request_login():
    """Send the visitor to sign in and back to a page they can open, never to a form's POST address."""
    from .i18n import gettext, language_return_url

    if request.method in ("GET", "HEAD"):
        flash(gettext(login_manager.login_message), login_manager.login_message_category)
    else:
        flash(gettext("A sua sessão terminou e o último pedido não foi guardado. Inicie sessão e repita-o."), "error")
    return redirect(url_for(login_manager.login_view, next=language_return_url()))


def _bootstrap_admin(app):
    """Cria o primeiro administrador a partir de ADMIN_EMAIL/ADMIN_PASSWORD se não houver utilizadores."""
    from .models import User

    email = os.environ.get("ADMIN_EMAIL")
    password = os.environ.get("ADMIN_PASSWORD")
    if not email and not password:
        return
    if not email or not email.strip() or not password or len(password) < 12:
        raise click.ClickException("Set both ADMIN_EMAIL and an ADMIN_PASSWORD of at least 12 characters, or leave both empty.")
    if db.session.query(User.id).first():
        return
    admin = User(
        name=os.environ.get("ADMIN_NAME", "Administrador"), email=email.strip().lower(),
        is_admin=True, vacation_days=app.config["DEFAULT_VACATION_DAYS"],
    )
    admin.set_password(password)
    db.session.add(admin)
    db.session.commit()
    app.logger.info("Initial administrator created.")


def _register_error_handlers(app):
    from flask import render_template
    from flask_login import AnonymousUserMixin, current_user
    from flask_wtf.csrf import CSRFError
    from sqlalchemy.exc import DataError, IntegrityError, OperationalError
    from sqlalchemy.orm.exc import StaleDataError
    from werkzeug.exceptions import BadRequest, Conflict, HTTPException

    from . import files
    from .i18n import gettext, language_return_url

    messages = {
        403: "Não tem permissão para aceder a esta página.",
        404: "A página que procura não existe.",
        400: "Pedido inválido. Atualize a página e tente novamente.",
        405: "Este endereço não aceita este tipo de pedido.",
        409: "O registo foi alterado entretanto. Recarregue a página e tente novamente.",
        413: "O pedido é demasiado grande. Reduza o texto e tente novamente.",
        429: "Demasiados pedidos. Aguarde um momento e tente novamente.",
        500: "Ocorreu um erro inesperado. Tente novamente dentro de momentos.",
        503: "O serviço está temporariamente indisponível. Tente novamente dentro de momentos.",
    }

    def render_error(error, message=None, back=None):
        # Every HTTP error, including unexpected failures, uses the workspace layout.
        code = error.code if isinstance(error, HTTPException) and error.code else 500
        if isinstance(getattr(error, "original_exception", None), OperationalError):
            code = 503
        if code >= 500:
            db.session.rollback()
        if code == 413 and files.upload_limit():
            message = "O ficheiro é demasiado grande. O registo não foi guardado."
        message = message or messages.get(code, messages[500] if code >= 500 else messages[400])
        headers = [(key, value) for key, value in error.get_headers() if key == "Allow"] if isinstance(error, HTTPException) else []
        try:
            page = render_template("error.html", code=code, message=message, back=back)
        except SQLAlchemyError:
            # The database is unavailable, so the account cannot be loaded either: use the guest layout.
            g._login_user = AnonymousUserMixin()
            page = render_template("error.html", code=code, message=message, back=back)
        return page, code, headers

    def reject_value(error):
        # A value the database cannot represent, such as an oversized number or a NUL character.
        db.session.rollback()
        # Name the failure without its SQL parameters, which can hold personal data.
        app.logger.warning("Rejected unusable input at %s: %s", request.endpoint, type(getattr(error, "orig", error)).__name__)
        return render_error(BadRequest())

    def lost_race(error):
        # Someone else saved the same record between the version check and this commit.
        db.session.rollback()
        return render_error(Conflict())

    def integrity_conflict(error):
        # A concurrent duplicate key or deleted/merged parent row is a conflict, not a server error.
        # NOT NULL and CHECK failures still propagate as bugs.
        orig = getattr(error, "orig", None)
        sqlstate = getattr(orig, "sqlstate", None)
        message = str(orig or "")
        if sqlstate in ("23505", "23503") or message.startswith(("UNIQUE constraint failed", "FOREIGN KEY constraint failed")):
            db.session.rollback()
            app.logger.warning("Concurrent conflict at %s: %s", request.endpoint, type(orig or error).__name__)
            return render_error(Conflict())
        raise error

    def expired_form(error):
        if request.endpoint == "auth.login":
            flash(gettext("A página de início de sessão expirou. Tente novamente."), "error")
            return render_template("auth/login.html"), 400
        if not current_user.is_authenticated and request.blueprint != "language":
            return _request_login()
        return render_error(error, "Esta página ficou desatualizada e o pedido não foi guardado. Abra-a de novo e repita-o.",
                            back=language_return_url())

    app.register_error_handler(HTTPException, render_error)
    app.register_error_handler(CSRFError, expired_form)
    app.register_error_handler(StaleDataError, lost_race)
    app.register_error_handler(IntegrityError, integrity_conflict)
    app.register_error_handler(DataError, reject_value)
    app.register_error_handler(OverflowError, reject_value)


def _register_cli(app):
    from .models import User

    @app.cli.command("init-db")
    def init_db():
        """Apply migrations and optionally create the first administrator from ADMIN_* settings."""
        upgrade()
        _bootstrap_admin(app)
        click.echo("Database initialized at the latest migration.")

    @app.cli.command("sample-data")
    def sample_data():
        """Fill a demo with invented people and records, or bring earlier sample data up to today."""
        from . import sample_data as samples

        if not app.config["DEMO_INSTANCE"]:
            raise click.ClickException("Sample data is only for a demo. Set DEMO_INSTANCE=1 on an instance without real data.")
        try:
            created = samples.fill()
        except samples.SampleDataError as error:
            db.session.rollback()
            raise click.ClickException(str(error))
        db.session.commit()
        click.echo("Sample data ready: " + ", ".join(f"{count} {name}" for name, count in created.items()) + ".")

    @app.cli.command("reset-password")
    @click.option("--email", prompt="Email")
    @click.password_option()
    def reset_password(email, password):
        """Operator recovery: reset an existing account and revoke all sessions."""
        if not 12 <= len(password) <= 1024:
            raise click.ClickException('Use a password of 12–1024 characters.')
        user = User.query.filter_by(email=email.strip().lower()).first()
        if user is None or user.anonymised_at:
            raise click.ClickException('Account not found.')
        user.set_password(password)
        from .services import authentication
        authentication.allow_again(user)
        db.session.commit()
        click.echo('Password reset; existing sessions revoked. Account activation unchanged.')

    @app.cli.command("reset-two-step")
    @click.option("--email", prompt="Email")
    def reset_two_step(email):
        """Operator recovery: let an account sign in with its password only, after a lost phone or a new SECRET_KEY."""
        from . import history
        from .services import two_step

        user = User.query.filter_by(email=email.strip().lower()).first()
        if user is None or user.anonymised_at:
            raise click.ClickException('Account not found.')
        if user.two_step_since:
            history.record('alterou', user, {'two_step': [True, False]})
        two_step.turn_off(user)
        user.end_sessions()
        db.session.commit()
        click.echo('Two-step sign-in turned off; existing sessions revoked. Turn it on again from the profile.')

    @app.cli.command("create-admin")
    @click.option("--name", prompt="Nome")
    @click.option("--email", prompt="Email")
    @click.password_option()
    def create_admin(name, email, password):
        """Cria (ou promove) um utilizador administrador."""
        from .forms import EMAIL
        from .services import authentication, notices, people, settings

        name, email = name.strip(), email.strip().lower()
        if not name or len(name) > 120 or len(email) > 255 or not EMAIL.fullmatch(email) or not 12 <= len(password) <= 1024:
            raise click.ClickException('Provide a valid name/email and a password of 12–1024 characters.')
        user = User.query.filter_by(email=email).first()
        if user and user.anonymised_at:
            raise click.ClickException('An anonymised account cannot be reactivated.')
        existed = user is not None
        was_active, was_admin = (user.active, user.is_admin) if existed else (True, True)
        if user is None:
            user = User(name=name, email=email, vacation_days=settings.get(settings.VACATION_DAYS), daily_minutes=settings.get(settings.DAILY_MINUTES))
            db.session.add(user)
        user.is_admin = True
        user.active, user.left_on = True, None
        user.set_password(password)
        db.session.flush()
        authentication.allow_again(user)
        if existed and (not was_admin or not was_active):
            notices.start_over(user)
        if existed and not was_active:
            notices.settle(f"retention:{user.id}")
            notices.reassign_reviews(user)
            reports = people.team(user)
            for member in reports:
                notices.reassign_reviews(member)
            loans = [f"loan:{loan.id}" for loan in people.holding(user)]
            notices.settle(*loans, *(f"lead:{member.id}" for member in reports))
        db.session.commit()
        click.echo(f"Administrador {email} pronto.")
