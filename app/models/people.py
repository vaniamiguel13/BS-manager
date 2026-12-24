"""What the company keeps about its people: records, equipment, documents, training, checklists and announcements."""
from .. import db
from ..attendance_time import utc_now
from ..db_types import UTCDateTime
from .shared import one_of


class StaffRecord(db.Model):
    """Details about one person's work. Colleagues only see the work contacts, the role and who they answer to."""
    CONTRACTS = {"semtermo": "Sem termo", "certo": "A termo certo", "incerto": "A termo incerto", "servicos": "Prestação de serviços", "bolsa": "Bolsa", "estagio": "Estágio"}
    PRIVATE = ("phone", "emergency_name", "emergency_relation", "emergency_phone", "birthday")

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, unique=True)
    job_title = db.Column(db.String(120), nullable=False, default="")
    department = db.Column(db.String(120), nullable=False, default="")
    phone = db.Column(db.String(40), nullable=False, default="")
    # Reviews this person's leave and attendance corrections.
    manager_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    starts_on = db.Column(db.Date)
    contract = db.Column(db.String(20))
    contract_ends_on = db.Column(db.Date)
    probation_ends_on = db.Column(db.Date)
    emergency_name = db.Column(db.String(120), nullable=False, default="")
    emergency_relation = db.Column(db.String(60), nullable=False, default="")
    emergency_phone = db.Column(db.String(40), nullable=False, default="")
    # Day and month in the year 2000. Only stored when the person wants colleagues to know.
    birthday = db.Column(db.Date)
    shares_anniversary = db.Column(db.Boolean, nullable=False, default=False)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (
        one_of("contract", CONTRACTS, "ck_staff_record_contract"),
        db.CheckConstraint("manager_id <> user_id", name="ck_staff_record_manager"),
        db.CheckConstraint("contract_ends_on >= starts_on AND probation_ends_on >= starts_on", name="ck_staff_record_dates"),
    )

    user = db.relationship("User", foreign_keys=[user_id], back_populates="record")
    manager = db.relationship("User", foreign_keys=[manager_id])

    @property
    def name(self):
        return self.user.name


class Equipment(db.Model):
    KINDS = {"portatil": "Portátil", "telemovel": "Telemóvel", "monitor": "Monitor", "acessorio": "Acessório", "chave": "Chave ou cartão", "outro": "Outro"}

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(20), nullable=False)
    name = db.Column(db.String(120), nullable=False)
    serial = db.Column(db.String(80), nullable=False, default="")
    bought_on = db.Column(db.Date)
    warranty_until = db.Column(db.Date)
    note = db.Column(db.String(1000), nullable=False, default="")
    retired_on = db.Column(db.Date)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (one_of("kind", KINDS, "ck_equipment_kind"),)

    loans = db.relationship("EquipmentLoan", back_populates="equipment", order_by="EquipmentLoan.from_on.desc(), EquipmentLoan.id.desc()")

    @property
    def loan(self):
        """Who has it now, if anyone."""
        return next((item for item in self.loans if item.until_on is None), None)


class EquipmentLoan(db.Model):
    """One person had this equipment from one day until another. Rows are never deleted."""
    id = db.Column(db.Integer, primary_key=True)
    equipment_id = db.Column(db.Integer, db.ForeignKey("equipment.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    from_on = db.Column(db.Date, nullable=False)
    until_on = db.Column(db.Date)
    note = db.Column(db.String(500), nullable=False, default="")
    __table_args__ = (
        db.CheckConstraint("until_on >= from_on", name="ck_equipment_loan_dates"),
        db.Index("uq_equipment_loan_open", "equipment_id", unique=True, postgresql_where=db.text("until_on IS NULL"), sqlite_where=db.text("until_on IS NULL")),
    )

    equipment = db.relationship("Equipment", back_populates="loans")
    user = db.relationship("User")


class Document(db.Model):
    """A policy or another document for everyone, or for one person when user_id is set."""
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), index=True)
    needs_reading = db.Column(db.Boolean, nullable=False, default=False)
    edition = db.Column(db.Integer, nullable=False, default=1)
    # Whoever confirmed this edition or a later one has nothing to read again.
    read_from = db.Column(db.Integer, nullable=False, default=1)
    archived_at = db.Column(UTCDateTime())
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}

    user = db.relationship("User")
    editions = db.relationship("DocumentEdition", back_populates="document", order_by="DocumentEdition.number.desc()")
    readings = db.relationship("DocumentReading", back_populates="document")

    @property
    def current(self):
        return next(item for item in self.editions if item.number == self.edition)


class DocumentEdition(db.Model):
    """The content at one moment. It never changes, so a confirmation always points to what was read."""
    document_id = db.Column(db.Integer, db.ForeignKey("document.id"), primary_key=True)
    number = db.Column(db.Integer, primary_key=True)
    body = db.Column(db.Text, nullable=False, default="")
    file_id = db.Column(db.Integer, db.ForeignKey("stored_file.id"))
    published_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    published_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)

    document = db.relationship("Document", back_populates="editions")
    file = db.relationship("StoredFile")
    published_by = db.relationship("User")


class DocumentReading(db.Model):
    """Someone confirmed that they read an edition."""
    document_id = db.Column(db.Integer, db.ForeignKey("document.id"), primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), primary_key=True, index=True)
    edition = db.Column(db.Integer, primary_key=True)
    read_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)

    document = db.relationship("Document", back_populates="readings")
    user = db.relationship("User")


class Training(db.Model):
    """A course or certificate, private to the person and People."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    provider = db.Column(db.String(120), nullable=False, default="")
    done_on = db.Column(db.Date, nullable=False)
    expires_on = db.Column(db.Date, index=True)
    file_id = db.Column(db.Integer, db.ForeignKey("stored_file.id"))
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (db.CheckConstraint("expires_on >= done_on", name="ck_training_dates"),)

    user = db.relationship("User")
    file = db.relationship("StoredFile")


class StaffChecklist(db.Model):
    """What has to be done when someone joins or leaves."""
    JOINING, LEAVING = "entrada", "saida"
    KINDS = {JOINING: "Entrada", LEAVING: "Saída"}

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    kind = db.Column(db.String(10), nullable=False)
    due_on = db.Column(db.Date, nullable=False)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(UTCDateTime(), nullable=False, default=utc_now)
    __table_args__ = (one_of("kind", KINDS, "ck_staff_checklist_kind"),)

    user = db.relationship("User", foreign_keys=[user_id])
    steps = db.relationship("StaffStep", back_populates="checklist", order_by="StaffStep.id", cascade="all, delete-orphan")

    @property
    def left(self):
        return sum(step.done_at is None for step in self.steps)


class StaffStep(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    checklist_id = db.Column(db.Integer, db.ForeignKey("staff_checklist.id"), nullable=False, index=True)
    title = db.Column(db.String(200), nullable=False)
    done_at = db.Column(UTCDateTime())
    done_by_id = db.Column(db.Integer, db.ForeignKey("user.id"))

    checklist = db.relationship("StaffChecklist", back_populates="steps")
    done_by = db.relationship("User")


class ChecklistTemplate(db.Model):
    """The steps a new checklist starts with, one per line."""
    kind = db.Column(db.String(10), primary_key=True)
    steps = db.Column(db.Text, nullable=False)


class Announcement(db.Model):
    """A message for everyone, on the home page between two dates."""
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    body = db.Column(db.String(2000), nullable=False, default="")
    starts_on = db.Column(db.Date, nullable=False)
    ends_on = db.Column(db.Date, nullable=False, index=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    version = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    __table_args__ = (db.CheckConstraint("ends_on >= starts_on", name="ck_announcement_dates"),)

    created_by = db.relationship("User")
