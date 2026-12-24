"""What each person is told, how they like their pages and the filters they keep."""
from .. import db
from ..attendance_time import utc_now
from ..db_types import UTCDateTime
from .shared import one_of


class Notification(db.Model):
    """One thing worth telling one person. The text is stored in Portuguese with its values apart, so it is shown
    in the language of whoever reads it. endpoint and place say which page it is about. Telling the same thing again replaces what was said before."""
    DECIDE, DECISION, TASK, MENTION, EVENT, DATE = "decidir", "decisao", "tarefa", "mencao", "evento", "prazo"
    KINDS = {DECIDE: "Pedidos por tratar", DECISION: "Respostas aos meus pedidos", TASK: "Tarefas que me atribuem",
             MENTION: "Comentários em que me chamam", EVENT: "Convites para eventos", DATE: "Datas próximas e prazos"}
    __table_args__ = (one_of("kind", KINDS, "ck_notification_kind"), db.UniqueConstraint("user_id", "key", name="uq_notification"),
                      db.Index("ix_notification_unread", "user_id", "read_at"))
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    kind = db.Column(db.String(20), nullable=False)
    key = db.Column(db.String(80), nullable=False)
    text = db.Column(db.String(200), nullable=False)
    values = db.Column(db.JSON, nullable=False)
    endpoint = db.Column(db.String(60), nullable=False)
    place = db.Column(db.JSON, nullable=False)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    read_at = db.Column(UTCDateTime())


class Preference(db.Model):
    """One choice of one person about how the app looks to them. Without it, the default applies."""
    __tablename__ = "user_preference"
    # Kinds of notification they do not want, cards of the home page they hid, and what they tried in What's new.
    QUIET, HIDDEN, TRIED = "notificacoes", "cartoes", "experimentadas"
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True)
    name = db.Column(db.String(40), primary_key=True)
    value = db.Column(db.JSON, nullable=False)


class SavedFilter(db.Model):
    """The filters of a list, kept under a name by one person."""
    __table_args__ = (db.UniqueConstraint("user_id", "page", "name", name="uq_saved_filter"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    page = db.Column(db.String(60), nullable=False)
    name = db.Column(db.String(60), nullable=False)
    filters = db.Column(db.String(500), nullable=False)
