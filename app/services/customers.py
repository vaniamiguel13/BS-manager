"""Rules for organisations: finding them, spotting duplicates, merging and importing."""
from datetime import datetime, time, timedelta
from itertools import groupby

from sqlalchemy import func, or_, select, text as sql_text

from .. import db, history
from ..attendance_time import local_to_utc, to_local, utc_now
from ..countries import COUNTRIES, clean_tax_number, valid_portuguese_tax_number
from ..csv_files import csv_text
from ..forms import EMAIL
from ..i18n import CATALOG, gettext as _
from ..models import (Activity, Contact, Event, FollowUp, Opportunity, Organisation, OrganisationFile, OrganisationTag,
                      Pilot, Subscription)
from ..models.finance import Invoice
from ..models.projects import Project
from ..models.customers import search_key
from ..utils import now, today
from . import events

QUIET_DAYS = 30
# Whom we should be speaking with: suppliers and partners do not go quiet.
SALES_KINDS = (Organisation.LEAD, Organisation.CUSTOMER)
EXPIRY_DAYS = 30
IMPORT_ROWS = 2000


def _contacted_since(moment):
    """Organisations spoken with since a local moment: a call, meeting or email, or a calendar meeting."""
    return or_(
        Organisation.id.in_(select(Activity.organisation_id).where(
            Activity.kind != Activity.NOTE, Activity.happened_at >= local_to_utc(moment, fold=0))),
        Organisation.id.in_(select(Event.organisation_id).where(
            Event.organisation_id.is_not(None), Event.start >= moment, Event.start <= now())),
        Organisation.id.in_([key for key, day in _met_again().items() if day >= moment.date()]),
    )


def _met_again():
    """{organisation: the latest day one of its repeating events took place}"""
    found, moment = {}, now()
    for event in Event.query.filter(Event.organisation_id.is_not(None), Event.repeats != "", Event.start <= moment):
        for item in events.occurrences(event, max(event.start.date(), moment.date() - timedelta(days=366)), moment.date() + timedelta(days=1)):
            if item.start <= moment:
                found[event.organisation_id] = max(item.start.date(), found.get(event.organisation_id, item.start.date()))
    return found


def search(text="", kind="", tag="", owner_id=None, state=""):
    """Organisations that match every filter given, by name."""
    query = Organisation.query.filter(
        Organisation.archived_at.is_not(None) if state == "arquivadas" else Organisation.archived_at.is_(None))
    if state == "arquivadas":
        query = query.filter(Organisation.merged_into_id.is_(None))
    key = search_key(text)
    if key:
        people = select(Contact.organisation_id).where(or_(Contact.name_key.contains(key, autoescape=True),
                                                           Contact.email.contains(key, autoescape=True)))
        tax_number = clean_tax_number(text, "PT")
        query = query.filter(or_(Organisation.name_key.contains(key, autoescape=True), Organisation.id.in_(people),
                                 Organisation.tax_number.startswith(tax_number, autoescape=True) if tax_number else False))
    if kind:
        query = query.filter_by(kind=kind)
    if tag:
        query = query.filter(Organisation.tag_rows.any(OrganisationTag.tag == tag))
    if owner_id:
        query = query.filter_by(owner_id=owner_id)
    if state == "paradas":
        since = datetime.combine(today() - timedelta(days=QUIET_DAYS), time.min)
        query = query.filter(Organisation.kind.in_(SALES_KINDS), Organisation.created_at < local_to_utc(since, fold=0),
                             ~_contacted_since(since))
    return query.order_by(Organisation.name_key, Organisation.id)


def last_contacts(ids):
    """The local date each organisation was last spoken with."""
    found = {}
    spoken = select(Activity.organisation_id, func.max(Activity.happened_at)).where(
        Activity.organisation_id.in_(ids), Activity.kind != Activity.NOTE).group_by(Activity.organisation_id)
    for organisation_id, moment in db.session.execute(spoken):
        found[organisation_id] = to_local(moment).date()
    met = select(Event.organisation_id, func.max(Event.start)).where(
        Event.organisation_id.in_(ids), Event.start <= now()).group_by(Event.organisation_id)
    again = [(key, day) for key, day in _met_again().items() if key in ids]
    for organisation_id, day in [*((key, moment.date()) for key, moment in db.session.execute(met)), *again]:
        found[organisation_id] = max(day, found.get(organisation_id, day))
    return found


def all_tags():
    return list(db.session.scalars(select(OrganisationTag.tag).distinct().order_by(OrganisationTag.tag)))


def set_tags(organisation, tags):
    """Replace the tags and return the change for the history."""
    before = organisation.tags
    if tags == before:
        return {}
    kept = {row.tag: row for row in organisation.tag_rows}
    organisation.tag_rows = [kept.get(tag) or OrganisationTag(tag=tag) for tag in tags]
    history.touch(organisation)
    return {"tags": [", ".join(before), ", ".join(tags)]}


def parse_tags(text):
    return sorted({" ".join(tag.split()).lower() for tag in text.split(",") if tag.strip()})


def duplicates(name, tax_number, ignore=None):
    """Active organisations that share the name or the tax number."""
    same = [Organisation.name_key == search_key(name)]
    if tax_number:
        same.append(Organisation.tax_number == tax_number)
    return Organisation.query.filter(Organisation.archived_at.is_(None), Organisation.id != (ignore or 0), or_(*same)) \
        .order_by(Organisation.name_key).limit(5).all()


def merge(keep, other):
    """Move everything from one organisation to the one that stays, which only gains missing details."""
    changes = {"merged": ["", other.name]}
    changes |= history.change(keep, **{name: getattr(other, name) for name in ("tax_number", "address")
                                       if not getattr(keep, name) and getattr(other, name)})
    if keep.owner is None and other.owner is not None:
        changes |= history.change(keep, owner=other.owner)
    if keep.kind == Organisation.LEAD and other.kind == Organisation.CUSTOMER:
        changes |= history.change(keep, kind=other.kind)
    changes |= set_tags(keep, sorted({*keep.tags, *other.tags}))
    for model in (Contact, Opportunity, Activity, FollowUp, Pilot, OrganisationFile, Event, Subscription, Invoice, Project):
        db.session.execute(db.update(model).where(model.organisation_id == other.id).values(organisation_id=keep.id)
                           .execution_options(synchronize_session=False))
    # Addresses of the merged record, and of anything merged into it before, lead to the one that stays.
    db.session.execute(db.update(Organisation).where(Organisation.merged_into_id == other.id)
                       .values(merged_into_id=keep.id).execution_options(synchronize_session=False))
    other.merged_into_id, other.archived_at = keep.id, utc_now()
    history.record("juntou", keep, changes)


def becomes_customer(organisation):
    """A first sale or paid subscription turns a possible customer into a customer."""
    if organisation.kind != Organisation.LEAD:
        return ""
    history.save(organisation, kind=Organisation.CUSTOMER)
    return " " + _("{name} passou a cliente.", name=organisation.name)


def expiring_files(user):
    """Documents that need a decision soon: this person's organisations, or those without an owner."""
    return OrganisationFile.query.join(Organisation).filter(
        Organisation.archived_at.is_(None), or_(Organisation.owner_id == user.id, Organisation.owner_id.is_(None)),
        OrganisationFile.expires_on.between(today() - timedelta(days=EXPIRY_DAYS), today() + timedelta(days=EXPIRY_DAYS)),
    ).order_by(OrganisationFile.expires_on, OrganisationFile.id).all()


def due_follow_ups(user, days=7):
    """This person's open steps that are late, for today or for the coming days."""
    return FollowUp.query.join(Organisation).filter(
        Organisation.archived_at.is_(None), FollowUp.assignee_id == user.id, FollowUp.done_at.is_(None),
        FollowUp.due_on <= today() + timedelta(days=days)).order_by(FollowUp.due_on, FollowUp.id).all()


# ── CSV. The exported file can be edited and imported again. ──

COLUMNS = ("Organização", "Tipo", "NIF", "País", "Morada", "Etiquetas", "Contacto", "Função", "Email", "Telefone",
           "Não contactar")


def export_rows(organisations):
    """One row for each contact, and one for each organisation without contacts."""
    for organisation in organisations:
        base = [csv_text(organisation.name), _(Organisation.KINDS[organisation.kind]), organisation.tax_number,
                organisation.country, csv_text(organisation.address), csv_text(", ".join(organisation.tags))]
        for contact in organisation.contacts or [None]:
            yield base + ([csv_text(contact.name), csv_text(contact.role), csv_text(contact.email), csv_text(contact.phone),
                           _("Sim") if contact.do_not_contact else ""] if contact else [""] * 5)


def _codes(options):
    """Every accepted spelling of a choice: its code and its label in both languages."""
    accepted = {}
    for code, label in options.items():
        accepted |= {search_key(code): code, search_key(label): code, search_key(CATALOG.get(label, label)): code}
    return accepted


class ImportFileError(ValueError):
    """The file as a whole cannot be used."""


def _columns(header):
    names = {search_key(name): index for index, column in enumerate(COLUMNS) for name in (column, CATALOG.get(column, column))}
    found = {names[search_key(cell)]: position for position, cell in enumerate(header) if search_key(cell) in names}
    if 0 not in found:
        raise ImportFileError(_("Falta a coluna «{column}» na primeira linha.", column=_(COLUMNS[0])))
    return found


def read_import(rows):
    """Check every row without saving. Returns one item per organisation, with its contacts and problems."""
    if not rows:
        raise ImportFileError(_("O ficheiro está vazio."))
    columns = _columns(rows[0])
    if len(rows) - 1 > IMPORT_ROWS:
        raise ImportFileError(_("O ficheiro tem mais de {limit} linhas. Divida-o em partes.", limit=IMPORT_ROWS))
    kinds, countries, yes = _codes(Organisation.KINDS), _codes(COUNTRIES), {"sim", "yes", "1", "x", "true"}
    items, by_name = [], {}
    for number, row in enumerate(rows[1:], start=2):
        cell = {index: row[position].strip() if position < len(row) else "" for index, position in columns.items()}
        name, kind, tax_number, country, address, tags, person, role, email, phone, silent = (cell.get(i, "") for i in range(len(COLUMNS)))
        problems = []
        country = countries.get(search_key(country)) if country else "PT"
        kind = kinds.get(search_key(kind)) if kind else Organisation.LEAD
        tax_number = clean_tax_number(tax_number, country)
        tags, email = parse_tags(tags), email.lower()
        if not name:
            problems.append(_("Falta o nome da organização."))
        if kind is None:
            problems.append(_("Tipo desconhecido."))
        if country is None:
            problems.append(_("País desconhecido."))
        if country == "PT" and tax_number and not valid_portuguese_tax_number(tax_number):
            problems.append(_("NIF inválido."))
        if email and not EMAIL.fullmatch(email):
            problems.append(_("Email inválido."))
        if not person and (role or email or phone):
            problems.append(_("Falta o nome do contacto."))
        limits = ((name, 200), (tax_number, 20), (address, 500), (person, 120), (role, 120), (email, 255), (phone, 40), *((tag, 40) for tag in tags))
        if any(len(value) > limit for value, limit in limits):
            problems.append(_("Um dos textos é demasiado longo."))
        if problems:
            items.append({"row": number, "name": name or "—", "problems": problems, "contacts": []})
            continue
        item = by_name.get(search_key(name))
        if item is None:
            item = by_name[search_key(name)] = {
                "row": number, "name": name, "kind": kind, "tax_number": tax_number, "country": country, "address": address,
                "tags": tags, "contacts": [], "problems": [], "existing": None}
            items.append(item)
        if person and not any(_same_person(other, person, email) for other in item["contacts"]):
            item["contacts"].append({"name": person, "role": role, "email": email, "phone": phone,
                                     "do_not_contact": search_key(silent) in yes})
    _match_existing([item for item in items if not item["problems"]])
    return items


def _same_person(other, name, email):
    return search_key(other["name"]) == search_key(name) and (not email or not other["email"] or other["email"] == email)


def _match_existing(items):
    """Point each imported organisation at the one already here, keeping only contacts it lacks."""
    active = Organisation.query.filter(Organisation.archived_at.is_(None)).options(db.selectinload(Organisation.contacts)).all()
    names = {organisation.name_key: organisation for organisation in active}
    numbers = {organisation.tax_number: organisation for organisation in active if organisation.tax_number}
    for item in items:
        found = item["existing"] = names.get(search_key(item["name"])) or numbers.get(item["tax_number"])
        if found:
            known = [{"name": contact.name, "email": contact.email} for contact in found.contacts]
            item["contacts"] = [contact for contact in item["contacts"]
                                if not any(_same_person(other, contact["name"], contact["email"]) for other in known)]


def lock_import():
    """One import at a time, so two people sending the same file do not create everything twice."""
    if db.session.get_bind().dialect.name == "postgresql":
        db.session.execute(sql_text("LOCK TABLE organisation IN SHARE ROW EXCLUSIVE MODE"))


def save_import(items, owner):
    """Create what read_import found to be new. Existing organisations only gain contacts."""
    created = contacts = 0
    for item in items:
        if item["problems"]:
            continue
        organisation = item["existing"]
        if organisation is None:
            organisation = Organisation(**{name: item[name] for name in ("name", "kind", "tax_number", "country", "address")}, owner=owner)
            organisation.tag_rows = [OrganisationTag(tag=tag) for tag in item["tags"]]
            db.session.add(organisation)
            db.session.flush()
            history.record("importou", organisation)
            created += 1
        for values in item["contacts"]:
            contact = Contact(organisation_id=organisation.id, **values)
            db.session.add(contact)
            db.session.flush()
            history.record("importou", contact)
            contacts += 1
    return created, contacts


# ── Commercial report ──

def report(first, last):
    """Open opportunities now, and those closed between two dates."""
    open_items = Opportunity.query.join(Organisation).filter(
        Opportunity.stage.in_(Opportunity.OPEN_STAGES), Organisation.archived_at.is_(None)).all()
    closed = Opportunity.query.filter(Opportunity.closed_on.between(first, last)).all()

    def total(items):
        return sum(item.value_cents or 0 for item in items)

    stages = [(stage, len(items), total(items)) for stage in Opportunity.OPEN_STAGES
              for items in [[item for item in open_items if item.stage == stage]]]
    month = today().replace(day=1)
    dated = sorted((item for item in open_items if item.expected_on and item.expected_on >= month), key=lambda item: item.expected_on)
    months = [(day, len(items), total(items)) for day, group in groupby(dated, key=lambda item: item.expected_on.replace(day=1))
              for items in [list(group)]]
    won = [item for item in closed if item.stage == Opportunity.WON]
    lost = [item for item in closed if item.stage == Opportunity.LOST]
    reasons = sorted(((reason, len(items), total(items)) for reason in Opportunity.LOST_REASONS
                      for items in [[item for item in lost if item.lost_reason == reason]] if items), key=lambda row: -row[1])
    return {
        "stages": stages, "months": months, "reasons": reasons, "open": (len(open_items), total(open_items)),
        "won": (len(won), total(won)), "lost": (len(lost), total(lost)),
        "win_rate": round(100 * len(won) / len(closed)) if closed else None,
        "late": sum(1 for item in open_items if item.expected_on and item.expected_on < today()),
        "undated": sum(1 for item in open_items if not item.expected_on),
    }
