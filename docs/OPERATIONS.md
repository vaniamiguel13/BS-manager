# Operating the internal pilot

Prepared on 2026-10-29; status reconciled on 2026-11-01. The synthetic demo
was updated to application commit `88b81e5`. Exact assets/readiness, runtime
hardening, anonymous Access redirects, actual encrypted off-VM restore and web
restart/persistence pass. The operator confirms public Access/application sign-in
reaches the dashboard. Full hosted role workflows, non-allowlisted identity denial
and company production-readiness decisions remain separate acceptance work.
See [RELEASE_READINESS.md](RELEASE_READINESS.md) for the evidence boundaries.
This guide does not grant deployment authorization. Keep operator SSH independent.

## Local versus HTTPS configuration

Use `docker-compose.yml` alone for loopback HTTP development. For an approved
HTTPS pilot behind a host-managed tunnel, combine it with
`docker-compose.pilot.yml`. The overlay enables Secure cookies and HSTS, and
runs the web filesystem read-only with a small writable temporary filesystem.
The local Docker check verifies this overlay’s read-only filesystem, Secure
cookies, HSTS and readiness. It does not verify target ingress.
The application port remains bound to loopback; PostgreSQL has no host port.
Do not browse the Secure-cookie configuration through HTTP for login testing.

Before publishing an application route, the operator must create its separate
Access application with an explicit employee allowlist and verify allow/deny
flows. Do not reuse the administrative SSH application or its policy. Point
only the approved application hostname at the loopback web listener. Keep
Cloudflare credentials outside Compose, Git and command arguments. Dashboard
operations and company account ownership remain operator responsibilities.

## Initialize or update an approved target

Use fresh synthetic data for the preliminary pilot. Generate a unique `.env`
on that host, retain owner-only permissions, then build and migrate once before
starting workers:

```bash
python3 scripts/setup-local.py
docker compose -f docker-compose.yml -f docker-compose.pilot.yml build web migrate
docker compose -f docker-compose.yml -f docker-compose.pilot.yml run --rm migrate
docker compose -f docker-compose.yml -f docker-compose.pilot.yml run --rm migrate flask --app wsgi create-admin
docker compose -f docker-compose.yml -f docker-compose.pilot.yml up -d --wait
```

What it does: prepares host-specific secrets, applies versioned schema changes,
prompts privately for the first administrator and starts the HTTPS-cookie stack.
Run only on the explicitly approved target, with the operator-controlled HTTPS
route configured. Never commit `.env` or bootstrap passwords.

For updates, preserve secrets, record the reviewed revision/image, take and
verify an encrypted backup, stop web writes, build the new image and run the
migration service once. Then recreate web on that image and verify readiness,
login, synthetic CRUD, history and expected counts. Do not run migrations inside
every web worker. If an upgrade fails, keep the web stopped and investigate;
retrying blindly is not a rollback strategy.

## Accounts and recovery

Administrators create named accounts, set their working weekdays, calendar
color, base annual allowance and optional year-specific allowance. Monday–Friday
and 22 days are configurable draft defaults. Existing leave requests retain their
working-week snapshot. Entitlement reductions below active reservations are
rejected. Self-approval is permitted by the selected internal policy; colleagues
see only availability. Revisit these rules before adopting official timekeeping.

Passwords have 12–1024 characters. Users change their own password after supplying
the current password. Administrators may reset employee passwords after verifying
identity privately. Password, account-role, email or activation changes revoke old
sessions; reactivating an account does not revive old cookies. Login limits are
shared through the database: ten failures within a 15-minute window block that
account for 15 minutes. This does not replace an outer Access policy.

A new account can be saved without a password. The app then shows a link that works
once, for seven days, for the person to choose one. Whoever has the link can use it, so
send it only to that person. The same page makes a link for a forgotten password. The
web server's log never contains these links.

Each person can add a second step to their sign-in, and an administrator can require it
in Definições. Someone who lost the phone uses a recovery code, or another administrator
turns the second step off in Utilizadores. Without another administrator:

```bash
docker compose run --rm migrate flask --app wsgi reset-two-step
```

What it does: asks for the email, turns the second step off for that account and ends its
sessions. The password stays the same. Verify who is asking first.

`SECRET_KEY` is part of every phone's secret. If it changes, everyone signs in again and
the codes from linked phones stop working. Recovery codes still work, and so does
`reset-two-step`; each person then links the phone again.

Updating to `0013_security` from an earlier version also signs everyone out once.

For an existing account whose administrator is unavailable:

```bash
docker compose run --rm migrate flask --app wsgi reset-password
```

What it does: prompts for the existing email and a hidden replacement password,
revokes old login/remember cookies and clears its login lockout. It does not turn
off the second step, activate a disabled account or grant administrator rights. The operator must
verify the person's identity and transfer any temporary password privately.
No email delivery or identity-provider integration is configured.

If every administrator account is lost, a trusted console/host operator can run
the documented interactive `create-admin` command. This grants administrator
access and must be treated as an explicit recovery action. A new account uses
the company's current annual leave and daily hours defaults. Promoting or
reactivating an existing account preserves both values. Keep console recovery
and the independent host/SSH credential path available.

## Backup and rollback

Follow [BACKUP_RECOVERY.md](BACKUP_RECOVERY.md). A Docker volume, container restart
or VM snapshot does not prove independent recovery. Back up the database using
public-recipient encryption; keep decryption identities and recovery copies apart
from the database host. Store host secrets and deployment configuration in a
separate approved secure recovery location. They are not in a database archive.

Migrations with retained history refuse data-bearing downgrades. For recovery,
restore a trusted encrypted archive into a separate empty database, reapply
restricted-role grants, use the matching application image and verify it before
switching traffic. Preserve the original database and archive. Restoring a
backup loses changes after that backup; record and reconcile that interval.

Before any real-data pilot, name the owner, off-host destination, backup schedule,
retention, key escrow, restore approval and measurable recovery objectives. The
repository supplies working local tools, an optional daily service and a full-schema
restore rehearsal. The service only runs where an operator starts it, and a backup is
independent only when its second place is off the server and the private key is kept apart.

## Routine checks

```bash
docker compose ps
docker compose exec web python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health/ready').status)"
docker compose run --rm backup --check-freshness 36
```

What it does: reports service state, checks database migration readiness and
checks whether an encrypted archive exists within 36 hours. Prepare the backup
profile first. Freshness does not authenticate an archive or prove restore.
Review backup job failures, available storage, container health and updates;
perform an isolated restore after backup/key/schema changes and periodically.
Configure recipients and monitoring explicitly; these commands send no alerts. With
the daily service, administrators are told inside the app when a backup fails, is late or
has no second copy.

## Calendar subscription behind Cloudflare Access

People can create a private address in Calendário, Ver noutro calendário, and add it to
Google Calendar or Outlook. Those programs cannot sign in to Cloudflare Access, so the
address does not work from outside until an operator lets that one path through:

1. In Zero Trust, Access controls, Applications, edit this application.
2. In Destinations, Public path overrides, choose Manage public paths.
3. Add the pattern `/calendario/ics/*` for the application hostname, then Apply and Save.
4. In a private window, check that `/calendario/ics/teste.ics` answers with the application's
   own "not found" page, and that `/calendario/` still asks for Access.

Cloudflare describes this in
[Make specific paths public](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/#make-specific-paths-public).

Requests to that path skip Access completely, so the random address is the only protection.
It shows one person's calendar: holidays, their absences without the reason, and the titles
and times of events. The database keeps only its hash, and the application log writes
`oculto.ics` in its place. Cloudflare's own request logs may still record it. Skipping this
step is safe: everything else works, and the page tells people when no calendar has read
their address. This has not been tried on the demo.

## Updating the existing synthetic demo

`scripts/update-demo.py` updates `bs-manager-staging`, including releases with new
migrations. It runs on that VM with sudo, which asks for a password there.

1. On the Mac, rehearse the update from the commit the demo runs now, then package
   the exact commit:

   ```bash
   python3 scripts/check-demo-update.py --from <deployed-commit>
   python3 scripts/package-release.py <new-directory-outside-the-repository>
   ```

   What it does: rehearses the update on a disposable copy of the demo host, then
   writes `release.tar` and `release.json` with the commit and checksum.

2. Copy `release.tar`, `scripts/update-demo.py`, `scripts/verify-demo.py` and the
   public age recipient to the VM. Keep the private recovery key on the Mac.

3. On the VM:

   ```bash
   sudo python3 update-demo.py --archive release.tar --sha256 <checksum> --commit <commit> --recipient-file <recipient>
   sudo python3 verify-demo.py --commit <commit> --restart-web
   ```

   What it does: updates the demo and checks the result, restarting only its web
   container. The site is unavailable for a short time. Run the second command before
   anyone changes records, because it compares them with the snapshot from the update.

4. Fill the demo, or bring earlier sample data up to today:

   ```bash
   sudo docker exec "$(sudo docker ps -q -f label=com.docker.compose.project=bs-manager-staging -f label=com.docker.compose.service=web)" flask --app wsgi sample-data
   ```

   What it does: adds invented people and records. It changes no existing records and
   refuses to run on an instance that is not marked as a demo.

The updater stops before changing anything if the Compose files, the database setup or
an already applied migration differ from the running release, or if the release does not
include the demo's current schema. After building, it:

1. stops only the web container and takes an encrypted backup;
2. decrypts that backup with a temporary key held only in memory, restores it into a
   separate database and compares every record;
3. runs the new migrations on the restored copy, then on the demo, with the owner role.
   A migration that alters existing records is refused;
4. starts the new version and checks readiness and the exact image revision.

If a step fails, the previous database, image and release pointer come back, and
`result.json` names the step. Command output stays in a root-only `failure.log`, because
it can contain record details. Inspect a failed update before retrying, and never delete
its directory blindly.

New releases and state live under `/var/lib/bs-manager-staging`, where `current` points
at the running release. Copies of the result and the encrypted backup go to
`~/bs-manager-updates/<commit>/`. Do not use the older `~/bs-manager-preview/current`
pointer, or the bootstrap helper, to update this deployment.

After a successful migration, returning to the previous version means restoring the
encrypted backup into an empty database ([BACKUP_RECOVERY.md](BACKUP_RECOVERY.md)); the
previous image alone cannot use the new schema. Restoring the backup on the Mac with the
private key and checking public Access remain manual steps.
