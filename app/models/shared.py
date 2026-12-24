"""Records used by every business module."""
from .. import db
from ..attendance_time import utc_now
from ..db_types import UTCDateTime


def one_of(column, values, name):
    """A check constraint that limits a column to the keys of a model's own list."""
    return db.CheckConstraint(f"{column} IN ({','.join(repr(value) for value in values)})", name=name)


def typed_project(**options):
    """The project name typed before projects had their own record. Nothing reads it any more. It stays
    so that a database update can prove that no existing record changed."""
    return db.Column("project", db.String(120), **{"default": "", **options})


class StoredFile(db.Model):
    """An uploaded document, kept in the database so the encrypted backup includes it."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    content_type = db.Column(db.String(50), nullable=False)
    size = db.Column(db.Integer, nullable=False)
    data = db.deferred(db.Column(db.LargeBinary, nullable=False))
    uploaded_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    uploaded_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    uploaded_by = db.relationship("User")


class RecordChange(db.Model):
    """Who changed what and when. Rows are only ever added.

    changes maps each field to [before, after]. Personal fields hold null instead, so the history
    can outlive an anonymised person.
    """
    __table_args__ = (db.Index("ix_record_change_record", "kind", "record_id"),)
    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(40), nullable=False)
    record_id = db.Column(db.Integer, nullable=False)
    title = db.Column(db.String(200), nullable=False, default="")
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), index=True)
    action = db.Column(db.String(20), nullable=False)
    changes = db.Column(db.JSON, nullable=False)
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    recorded_at = db.Column(UTCDateTime(), nullable=False, default=utc_now, index=True)
    actor = db.relationship("User")
