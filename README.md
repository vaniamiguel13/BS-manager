# BS-manager

BS-manager is a small internal staff-management prototype. Its initial scope is
attendance, work logs, leave and absences, the team calendar, and account
administration. Customers, sales opportunities, subscriptions, finance, projects,
staff records and monthly hours were added next. The other modules follow the [roadmap](docs/ROADMAP.md).

## Status and safety

The original functional MVP is implemented and verified locally with synthetic
data: attendance, work logs, leave, calendar and account administration. See the
[requirements checklist](docs/REQUIREMENTS.md) for behavior and evidence.
The synthetic preview was updated to the reviewed application release on
2026-11-01 behind its separate Cloudflare Access policy. Its actual encrypted
pre-update backup has been restored successfully in an isolated Mac database. No real staff records should be entered yet.
Runtime/restart recovery and an operator-confirmed public sign-in passed. Broader
hosted role/identity acceptance, company policy sign-off, production placement and
independent off-host backup ownership remain production gates. Hosted CI runs on every push to `develop`. See the
[remaining-work tracker](docs/TASKS.md) for current implementation and release gaps.
The [2026-11-01 release validation](docs/RELEASE_READINESS.md) records the latest
checks and distinguishes local acceptance, verified deployment and remaining
live acceptance gates.

The recommended local path is Docker Compose with PostgreSQL. The web container
uses a restricted database role; only the one-off migration/admin service uses
the database owner credentials. Normal web workers do not create schemas, run
migrations, or seed accounts.

## Workspace layout and theme

The product is labelled **Management**, alongside the original project logo.
Desktop navigation uses a full-width top bar; phones use a bottom navigation dock.
The daily pages are always visible and the module pages are grouped under "Mais" ("More"), so
new modules do not make the bar wider. The light/dark button beside PT/EN remembers a browser-local preference and
uses the system theme before a choice is saved. It is also available before login.

## Interface language

Choose **PT** or **EN** at the top right, including on the sign-in page. Portuguese
is the default; the choice is remembered in the current browser. Labels, feedback,
calendar controls and CSV headings follow that choice. Entered names, notes,
projects and retained record contents remain in their original language.

## Local Docker setup

Requirements: Docker Engine with the Compose plugin and Python 3 for the setup helper.
Use a fresh development volume. Existing prototype databases are not automatically
converted; preserve them separately instead of stamping them at the new revision.

```bash
python3 scripts/setup-local.py
docker compose run --build --rm migrate
docker compose run --rm migrate flask --app wsgi create-admin
docker compose up -d --wait
```

What it does: creates a private `.env` with random local secrets (mode `0600`,
without overwriting an existing file), applies database migrations without
creating an administrator, prompts for the first administrator with a hidden
password prompt, and starts the local services. Open <http://localhost:8000>.
The local port is bound to loopback and uses HTTP for development; it is not a
public or LAN deployment.

Stop the containers while keeping the local database volume:

```bash
docker compose down
```

What it does: removes the Compose containers and network while preserving the
named PostgreSQL volume and its data.

To deliberately erase the local database volume as well:

```bash
docker compose down --volumes
```

What it does: removes the containers and permanently deletes the named local
PostgreSQL volume, including all records stored in it.

### Applying an application update

Build the release image, apply its migrations once using the owner role, then
recreate the web container on that image:

```bash
docker compose build web migrate
docker compose run --rm migrate flask --app wsgi db upgrade
docker compose up -d --wait --force-recreate web
```

What it does: builds the application image, applies pending versioned migrations
explicitly, and replaces the web container after the database schema is ready.
Take an approved backup before schema-changing updates when using any data you
need to preserve. Do not run `db upgrade` in each application worker.

## Local Python and SQLite

For development without Docker, the app defaults to a SQLite database under
`instance/`. Use a fresh development database; this is not a migration path for
old prototype tables.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
flask --app wsgi --debug init-db
flask --app wsgi --debug create-admin
flask --app wsgi run --debug
```

What it does: creates an isolated Python environment, installs development
dependencies, applies migrations to the local SQLite database, prompts for an
administrator, and starts Flask's development server at <http://127.0.0.1:5000>.
Without a configured `SECRET_KEY`, debug mode creates a temporary key; sessions
will be invalidated when the app restarts. Do not use this server for deployment.

## Attendance timestamps and corrections

Attendance instants are stored in UTC and displayed in `APP_TIMEZONE` (default
`Europe/Lisbon`). Reports split overnight sessions at local midnight and clip
them to the selected month; CSV rows contain those daily portions and explicit
UTC offsets. Open sessions use one captured current instant per report.

Administrator corrections require a reason and the displayed record version.
Annulling a record retains it and its before/after history, while removing it
from totals. Audit rows reject updates/deletes in the database; this protects
application operations, not against a database owner or machine administrator.

Employees can request a correction to a closed record, or report a missing one, with
a reason. Nothing changes until their team lead or an administrator approves it; approval applies the
proposed times through the same audited correction. A request is refused if the
record changed after it was sent. Migration `0004_requests` adds these requests and
lets remote work coincide with an absence; it changes no existing records.

The monthly sheet compares worked hours with the expected ones: the person's daily hours on
their working weekdays, without holidays or approved leave. Once a month is over, the person
confirms it and an administrator closes it. A closed month keeps its hours. Its records
cannot be corrected, and its leave cannot change, until an administrator reopens it. Balances and overtime are
for information and do not replace payroll. Migration `0011_time` adds this, half days,
carried-over days, company holidays, office days and repeating events; it changes no
existing records.

Migration `0002_attendance` upgrades the versioned `0001_initial` schema. It
interprets existing naive attendance values in the configured `APP_TIMEZONE`,
converts them to UTC, and records a baseline with the original values and an
unknown historical actor. Confirm the historical timezone before any data-bearing
upgrade. Invalid/overlapping intervals and ambiguous or nonexistent DST times
stop the upgrade for explicit resolution. Unversioned prototype tables require
separate reconciliation; do not stamp them or guess timestamps.

For repeated DST hours, the correction form requires the earlier or later
occurrence. Nonexistent local times are rejected. Downgrading this migration
with attendance records is refused to protect history. A reviewed, tested backup
restore is required for data-bearing rollback. The local encrypted full-schema
restore rehearsal passes; the company off-host recovery process is still to be
configured. These tracking rules do not establish payroll or legal compliance.

## Notifications, search and reports

Each person is told about what concerns them: requests to decide, answers, tasks, mentions,
invitations and dates. The app looks for dates when someone first opens it each day, so there
is no scheduled job to run. Search and notifications follow the same access as the pages.
Administrators also have a weekly report and the history of every change, including accounts
and access. Migration `0012_notices` adds this and changes no existing records.

## Leave, calendar and accounts

Employees see their own leave details and decision history. Colleagues see approved
remote work as “Teletrabalho” and any other approved leave only as “Indisponível”;
pending requests, reasons and sensitive categories are visible only to their owner
and administrators. Administrators can record leave for an employee, for example
someone off sick; it is approved immediately and the history names who recorded it.
Administrators may approve their own requests, as selected for this internal tool.

In Equipa, a staff record can name who someone answers to. That team lead decides their
leave and attendance corrections, sees the reason only while a request waits, and of
medical leave sees only the dates; an administrator decides it. Without a team lead,
administrators decide everything, as before.

Each employee has configurable working weekdays and a default annual allowance
(initially Monday–Friday and 22 days), with optional allowances for specific years.
Requests retain their working-week snapshot, exclude configured holidays, reserve
balance while pending, reject active overlaps and split balance across years.
Approval rechecks the balance; rejected/cancelled requests release reservations.
These defaults need company confirmation before official timekeeping use.

Everyone can send feedback from any page. It records the page and browser; administrators
see the list, set a status and reply. “Novidades” in the account menu lists what changed
in each version. Administrators also choose, per person, who may view or edit the Sales,
Finance and People areas. Migration `0005_feedback` adds
both features and changes no existing records.

Administrators create/deactivate accounts, one by one or from a CSV file, change roles and
reset passwords. A new account can choose its own password with a link that works once.
Password and access changes revoke existing sessions. Users may change their
own password; trusted operators have an interactive `reset-password` recovery
command. The database shares login throttling across workers. See the
[operations guide](docs/OPERATIONS.md) for recovery and the prepared HTTPS overlay.

Each person can add a second step to their sign-in with an authenticator app, see where they
are signed in, and download what the app keeps about them. Administrators set the company's
values in Definições, can require the second step, and can erase who someone was some years
after they left. Migration `0013_security` adds this. It keeps every existing record and signs
everyone out once.

Backups use a public age recipient, streaming a PostgreSQL custom dump directly
into encryption. The optional backup profile never receives the decryption key.
`docker-compose.backup.yml` adds a daily backup with a second copy.
See [backup/recovery](docs/BACKUP_RECOVERY.md) for setup, failure/freshness checks,
full-schema restore rehearsal and remaining off-host responsibilities.

## Sample data for a demo

```bash
docker compose -f docker-compose.yml -f docker-compose.demo.yml up -d --wait
docker compose -f docker-compose.yml -f docker-compose.demo.yml exec web flask --app wsgi sample-data
```

What it does: marks the instance as a demo and adds invented people, attendance, work
logs, leave, events, feedback, customers, money, projects, tasks, staff records and monthly hours. Run the second command again to bring them up to today;
it never changes existing records. It needs an active administrator, and refuses to run
without the demo mark (`DEMO_INSTANCE=1`). Never mark an instance that holds real data.

Sample accounts have unknown passwords. To try the app as an employee, set a password for
one of them under Utilizadores.

## Tests

```bash
python -m pytest -q
```

What it does: runs the test suite using temporary SQLite databases by default.
When `TEST_DATABASE_URL` is set, PostgreSQL tests create a unique temporary
schema and drop only that schema. Point it only at a dedicated, disposable test
database, never at production or a database containing real staff records.

The CI workflow also checks dependency consistency, shell-script syntax, and
the Docker Compose initialization, migration, login, and persistence path.
Run that isolated check locally with:

```bash
python3 scripts/check-compose.py
```

What it does: builds a uniquely named synthetic test project, verifies migrations,
HTTP login and persistence across container replacement, then deletes only that
project's test containers, database volume and image. It preserves the normal
development stack. This is a persistence check, not an independent backup/restore
rehearsal. Credentials are outside the build context; local container environment
values remain visible to anyone with Docker-administrator access.

For encrypted full-schema backup/restore acceptance (application Python
dependencies and Docker required):

```bash
python scripts/check-backup.py
```

What it does: creates isolated synthetic source/target databases, encrypts a
backup, rejects corrupt/wrong-key inputs, restores and verifies application login,
totals and retained history, then removes only its own test resources.

Before updating the demo server, rehearse the update from the commit it runs:

```bash
python3 scripts/check-demo-update.py --from <deployed-commit>
```

What it does: starts one privileged, disposable container that imitates the demo host,
confirms that three broken releases are undone completely, then applies the committed
release. It uses invented data and never contacts the demo.

For local browser acceptance, install Playwright 1.64.1 and its Chromium/WebKit
browsers in a separate test-tools directory, make the package available through
`NODE_PATH`, then run:

```bash
python scripts/check-browser.py
python scripts/check-browser.py --responsive
python scripts/check-browser.py --business
```

What it does: serves a disposable CSRF-enabled fixture only on loopback and checks
employee/administrator workflows at desktop/mobile sizes in Chromium and WebKit.
It rejects external browser requests and keeps screenshots in a temporary folder.
The CI file contains reproducible dependency installation steps.

## Legacy entry points and test VM

`serve.py`, `iniciar.sh`, and `instalar-servico.sh` are legacy non-Docker helpers.
They do not apply migrations automatically; with the selected database
configuration and a valid `SECRET_KEY`, run `flask --app wsgi init-db` before
starting them. They are not the supported deployment path.
`instalar-cloudflare-tunnel.sh` is retired and exits without changing services;
do not pass tunnel credentials as command-line arguments.

The [VM test environment notes](docs/VM_TEST_ENVIRONMENT.md) describe a separate
synthetic-data validation environment. They do not authorize production hosting
or establish that application deployment, public access, or backup recovery has
been approved or verified.
