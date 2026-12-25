import re
from datetime import timedelta

from flask import Blueprint, abort, g, redirect, render_template, request, send_file, session, url_for
from ..i18n import flash, local_target
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy.exc import SQLAlchemyError

from ..attendance_time import utc_now
from ..services import authentication, personal, two_step
from ..services.authentication import Verified, authenticate

from .. import db, history
from ..models import SignIn, User
from ..models.security import hashed
from ..utils import today

bp = Blueprint("auth", __name__)

# How long someone has to type the code after the password.
STEP_TIME = timedelta(minutes=10)
# What someone can still open while the second step is missing.
ALWAYS_OPEN = ("static", "readiness", "language.change_language", "auth.logout", "auth.two_step_page", "auth.choose_password")


@bp.before_app_request
def keep_session():
    if request.endpoint in ("static", "readiness") or not current_user.is_authenticated:
        return None
    authentication.seen()
    if current_user.two_step_since is None and request.endpoint not in ALWAYS_OPEN and two_step.required(current_user):
        flash("A empresa pede um segundo passo para entrar. Ative-o para continuar.", "info")
        return redirect(url_for("auth.two_step_page"))
    return None


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if len(email) > 255 or len(password) > 1024:
            flash("Email ou palavra-passe inválidos.", "error")
            return render_template("auth/login.html"), 400
        try:
            verified, locked = authenticate(email, password)
            if verified and not verified.two_step:
                return _enter(verified, bool(request.form.get("remember")))
        except SQLAlchemyError:
            db.session.rollback()
            flash("Não foi possível iniciar sessão. Tente novamente.", "error")
            return render_template("auth/login.html"), 503
        if locked:
            flash("Demasiadas tentativas falhadas. Tente novamente daqui a 15 minutos.", "error")
            return render_template("auth/login.html"), 429
        if verified:
            session["second_step"] = {"user": verified.user_id, "stamp": hashed(verified.stamp), "at": utc_now().timestamp(), "remember": bool(request.form.get("remember"))}
            return redirect(url_for("auth.second_step", next=request.args.get("next")))
        flash("Email ou palavra-passe inválidos.", "error")
    return render_template("auth/login.html")


def _enter(verified, remember):
    login_user(authentication.start(verified.user_id, verified.stamp), remember=remember)
    return redirect(local_target(request.args.get("next"), url_for("dashboard.index")))


def _waiting_for_code():
    """The account whose password was right a moment ago, or None."""
    waiting = session.get("second_step") or {}
    user = db.session.get(User, waiting.get("user", 0))
    if user is None or not user.active or hashed(user.session_token) != waiting["stamp"] or utc_now().timestamp() - waiting["at"] > STEP_TIME.total_seconds():
        return None
    return Verified(user.id, user.session_token, True)


@bp.route("/login/codigo", methods=["GET", "POST"])
def second_step():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    verified = _waiting_for_code()
    if verified is None:
        session.pop("second_step", None)
        flash("Passou demasiado tempo. Introduza de novo a palavra-passe.", "error")
        return redirect(url_for("auth.login", next=request.args.get("next")))
    status = 200
    if request.method == "POST":
        try:
            valid, locked = authentication.second_step(verified, request.form.get("code", "")[:40])
        except SQLAlchemyError:
            db.session.rollback()
            flash("Não foi possível iniciar sessão. Tente novamente.", "error")
            return render_template("auth/second_step.html"), 503
        if valid:
            return _enter(verified, session.pop("second_step")["remember"])
        flash("Demasiadas tentativas falhadas. Tente novamente daqui a 15 minutos." if locked else "O código não está certo ou já foi usado. Espere pelo código seguinte.", "error")
        status = 429 if locked else 400
    return render_template("auth/second_step.html"), status


@bp.route("/entrar/<token>", methods=["GET", "POST"])
def choose_password(token):
    """Opened from a link that an administrator gave to someone new, or to someone who forgot the password."""
    request.environ["RAW_URI"] = url_for("auth.choose_password", token="oculto")  # What the server's access log writes. The address works as a password.
    user = authentication.link_owner(token)
    if user is None:
        return render_template("auth/choose_password.html", user=None), 410
    status = 200
    if request.method == "POST":
        problem = _password_problem()
        if problem is None:
            db.session.refresh(user, with_for_update={"key_share": True})
            if authentication.link_owner(token) is None:  # Used in another tab meanwhile.
                db.session.rollback()
                return render_template("auth/choose_password.html", user=None), 410
            user.set_password(request.form["new_password"])
            authentication.allow_again(user)
            history.record("alterou", user, {"password": None}, actor_id=user.id)
            db.session.commit()
            if current_user.is_authenticated:
                _leave()
            flash("Palavra-passe guardada. Já pode entrar.", "success")
            return redirect(url_for("auth.login"))
        flash(problem, "error")
        status = 400
    return render_template("auth/choose_password.html", user=user), status


def _password_problem():
    new = request.form.get("new_password", "")
    if not 12 <= len(new) <= 1024:
        return "A nova palavra-passe deve ter entre 12 e 1024 caracteres."
    return None if new == request.form.get("confirm_password", "") else "As palavras-passe não coincidem."


def _leave():
    SignIn.query.filter_by(id=g.sign_in.id).delete(synchronize_session=False)
    db.session.commit()
    logout_user()


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    _leave()
    flash("Sessão terminada.", "info")
    return redirect(url_for("auth.login"))


# ── Profile ──

def _profile(status=200):
    return render_template("auth/profile.html", devices=sorted(authentication.devices(current_user), key=lambda item: item.id != g.sign_in.id), this=g.sign_in.id), status


@bp.route("/perfil", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "password":
            stamp = current_user.session_token
            if not current_user.check_password(request.form.get("current_password", "")):
                flash("A palavra-passe atual está incorreta.", "error")
            elif problem := _password_problem():
                flash(problem, "error")
            else:
                db.session.refresh(current_user, with_for_update={"key_share": True})
                if not current_user.active or current_user.session_token != stamp:
                    db.session.rollback()
                    logout_user()
                    return redirect(url_for("auth.login"))
                current_user.set_password(request.form["new_password"])
                history.record("alterou", current_user, {"password": None})
                db.session.commit()
                login_user(authentication.start(current_user.id, current_user.session_token), remember=False, fresh=True)
                flash("Palavra-passe alterada. As outras sessões terminaram.", "success")
        elif action == "profile":
            name = request.form.get("name", "").strip()
            color = request.form.get("color", "")
            if not name or len(name) > 120:
                flash("Indique um nome entre 1 e 120 caracteres.", "error")
                return _profile(400)
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                flash("Escolha uma cor válida para o calendário.", "error")
                return _profile(400)
            stamp = current_user.session_token
            db.session.refresh(current_user, with_for_update={"key_share": True})
            if not current_user.active or current_user.session_token != stamp:
                db.session.rollback()
                logout_user()
                return redirect(url_for("auth.login"))
            history.save(current_user, name=name, color=color)
            db.session.commit()
            flash("Perfil atualizado.", "success")
        return redirect(url_for("auth.profile"))
    return _profile()


@bp.route("/perfil/sessoes", methods=["POST"])
@login_required
def end_session():
    """End one session, or every other one."""
    found = SignIn.query.filter(SignIn.user_id == current_user.id, SignIn.id != g.sign_in.id)
    if "sign_in" in request.form:
        found = found.filter(SignIn.id == request.form.get("sign_in", 0, type=int))
    found.delete(synchronize_session=False)
    db.session.commit()
    flash("Sessão terminada nesse dispositivo." if "sign_in" in request.form else "As outras sessões terminaram.", "success")
    return redirect(url_for("auth.profile", _anchor="sessoes"))


@bp.route("/perfil/copia")
@login_required
def own_copy():
    return send_file(personal.copy_for(current_user, own=True), mimetype="application/zip", as_attachment=True, download_name=f"os-meus-dados-{today()}.zip")


def _linking():
    """Whether this browser gave the password to link a phone and has not finished. Other sessions of the account never see the key."""
    return bool(current_user.two_step_salt and not current_user.two_step_since and session.get("linking") == hashed(current_user.two_step_salt))


@bp.route("/perfil/dois-passos", methods=["GET", "POST"])
@login_required
def two_step_page():
    """Turn the second step on or off. Every change asks for the password, so an unlocked computer is not enough."""
    codes, status = None, 200
    if request.method == "POST":
        stamp = current_user.session_token
        db.session.refresh(current_user, with_for_update={"key_share": True})
        if not current_user.active or current_user.session_token != stamp:
            db.session.rollback()
            logout_user()
            return redirect(url_for("auth.login"))
        action, on = request.form.get("action"), current_user.two_step_since is not None
        allowed = action == "begin" or (_linking() if action == "confirm" else on and action in ("codes", "off"))
        if not allowed:
            abort(409)
        if action == "confirm":
            codes = two_step.confirm(current_user, request.form.get("code", "")[:40])
            if codes is None:
                flash("O código não está certo. Confirme que a hora do telemóvel está certa e escreva o código que aparece agora.", "error")
                status = 400
            else:
                session.pop("linking", None)
                history.record("alterou", current_user, {"two_step": [False, True]})
                flash("Entrada em dois passos ativada.", "success")
        elif not current_user.check_password(request.form.get("current_password", "")):
            flash("A palavra-passe atual está incorreta.", "error")
            status = 400
        elif action == "begin":  # Also to change to another phone.
            two_step.begin(current_user)
            session["linking"] = hashed(current_user.two_step_salt)
            if on:
                history.record("alterou", current_user, {"two_step": [True, False]})
        elif action == "codes":
            codes = two_step.new_codes(current_user)
        elif two_step.required(current_user):
            flash("A empresa pede este segundo passo a todas as contas como a sua.", "error")
            status = 409
        else:
            two_step.turn_off(current_user)
            history.record("alterou", current_user, {"two_step": [True, False]})
            flash("Entrada em dois passos desativada.", "success")
        db.session.commit()
        if codes is None and status == 200:
            return redirect(url_for("auth.two_step_page"))
    linking = _linking()
    return render_template("auth/two_step.html", codes=codes, picture=two_step.picture(current_user) if linking else None, key=two_step.written_key(current_user) if linking else None,
                           left=two_step.codes_left(current_user), required=two_step.required(current_user)), status
