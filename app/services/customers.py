"""Rules for organisations: finding them, spotting duplicates, merging and importing."""
from datetime import datetime, time, timedelta
from itertools import groupby

from sqlalchemy import func, or_, select, text as sql_text

from .. import db, history
from ..attendance_time import local_to_utc, to_local, utc_now
from ..countries import COUNTRIES, clean_tax_number, valid_portuguese_tax_number
from ..csv_files import ImportFileError, csv_text, read_table
from ..forms import EMAIL
from ..i18n import CATALOG, gettext as _
from ..models import (Activity, Contact, Event, FollowUp, Opportunity, Organisation, OrganisationFile, OrganisationTag,
                      Pilot, Subscription, User)
from ..models.finance import Invoice
from ..models.projects import Project
from ..models.customers import search_key
from ..utils import now, today
from . import events, notices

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
            Event.organisation_id.is_not(None), Event.repeats == "", Event.start >= moment, Event.start <= now())),
        Organisation.id.in_(list(_met_again(since=moment.date()))),
    )


def _met_again(ids=None, since=None):
    """{organisation: the latest day one of its repeating events took place}"""
    found, moment = {}, now()
    query = Event.query.filter(Event.organisation_id.is_not(None), Event.repeats != "", Event.start <= moment)
    if ids is not None:
        query = query.filter(Event.organisation_id.in_(ids))
    if since is not None:
        query = query.filter(or_(Event.repeats_until.is_(None), Event.repeats_until >= since))
    for event in query.options(db.selectinload(Event.skips)):
        end = min(moment.date(), event.repeats_until) if event.repeats_until else moment.date()
        floor = max(event.start.date(), since) if since is not None else event.start.date()
        if floor > end:
            continue
        window = max(floor, end - timedelta(days=366))
        items = [item for item in events.occurrences(event, window, end + timedelta(days=1)) if item.start <= moment]
        if not items and window > floor:
            items = [item for item in events.occurrences(event, floor, window) if item.start <= moment]
        if items:
            latest = items[-1].start.date()
            found[event.organisation_id] = max(latest, found.get(event.organisation_id, latest))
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
    if not ids:
        return {}
    found = {}
    spoken = select(Activity.organisation_id, func.max(Activity.happened_at)).where(
        Activity.organisation_id.in_(ids), Activity.kind != Activity.NOTE).group_by(Activity.organisation_id)
    for organisation_id, moment in db.session.execute(spoken):
        found[organisation_id] = to_local(moment).date()
    met = select(Event.organisation_id, func.max(Event.start)).where(
        Event.organisation_id.in_(ids), Event.repeats == "", Event.start <= now()).group_by(Event.organisation_id)
    again = list(_met_again(ids=ids).items())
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


def settle_owner_notices(files, subs, old_owner_id, new_owner_id):
    """Settle expiring-file and renewal notices for people who no longer own these records."""
    if old_owner_id == new_owner_id or new_owner_id is None:
        return
    keys = [f"file:{item.id}" for item in files] + [f"renewal:{item.id}" for item in subs]
    if not keys:
        return
    if old_owner_id is not None:
        notices.settle(*keys, user_ids=[old_owner_id])
    else:
        others = [uid for uid, in db.session.query(User.id).filter(User.id != new_owner_id)]
        if others:
            notices.settle(*keys, user_ids=others)


def merge(keep, other):
    """Move everything from one organisation to the one that stays, which only gains missing details."""
    keep_before_owner, other_owner = keep.owner_id, other.owner_id
    keep_files, keep_subs = list(keep.files), list(keep.subscriptions)
    other_files, other_subs = list(other.files), list(other.subscriptions)
    changes = {"merged": ["", other.name]}
    changes |= history.change(keep, **{name: getattr(other, name) for name in ("tax_number", "address")
                                       if not getattr(keep, name) and getattr(other, name)})
    if keep.owner is None and other.owner is not None:
        changes |= history.change(keep, owner=other.owner)
    if keep.kind == Organisation.LEAD and other.kind == Organisation.CUSTOMER:
        changes |= history.change(keep, kind=other.kind)
    changes |= set_tags(keep, sorted({*keep.tags, *other.tags}))
    keep_owner = keep.owner.id if keep.owner else keep.owner_id
    settle_owner_notices(keep_files, keep_subs, keep_before_owner, keep_owner)
    settle_owner_notices(other_files, other_subs, other_owner, keep_owner)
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
    return OrganisationFile.query.join(Organisation).options(
        db.contains_eager(OrganisationFile.organisation), db.joinedload(OrganisationFile.file)).filter(
        Organisation.archived_at.is_(None), or_(Organisation.owner_id == user.id, Organisation.owner_id.is_(None)),
        OrganisationFile.expires_on.between(today() - timedelta(days=EXPIRY_DAYS), today() + timedelta(days=EXPIRY_DAYS)),
    ).order_by(OrganisationFile.expires_on, OrganisationFile.id).all()


def due_follow_ups(user, days=7):
    """This person's open steps that are late, for today or for the coming days."""
    return FollowUp.query.join(Organisation).options(db.contains_eager(FollowUp.organisation)).filter(
        Organisation.archived_at.is_(None), FollowUp.assignee_id == user.id, FollowUp.done_at.is_(None),
        FollowUp.due_on <= today() + timedelta(days=days)).order_by(FollowUp.due_on, FollowUp.id).all()


# ── CSV. The exported file can be edited and imported again. ──

COLUMNS = ("Organização", "Tipo", "NIF", "País", "Morada", "Etiquetas", "Contacto", "Função", "Email", "Telefone",
           "Não contactar")


def export_rows(organisations):
    """One row for each contact, and one for each organisation without contacts."""
    for organisation in organisations:
        base = [csv_text(organisation.name), _(Organisation.KINDS[organisation.kind]), csv_text(organisation.tax_number),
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


def read_import(rows):
    """Check every row without saving. Returns one item per organisation, with its contacts and problems."""
    kinds, countries, yes = _codes(Organisation.KINDS), _codes(COUNTRIES), {"sim", "yes", "1", "x", "true"}
    items, by_name, by_tax = [], {}, {}
    for number, (name, kind, tax_number, country, address, tags, person, role, email, phone, silent) in read_table(rows, COLUMNS, IMPORT_ROWS):
        problems = []
        choice = search_key(silent)
        # Skipping just this row could leave another copy of the contact without its opt-out.
        if silent and choice not in yes and choice not in {"nao", "no", "0", "false"}:
            raise ImportFileError(_("Na linha {n}, indique sim ou não em «Não contactar» ou deixe a célula em branco.", n=number))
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
        key = search_key(name)
        named, numbered = by_name.get(key), by_tax.get(tax_number)
        if named and tax_number and (named["tax_number"] not in ("", tax_number) or (numbered and numbered is not named)):
            items.append({"row": number, "name": name, "problems": [_("Verifique o nome e o NIF da organização.")], "contacts": []})
            continue
        item = named or numbered
        if item is None:
            item = {"row": number, "name": name, "kind": kind, "tax_number": tax_number, "country": country, "address": address,
                    "aliases": set(), "tags": tags, "contacts": [], "problems": [], "existing": None}
            items.append(item)
        by_name[key] = item
        item["aliases"].add(key)
        if tax_number:
            item["tax_number"] = tax_number
            by_tax[tax_number] = item
        if person:
            item["contacts"].append({"name": person, "role": role, "email": email, "phone": phone, "do_not_contact": choice in yes})
    _match_existing([item for item in items if not item["problems"]])
    _new_contacts(items)
    return items


def _matching_contact(by_email, email):
    """Among contacts with the same name, a missing address matches the first one."""
    if not email:
        return next(iter(by_email.values()), None)
    return by_email.get(email) or by_email.get("")


def _match_existing(items):
    """Point each imported organisation at the one already here."""
    if not items:
        return
    aliases = {key for item in items for key in item["aliases"]}
    taxes = {item["tax_number"] for item in items if item["tax_number"]}
    active = Organisation.query.filter(Organisation.archived_at.is_(None), or_(
        Organisation.name_key.in_(aliases), Organisation.tax_number.in_(taxes))).options(db.selectinload(Organisation.contacts))
    names, numbers = {}, {}
    for organisation in active:
        names.setdefault(organisation.name_key, set()).add(organisation)
        if organisation.tax_number:
            numbers.setdefault(organisation.tax_number, set()).add(organisation)
    for item in items:
        tax = item["tax_number"]
        # Duplicate names and tax numbers are allowed. Every known identifier must agree.
        matches = [names[key] for key in item["aliases"] if key in names]
        if tax in numbers:
            matches.append(numbers[tax])
        if not matches:
            continue
        candidates = set.intersection(*matches)
        found = candidates.pop() if len(candidates) == 1 else None
        if not found or (tax and found.tax_number not in ("", tax)):
            item["problems"].append(_("Verifique o nome e o NIF da organização."))
            continue
        item["existing"] = found


def _new_contacts(items):
    """Names and tax numbers in separate groups can lead to the same stored organisation."""
    known, pending = {}, {}
    for item in items:
        if item["problems"]:
            continue
        existing = item["existing"]
        if existing and existing not in known:
            known[existing] = {}
            for contact in existing.contacts:
                known[existing].setdefault(contact.name_key, {})[contact.email] = contact
        contacts, item["contacts"] = item["contacts"], []
        for values in contacts:
            name, email = search_key(values["name"]), values["email"]
            by_email = pending.setdefault((existing or item["row"], name), {})
            duplicate = _matching_contact(by_email, email)
            if duplicate is None:
                # A row without an address can also match later rows in the file.
                by_email[email] = values
                if not existing or not _matching_contact(known[existing].get(name, {}), email):
                    item["contacts"].append(values)
            elif values["do_not_contact"]:
                duplicate["do_not_contact"] = True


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
