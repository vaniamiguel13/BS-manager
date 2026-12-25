"""The second step of signing in: a code from an authenticator app (RFC 6238), or a recovery code."""
import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

from flask import current_app
import segno
from sqlalchemy import delete

from .. import db
from ..attendance_time import utc_now
from ..models import RecoveryCode, User
from ..models.security import hashed
from . import settings

SECONDS = 30
# Clocks differ a little, so the code before and the one after also work.
TOLERANCE = 1
RECOVERY_CODES = 8
# Without letters and digits that look alike.
ALPHABET = 'abcdefghjkmnpqrstuvwxyz23456789'


def required(user):
    """Whether the company asks this person for a second step."""
    who = settings.get(settings.TWO_STEP)
    return who == settings.EVERYONE or (who == settings.ADMINISTRATORS and user.is_admin)


def _secret(user):
    """Made from the server's key and a random value of the account: a copy of the database alone gives no codes."""
    key = current_app.secret_key
    return hmac.new(key.encode() if isinstance(key, str) else key, f'two-step:{user.two_step_salt}'.encode(), hashlib.sha256).digest()[:20]


def _code(secret, step):
    digest = hmac.new(secret, struct.pack('>Q', step), hashlib.sha1).digest()
    offset = digest[-1] & 15
    return f"{(struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7fffffff) % 1_000_000:06d}"


def _step():
    return int(time.time()) // SECONDS


def _matches(user, typed):
    """Accept the current code once. Nobody who sees it being typed can use it again."""
    typed = ''.join(typed.split())
    if not user.two_step_salt or not (typed.isascii() and typed.isdigit()):
        return False
    secret, now = _secret(user), _step()
    for step in range(now - TOLERANCE, now + TOLERANCE + 1):
        if step > (user.two_step_last or 0) and hmac.compare_digest(_code(secret, step), typed):
            user.two_step_last = step
            return True
    return False


def accepts(user, typed):
    """Whether the person typed a valid code. A recovery code is used up."""
    if user.two_step_since is None:
        return False
    if _matches(user, typed):
        return True
    typed = ''.join(c for c in typed.lower() if c.isalnum())
    return db.session.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id, RecoveryCode.code_hash == hashed(typed))).rowcount == 1


def begin(user):
    """A new secret, which only counts after the first code confirms that the phone has it."""
    user.two_step_salt, user.two_step_since, user.two_step_last = secrets.token_hex(32), None, None
    RecoveryCode.query.filter_by(user_id=user.id).delete(synchronize_session=False)


def confirm(user, typed):
    """Turn it on. Returns the recovery codes, shown only this once, or None for a wrong code."""
    if not _matches(user, typed):
        return None
    user.two_step_since = utc_now()
    return new_codes(user)


def new_codes(user):
    """Replace the recovery codes. Each has about 79 random bits, so a plain hash is enough to store it."""
    RecoveryCode.query.filter_by(user_id=user.id).delete(synchronize_session=False)
    codes = ['-'.join(''.join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(4)) for _ in range(RECOVERY_CODES)]
    db.session.add_all(RecoveryCode(user_id=user.id, code_hash=hashed(code.replace('-', ''))) for code in codes)
    return codes


def codes_left(user):
    return RecoveryCode.query.filter_by(user_id=user.id).count()


def turn_off(user):
    user.two_step_salt = user.two_step_since = user.two_step_last = None
    RecoveryCode.query.filter_by(user_id=user.id).delete(synchronize_session=False)


def written_key(user):
    """The secret to type into the app when the image cannot be read."""
    key = base64.b32encode(_secret(user)).decode()
    return ' '.join(key[i:i + 4] for i in range(0, len(key), 4))


def picture(user):
    """The image that an authenticator app reads, as SVG made here: the secret is sent to nobody."""
    issuer = settings.get(settings.COMPANY)
    address = f"otpauth://totp/{quote(issuer, safe='')}:{quote(user.email, safe='')}?" + urlencode({'secret': written_key(user).replace(' ', ''), 'issuer': issuer}, quote_via=quote, safe='')
    return segno.make(address, error='m', micro=False).svg_inline(scale=5, border=4, light='#fff', dark='#000')


def protected():
    """How many active accounts use it, and how many there are."""
    active = User.query.filter(User.active)
    return active.filter(User.two_step_since.is_not(None)).count(), active.count()
