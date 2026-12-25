"""Signing in: the password, the second step, the devices in use, and attempt limits shared across web workers."""
import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import timedelta

from flask import current_app, g, request
from flask_login import UserMixin
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .. import db
from ..attendance_time import utc_now
from ..models import LoginThrottle, SignIn, User
from ..models.security import hashed
from . import two_step

MAX_FAILURES = 10
LOCKOUT_SECONDS = 15 * 60
# How long a link to choose a password works, and how often a device in use is written down.
LINK_DAYS = 7
SEEN_EVERY = timedelta(minutes=10)
# A real password hash avoids a cheap account-existence timing signal.
from werkzeug.security import generate_password_hash, check_password_hash
DUMMY_HASH = generate_password_hash(secrets.token_hex(32))


@dataclass(frozen=True)
class Verified:
    """The account as it was when its password was checked. If it changes meanwhile, the stamp no longer counts."""
    user_id: int
    stamp: str = field(repr=False)
    two_step: bool = False


@dataclass(frozen=True)
class Session(UserMixin):
    """What the browser keeps: a token of its own for each device."""
    token: str = field(repr=False)

    def get_id(self):
        return self.token


# ── Attempts ──

def _attempts(key, now):
    """The row that counts failed attempts, locked until this transaction ends, so competing workers cannot each
    receive a fresh allowance. SQLite's upsert takes its write lock."""
    insert = pg_insert if db.engine.dialect.name == 'postgresql' else sqlite_insert
    db.session.execute(insert(LoginThrottle).values(key=key, failures=0, window_start=now)
                       .on_conflict_do_nothing(index_elements=['key']))
    attempt = db.session.execute(select(LoginThrottle).where(LoginThrottle.key == key).with_for_update().execution_options(populate_existing=True)).scalar_one()
    blocked = bool(attempt.blocked_until and attempt.blocked_until > now)
    if not blocked and (now - attempt.window_start).total_seconds() >= LOCKOUT_SECONDS:
        attempt.failures, attempt.window_start, attempt.blocked_until = 0, now, None
    return attempt, blocked


def _finish(attempt, valid, now):
    if valid:
        attempt.failures, attempt.window_start, attempt.blocked_until = 0, now, None
    else:
        attempt.failures += 1
        if attempt.failures >= MAX_FAILURES:
            attempt.blocked_until = now + timedelta(seconds=LOCKOUT_SECONDS)
        # Remove expired unknown-account buckets; keep active lockouts.
        db.session.execute(delete(LoginThrottle).where(LoginThrottle.window_start < now-timedelta(days=1),
            (LoginThrottle.blocked_until.is_(None)) | (LoginThrottle.blocked_until < now)))
    db.session.commit()


def _keys(user):
    return hashlib.sha256(user.email.encode()).hexdigest(), hashed(f'second-step:{user.id}')


def allow_again(user):
    """Forget failed attempts, after an administrator or a link gave the person a new password."""
    db.session.execute(delete(LoginThrottle).where(LoginThrottle.key.in_(_keys(user))))


# ── Signing in ──

def authenticate(email, password):
    """The verified account or None, and whether there were too many attempts."""
    now = utc_now()
    attempt, blocked = _attempts(hashlib.sha256(email.encode()).hexdigest(), now)
    if blocked:
        db.session.commit()
        return None, True
    user = User.query.filter_by(email=email).first()
    known = user is not None and user.has_password
    valid = check_password_hash(user.password_hash if known else DUMMY_HASH, password) and known and user.active
    verified = Verified(user.id, user.session_token, user.two_step_since is not None) if valid else None
    _finish(attempt, valid, now)
    return verified, False


def second_step(verified, typed):
    """Whether this code finishes the sign-in, and whether there were too many attempts."""
    now = utc_now()
    # Lock the account before its throttle row, matching admin.edit_user and choose_password.
    user = db.session.get(User, verified.user_id, with_for_update={"key_share": True}, populate_existing=True)
    if user is None or not user.active or user.session_token != verified.stamp:
        db.session.rollback()
        return False, False
    attempt, blocked = _attempts(_keys(user)[1], now)
    if blocked:
        db.session.commit()
        return False, True
    valid = two_step.accepts(user, typed)
    _finish(attempt, valid, now)
    return valid, False


def start(user_id, stamp):
    """Remember this device as signed in. The caller passes the result to login_user."""
    token, now = secrets.token_urlsafe(32), utc_now()
    current = select(User.session_token).where(User.id == user_id).scalar_subquery()
    db.session.execute(delete(SignIn).where(SignIn.user_id == user_id, (SignIn.stamp != current) | (SignIn.last_seen_at < now - SignIn.IDLE)))
    db.session.add(SignIn(user_id=user_id, token_hash=hashed(token), stamp=stamp, device=device(), created_at=now, last_seen_at=now))
    db.session.commit()
    return Session(token)


def seen():
    """Note from time to time that this device is still in use."""
    now = utc_now()
    if now - g.sign_in.last_seen_at > SEEN_EVERY:
        db.session.execute(db.update(SignIn).where(SignIn.id == g.sign_in.id).values(last_seen_at=now).execution_options(synchronize_session=False))
        db.session.commit()


def devices(user):
    return SignIn.live().filter(SignIn.user_id == user.id).order_by(SignIn.last_seen_at.desc(), SignIn.id.desc()).all()


BROWSERS = (('Edg', 'Edge'), ('OPR/', 'Opera'), ('Vivaldi/', 'Vivaldi'), ('SamsungBrowser/', 'Samsung Internet'), ('Firefox/', 'Firefox'), ('FxiOS/', 'Firefox'),
            ('Chrome/', 'Chrome'), ('CriOS/', 'Chrome'), ('Safari/', 'Safari'))
SYSTEMS = (('iPhone', 'iPhone'), ('iPad', 'iPad'), ('Android', 'Android'), ('Windows', 'Windows'), ('Mac OS X', 'macOS'), ('CrOS', 'ChromeOS'), ('Linux', 'Linux'))


def device():
    """Browser and system, such as "Firefox · Windows". Empty when the browser does not say."""
    agent = request.user_agent.string
    return ' · '.join(name for names in (BROWSERS, SYSTEMS) for name in [next((label for mark, label in names if mark in agent), None)] if name)


# ── Links to choose a password ──

def _links():
    return URLSafeTimedSerializer(current_app.secret_key, salt='choose-password')


def link_token(user):
    """Works once and for some days: choosing the password changes the account's token, which this one depends on."""
    return _links().dumps([user.id, hashed(user.session_token)[:32]])


def link_owner(token):
    links = _links()
    try:
        user_id, mark = links.loads(token, max_age=LINK_DAYS * 24 * 60 * 60)
    except BadData:
        return None
    # Only accept the exact URL spelling issued by the serializer.
    signer = links.make_signer()
    payload, _, signature = token.encode().rpartition(signer.sep)
    if not secrets.compare_digest(signature, signer.get_signature(payload)):
        return None
    user = db.session.get(User, user_id)
    return user if user and user.active and secrets.compare_digest(mark, hashed(user.session_token)[:32]) else None
