"""Who is signed in and how, and the results of the automatic backups."""
from datetime import timedelta
import hashlib

from flask import g

from .. import db, login_manager
from ..attendance_time import utc_now
from ..db_types import UTCDateTime
from .staff import User


def hashed(secret):
    """What the database keeps of a secret that is already long and random."""
    return hashlib.sha256(secret.encode()).hexdigest()


class SignIn(db.Model):
    """One device on which someone is signed in. Changing the password or the access of an account ends them all."""
    IDLE = timedelta(days=30)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    token_hash = db.Column(db.String(64), nullable=False, unique=True)
    # The session token of the account when it signed in. Once the account has another, this no longer counts.
    stamp = db.Column(db.String(64), nullable=False)
    device = db.Column(db.String(120), nullable=False)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    last_seen_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)

    user = db.relationship("User")

    @classmethod
    def live(cls):
        return cls.query.join(User, User.id == cls.user_id).filter(User.active, cls.stamp == User.session_token, cls.last_seen_at > utc_now() - cls.IDLE)


class RecoveryCode(db.Model):
    """Signs in once without the phone. The row goes when it is used."""
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True)
    code_hash = db.Column(db.String(64), primary_key=True)


class BackupRun(db.Model):
    """Written by the backup container after each attempt."""
    id = db.Column(db.Integer, primary_key=True)
    finished_at = db.Column(UTCDateTime(), nullable=False, default=utc_now, server_default=db.func.current_timestamp(), index=True)
    ok = db.Column(db.Boolean, nullable=False)
    size = db.Column(db.BigInteger)
    # Also stored in the second place, which should be off this server.
    copied = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())


@login_manager.user_loader
def load_user(token):
    found = SignIn.live().filter(SignIn.token_hash == hashed(token)).options(db.contains_eager(SignIn.user)).first()
    g.sign_in = found
    return found.user if found else None
