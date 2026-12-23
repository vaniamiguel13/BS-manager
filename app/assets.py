"""Versioned URLs and browser caching for the app's own static files."""
import hashlib
import os

from flask import current_app, request, url_for
from flask.sessions import SecureCookieSessionInterface

_digests = {}
YEAR = 'public, max-age=31536000, immutable'


def _digest(filename):
    path = os.path.join(current_app.static_folder, *filename.split('/'))
    try:
        info = os.stat(path)
        stamp = (info.st_mtime_ns, info.st_size)
        if _digests.get(path, (None,))[0] != stamp:
            with open(path, 'rb') as source:
                _digests[path] = stamp, hashlib.sha256(source.read()).hexdigest()[:12]
        return _digests[path][1]
    except OSError:
        return None


def asset(filename):
    """URL that changes with the file's content, so browsers can keep it until a release changes it."""
    return url_for('static', filename=filename, v=_digest(filename))


def is_file(response):
    """A static file itself, as opposed to the error page shown when it is missing."""
    return request.endpoint == 'static' and response.status_code < 400


def cache_policy():
    """Cache-Control for the current static response. Pages and records stay no-store."""
    filename, version = (request.view_args or {}).get('filename', ''), request.args.get('v')
    if version and version == _digest(filename):
        return YEAR
    # Fonts are referenced from the stylesheet without a version and only change with a rename.
    return 'public, max-age=2592000' if filename.endswith('.woff2') else 'no-cache'


class SessionInterface(SecureCookieSessionInterface):
    """Static files never depend on the session: no cookie and no Vary that would defeat caching."""

    def save_session(self, app, session, response):
        if not is_file(response):
            super().save_session(app, session, response)
