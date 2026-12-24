"""Uploaded documents: what is accepted and how they are sent back."""
from io import BytesIO
from pathlib import PurePath
import unicodedata

from flask import current_app, request, send_file
from flask_login import current_user


LIMIT = 10 * 1024 * 1024
# The type comes from the first bytes, never from the name or what the browser says.
TYPES = (
    (b"%PDF-", "application/pdf", (".pdf",)),
    (b"\x89PNG\r\n\x1a\n", "image/png", (".png",)),
    (b"\xff\xd8\xff", "image/jpeg", (".jpg", ".jpeg")),
)


def accepts_upload(limit=LIMIT):
    """Let this view receive more than the small limit that applies everywhere else."""
    def mark(view):
        view.upload_limit = limit
        return view

    return mark


def upload_limit():
    """The larger limit of the current view, if it accepts files."""
    return getattr(current_app.view_functions.get(request.endpoint), "upload_limit", None)


def init_app(app):
    app.jinja_env.filters["file_size"] = format_size

    @app.before_request
    def raise_limit():
        # Runs before the CSRF check, which is the first to read the form.
        limit = upload_limit()
        if limit and request.method == "POST" and current_user.is_authenticated:
            request.max_content_length = limit + app.config["MAX_CONTENT_LENGTH"]
            request.max_form_memory_size = limit


def _clean_name(name, extensions):
    """The name without folders or control characters, ending in an extension that fits the content."""
    name = PurePath(name.replace("\\", "/")).name
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C").strip(" .") or "documento"
    if not name.lower().endswith(extensions):
        name += extensions[0]
    stem, dot, extension = name.rpartition(".")
    return stem[:200 - len(extension) - 1] + dot + extension


def read_upload(form, field, required=True):
    """Return a StoredFile for the uploaded document, or None after recording the problem."""
    from .models import StoredFile

    upload = request.files.get(field)
    if upload is None or not upload.filename:
        if required:
            form.fail(field, "Escolha um ficheiro.")
        return None
    data = upload.stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        form.fail(field, "O ficheiro tem mais de 10 MB.")
        return None
    for start, content_type, extensions in TYPES:
        if data.startswith(start):
            return StoredFile(name=_clean_name(upload.filename, extensions), content_type=content_type,
                              size=len(data), data=data, uploaded_by_id=current_user.id)
    form.fail(field, "Só são aceites ficheiros PDF, PNG ou JPEG.")
    return None


def send(stored):
    """Always a download: an uploaded file never opens as a page of this site."""
    return send_file(BytesIO(stored.data), mimetype=stored.content_type, as_attachment=True, download_name=stored.name)


def format_size(size):
    if size < 1024 * 1024:
        return f"{max(1, round(size / 1024))} KB"
    return f"{size / 1024 / 1024:.1f} MB"
