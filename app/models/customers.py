"""Organisations and everything that happens with them before and after a contract."""
import unicodedata

from sqlalchemy.orm import validates

from .. import db
from ..attendance_time import utc_now
from ..db_types import UTCDateTime
from .shared import one_of


def search_key(value):
    """Lower case without accents or repeated spaces, so "São  João" and "sao joao" match."""
    text = unicodedata.normalize("NFKD", value or "")
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).casefold().split())


class Organisation(db.Model):
    """A hospital or company: possible customer, customer, partner or supplier."""
    LEAD, CUSTOMER = "potencial", "cliente"
    KINDS = {LEAD: "Potencial cliente", CUSTOMER: "Cliente", "parceiro": "Parceiro", "fornecedor": "Fornecedor"}

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    name_key = db.Column(db.String(400), nullable=False, index=True)
    kind = db.Column(db.String(20), nullable=False, default=LEAD, index=True)
    tax_number = db.Column(db.String(20), nullable=False, default="", index=True)
    country = db.Column(db.String(2), nullable=False, default="PT")
    address = db.Column(db.String(500), nullable=False, default="")
    owner_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    archived_at = db.Column(UTCDateTime())
    merged_into_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), index=True)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (one_of("kind", KINDS, "ck_organisation_kind"),)

    owner = db.relationship("User")
    merged_into = db.relationship("Organisation", remote_side=[id])
    tag_rows = db.relationship("OrganisationTag", cascade="all, delete-orphan", order_by="OrganisationTag.tag")
    contacts = db.relationship("Contact", back_populates="organisation", order_by="Contact.name_key")
    opportunities = db.relationship("Opportunity", back_populates="organisation", order_by="Opportunity.id.desc()")
    pilots = db.relationship("Pilot", back_populates="organisation", order_by="Pilot.starts_on.desc()")
    files = db.relationship("OrganisationFile", back_populates="organisation", order_by="OrganisationFile.id.desc()")
    follow_ups = db.relationship("FollowUp", back_populates="organisation", order_by="FollowUp.due_on, FollowUp.id")

    @validates("name")
    def _index_name(self, _key, value):
        self.name_key = search_key(value)
        return value

    @property
    def tags(self):
        return [row.tag for row in self.tag_rows]


class OrganisationTag(db.Model):
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), primary_key=True)
    tag = db.Column(db.String(40), primary_key=True, index=True)


class Contact(db.Model):
    """A person at an organisation. Only the work details needed to reach them."""
    PRIVATE = ("name", "email", "phone")

    id = db.Column(db.Integer, primary_key=True)
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    name_key = db.Column(db.String(240), nullable=False, index=True)
    role = db.Column(db.String(120), nullable=False, default="")
    email = db.Column(db.String(255), nullable=False, default="", index=True)
    phone = db.Column(db.String(40), nullable=False, default="")
    do_not_contact = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    organisation = db.relationship("Organisation", back_populates="contacts")

    @validates("name")
    def _index_name(self, _key, value):
        self.name_key = search_key(value)
        return value


class Opportunity(db.Model):
    """A possible sale, from the first contact to won or lost."""
    WON, LOST = "ganho", "perdido"
    OPEN_STAGES = {"novo": "Novo", "contactado": "Contactado", "demonstracao": "Demonstração", "piloto": "Piloto",
                   "proposta": "Proposta"}
    STAGES = {**OPEN_STAGES, WON: "Ganho", LOST: "Perdido"}
    LOST_REASONS = {"preco": "Preço", "orcamento": "Sem orçamento", "concorrente": "Escolheu um concorrente",
                    "momento": "Adiado sem data", "adequacao": "Não serve a necessidade", "resposta": "Sem resposta",
                    "outro": "Outro motivo"}

    id = db.Column(db.Integer, primary_key=True)
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    stage = db.Column(db.String(20), nullable=False, default="novo", index=True)
    value_cents = db.Column(db.BigInteger)
    expected_on = db.Column(db.Date)
    owner_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    lost_reason = db.Column(db.String(20))
    lost_note = db.Column(db.String(500), nullable=False, default="")
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    closed_on = db.Column(db.Date, index=True)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        one_of("stage", STAGES, "ck_opportunity_stage"),
        one_of("lost_reason", LOST_REASONS, "ck_opportunity_lost_reason"),
        db.CheckConstraint("value_cents >= 0", name="ck_opportunity_value"),
        db.CheckConstraint("(closed_on IS NOT NULL) = (stage IN ('ganho','perdido'))", name="ck_opportunity_closed"),
        db.CheckConstraint("(lost_reason IS NOT NULL) = (stage = 'perdido')", name="ck_opportunity_lost"),
    )
    organisation = db.relationship("Organisation", back_populates="opportunities")
    owner = db.relationship("User")

    @property
    def is_open(self):
        return self.stage in self.OPEN_STAGES


class Activity(db.Model):
    """Something said or done with an organisation."""
    NOTE = "nota"
    KINDS = {"chamada": "Chamada", "reuniao": "Reunião", "email": "Email", NOTE: "Nota"}

    id = db.Column(db.Integer, primary_key=True)
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), nullable=False)
    kind = db.Column(db.String(20), nullable=False)
    happened_at = db.Column(UTCDateTime(), nullable=False)
    body = db.Column(db.String(4000), nullable=False)
    author_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    __table_args__ = (one_of("kind", KINDS, "ck_activity_kind"),
                      db.Index("ix_activity_organisation", "organisation_id", "happened_at"))
    author = db.relationship("User")


class FollowUp(db.Model):
    """The next step with an organisation: what, when and who."""
    id = db.Column(db.Integer, primary_key=True)
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    due_on = db.Column(db.Date, nullable=False)
    assignee_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    done_at = db.Column(UTCDateTime())
    done_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (db.Index("ix_follow_up_assignee", "assignee_id", "due_on"),)
    organisation = db.relationship("Organisation", back_populates="follow_ups")
    assignee = db.relationship("User", foreign_keys=[assignee_id])
    done_by = db.relationship("User", foreign_keys=[done_by_id])


class Pilot(db.Model):
    """A trial at one or more sites, with what would make it a success."""
    PLANNED = "planeado"
    STATUSES = {PLANNED: "Planeado", "curso": "Em curso", "sucesso": "Concluído com sucesso",
                "insucesso": "Concluído sem sucesso", "cancelado": "Cancelado"}
    FINISHED = ("sucesso", "insucesso")

    id = db.Column(db.Integer, primary_key=True)
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    sites = db.Column(db.String(1000), nullable=False, default="")
    starts_on = db.Column(db.Date, nullable=False)
    ends_on = db.Column(db.Date)
    criteria = db.Column(db.String(2000), nullable=False, default="")
    status = db.Column(db.String(20), nullable=False, default=PLANNED)
    outcome = db.Column(db.String(2000), nullable=False, default="")
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (one_of("status", STATUSES, "ck_pilot_status"),
                      db.CheckConstraint("ends_on >= starts_on", name="ck_pilot_dates"))
    organisation = db.relationship("Organisation", back_populates="pilots")


class OrganisationFile(db.Model):
    """A document about an organisation, with an optional date to act on."""
    KINDS = {"contrato": "Contrato", "proposta": "Proposta", "confidencialidade": "Acordo de confidencialidade",
             "outro": "Outro documento"}

    id = db.Column(db.Integer, primary_key=True)
    organisation_id = db.Column(db.Integer, db.ForeignKey("organisation.id"), nullable=False, index=True)
    file_id = db.Column(db.Integer, db.ForeignKey("stored_file.id"), nullable=False, unique=True)
    kind = db.Column(db.String(20), nullable=False)
    expires_on = db.Column(db.Date, index=True)
    __table_args__ = (one_of("kind", KINDS, "ck_organisation_file_kind"),)
    organisation = db.relationship("Organisation", back_populates="files")
    file = db.relationship("StoredFile")

    @property
    def title(self):
        return self.file.name
