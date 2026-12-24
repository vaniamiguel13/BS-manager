#!/usr/bin/env python3
"""Rehearse a demo update from a deployed commit to HEAD on a disposable copy of the demo host.

Runs Docker inside one privileged throwaway Ubuntu container named like the demo VM, so
scripts/update-demo.py runs unchanged. Also checks that three broken releases leave the
old version and its records in place. Uses invented data only and never contacts the demo.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import secrets
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
MANAGED = '/var/lib/bs-manager-staging'
PREVIEW = '/home/bsmanager/bs-manager-preview'
HOST_IMAGE = '''FROM ubuntu:24.04
RUN apt-get update -qq && apt-get install -y -qq docker.io docker-buildx docker-compose-v2 python3 >/dev/null && rm -rf /var/lib/apt/lists/*
RUN useradd --create-home bsmanager
'''
# Moves its own processes aside so the inner Docker can limit container memory, as on a real host.
START = '''mkdir -p /sys/fs/cgroup/init && xargs -rn1 < /sys/fs/cgroup/cgroup.procs > /sys/fs/cgroup/init/cgroup.procs || :
sed -e 's/ / +/g' -e 's/^/+/' < /sys/fs/cgroup/cgroup.controllers > /sys/fs/cgroup/cgroup.subtree_control
exec dockerd >/var/log/dockerd.log 2>&1'''
SEED = '''from datetime import date, datetime, timedelta, timezone
from app import create_app, db
from app.models import Event, TaskEntry, User
from app.services import attendance, leave
create_app().app_context().push()
admin = User.query.one()
start = datetime(2026, 10, 5, 8, tzinfo=timezone.utc)
attendance.correct(admin.id, admin.id, start, start + timedelta(hours=8), "Existing record", "Rehearsal")
leave.create(admin.id, "ferias", date(2027, 3, 1), date(2027, 3, 2), "Existing leave")
db.session.add_all([TaskEntry(user_id=admin.id, date=date(2026, 10, 5), title="Existing 'quoted' task", hours=1.5),
                    Event(created_by_id=admin.id, title="Existing event", start=datetime(2026, 10, 5, 11))])
db.session.commit()
'''
BROKEN_MIGRATION = '''import sqlalchemy as sa
from alembic import op
revision = '9999_broken'
down_revision = {head!r}
branch_labels = depends_on = None
def upgrade():
    op.create_table('half_done', sa.Column('id', sa.Integer(), primary_key=True))
    {statement}
def downgrade():
    pass
'''


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(command, check=True, **options):
    result = subprocess.run(command, capture_output=True, text=not isinstance(options.get('input'), bytes), timeout=900, **options)
    if check and result.returncode:
        raise RuntimeError(f'{command[:6]} failed:\n{str(result.stdout)[-1500:]}\n{str(result.stderr)[-2500:]}')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from', dest='deployed', required=True, help='Commit the demo runs now')
    options = parser.parse_args()
    updater = load('update-demo')
    name = 'bs-manager-update-check-' + secrets.token_hex(4)

    def git(*arguments, cwd=ROOT):
        return run(['git', *arguments], cwd=cwd).stdout.strip()

    if git('status', '--porcelain'):
        raise SystemExit('Commit the release first; only committed files are deployed.')
    deployed, target = git('rev-parse', options.deployed + '^{commit}'), git('rev-parse', 'HEAD')

    def inside(*command, check=True, **settings):
        return run(['docker', 'exec', '-i', name, *command], check=check, **settings)

    def write(path, content, owner='root', mode='600'):
        inside('sh', '-c', 'umask 077; cat > "$1" && chown "$2" "$1" && chmod "$3" "$1"', '-', path, owner, mode,
               input=content if isinstance(content, bytes) else content.encode())

    def container(service):
        return inside('docker', 'ps', '-q', '--filter', 'label=com.docker.compose.service=' + service).stdout.strip()

    def sql(query):
        return inside('docker', 'exec', container('db'), 'psql', '-U', 'bsmanager_owner', '-d', 'bsmanager', '-Atc', query).stdout.strip()

    def state():
        """What a failed update must leave exactly as it was."""
        tables = {}
        for row in sql("SELECT table_name||'|'||column_name FROM information_schema.columns WHERE table_schema='public' "
                       'ORDER BY table_name, ordinal_position').splitlines():
            table, column = row.split('|')
            tables.setdefault(table, []).append(column)
        return {'records': {table: sql(updater.fingerprint_query(table, columns)).splitlines()[-1] for table, columns in tables.items()},
                'databases': sql('SELECT datname FROM pg_database ORDER BY 1').split(),
                'pointer': inside('readlink', MANAGED + '/current', check=False).stdout.strip(),
                'image': inside('docker', 'inspect', '--format', '{{.Image}}', container('web')).stdout.strip(),
                'ready': inside('python3', '-c', "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health/ready').status)").stdout.strip()}

    def update(source, commit, key='classic'):
        payload = subprocess.run(['git', 'archive', '--format=tar', f'--prefix=release-{commit}/', commit], cwd=source,
                                 check=True, capture_output=True).stdout
        write('/root/release.tar', payload)
        result = inside('/usr/bin/python3', '/root/update-demo.py', '--archive', '/root/release.tar', '--sha256',
                        hashlib.sha256(payload).hexdigest(), '--commit', commit, '--recipient-file', f'/root/{key}.pub', check=False)
        report = inside('cat', f'{MANAGED}/{commit}/result.json', check=False).stdout
        return result, json.loads(report) if report else {}

    def broken(directory, statement, web=False):
        """A commit after HEAD whose migration or web process fails."""
        clone = Path(directory) / secrets.token_hex(4)
        git('clone', '--quiet', '--no-hardlinks', str(ROOT), str(clone))
        head = sorted(path.stem for path in (clone / 'migrations/versions').glob('*.py'))[-1]
        revision = next(line.split('=')[1].strip().strip("'") for line in
                        (clone / f'migrations/versions/{head}.py').read_text().splitlines() if line.startswith('revision ='))
        (clone / 'migrations/versions/9999_broken.py').write_text(BROKEN_MIGRATION.format(head=revision, statement=statement))
        if web:  # The restricted role is used only by the web service, so the migration itself succeeds.
            with (clone / 'wsgi.py').open('a') as output:
                output.write("\nimport os\nif os.environ.get('DATABASE_USER') == 'bsmanager':\n    raise RuntimeError('broken release')\n")
        git('add', '-A', cwd=clone)
        git('-c', 'user.name=Rehearsal', '-c', 'user.email=rehearsal@example.invalid', 'commit', '-q', '-m', 'Broken release', cwd=clone)
        return clone, git('rev-parse', 'HEAD', cwd=clone)

    try:
        print('Preparing a disposable demo host at ' + deployed[:7] + '...', flush=True)
        run(['docker', 'build', '-q', '-t', name, '-'], input=HOST_IMAGE)
        run(['docker', 'run', '-d', '--privileged', '--name', name, '--hostname', 'bs-manager-staging',
             '-v', '/var/lib/docker', name, 'sh', '-c', START])
        inside('sh', '-c', 'for i in $(seq 60); do docker info >/dev/null 2>&1 && exit 0; sleep 1; done; tail -5 /var/log/dockerd.log; exit 1')
        run(['sh', '-c', f'docker save python:3.13-slim postgres:17-alpine | docker exec -i {name} docker load'])
        release = f'{PREVIEW}/release-{deployed}'
        inside('install', '-d', '-o', 'bsmanager', PREVIEW)
        subprocess.run(['sh', '-c', f'git archive --prefix=release-{deployed}/ {deployed} | docker exec -i {name} tar -x -C {PREVIEW}'],
                       cwd=ROOT, check=True)
        inside('sh', '-c', f'chown -R bsmanager {PREVIEW} && ln -s {release} {PREVIEW}/current')
        write(PREVIEW + '/preview.env', ''.join(f'{key}={value}\n' for key, value in {
            'SECRET_KEY': secrets.token_hex(32), 'POSTGRES_OWNER_PASSWORD': secrets.token_hex(24),
            'POSTGRES_PASSWORD': secrets.token_hex(24), 'ADMIN_EMAIL': 'admin@example.invalid',
            'ADMIN_PASSWORD': secrets.token_hex(12)}.items()), owner='bsmanager')
        old = ['docker', 'compose', '--project-name', 'bs-manager-staging', '--env-file', PREVIEW + '/preview.env',
               '-f', release + '/docker-compose.yml', '-f', release + '/docker-compose.pilot.yml']
        inside(*old, 'build', '-q', 'web')
        inside(*old, 'run', '--rm', '-T', 'migrate')
        inside(*old, 'up', '-d', '--wait', 'web')
        inside('docker', 'exec', container('web'), 'python', '-c', SEED)
        inside('docker', 'build', '-q', '-t', 'operator-age', release + '/docker/backup')
        for key, flag in (('classic', '-pq=false'), ('quantum', '-pq=true')):  # Both kinds of operator key.
            inside('sh', '-c', f'umask 077; cd /root; docker run --rm --entrypoint age-keygen operator-age {flag} > {key} 2>/dev/null; '
                               f'grep -o "age1[0-9a-z]*" {key} > {key}.pub')
        write('/root/update-demo.py', (ROOT / 'scripts/update-demo.py').read_text())
        before = state()
        assert before['ready'] == '200' and before['databases'] == ['bsmanager', 'postgres', 'template0', 'template1']

        with tempfile.TemporaryDirectory(prefix=name) as directory:
            for label, phase, statement, web in (
                    ('a migration that fails', 'migration-rehearsal', "raise RuntimeError('broken')", False),
                    ('a migration that changes existing records', 'migration-rehearsal', "op.execute('UPDATE task_entry SET hours = 9')", False),
                    ('a web version that does not start', 'activate', 'pass', True)):
                result, report = update(*broken(directory, statement, web), key='quantum' if web else 'classic')
                assert result.returncode and (report.get('phase'), report.get('failed_phase')) == ('rolled_back', phase), (result.stdout, result.stderr, report)
                after = state()
                assert after == before, (label, before, after)
                print(f'Undone completely after {label}.', flush=True)

        result, report = update(ROOT, target)
        assert result.returncode == 0 and report.get('phase') == 'healthy' and report['restore_verified'], (result.stdout, result.stderr, report)
        after = state()
        assert after['databases'] == before['databases'] and after['ready'] == '200'
        assert after['pointer'].endswith('/release-' + target) and sql('SELECT version_num FROM alembic_version') == report['schema']
        assert sql("SELECT title FROM task_entry") == "Existing 'quoted' task"
        assert all(report['before'][table] == value for table, value in before['records'].items() if table in report['before'])
        # verify-demo.py compares whole rows with this snapshot.
        assert all(after['records'][table] == value for table, value in report['after'].items())
        restored = inside('sh', '-c', f'docker run --rm -i -v {MANAGED}/{target}/pre-update.age:/b:ro -v /root/classic:/k:ro --entrypoint sh operator-age '
                          "-c 'age -d -i /k /b | pg_restore -l' | grep -c 'TABLE DATA'").stdout.strip()
        assert int(restored) == len(before['records']), 'The operator key must open the exported backup'
        print(f"Updated {report['previous_schema']} to {report['schema']} with records unchanged; the operator's key opens the backup.", flush=True)

        samples = inside('docker', 'exec', container('web'), 'flask', '--app', 'wsgi', 'sample-data').stdout
        assert 'Sample data ready' in samples, samples
        print('PASS: broken releases undone, update applied, backup readable, sample data added through the web role.')
    finally:
        subprocess.run(['docker', 'rm', '-f', '-v', name], capture_output=True)
        subprocess.run(['docker', 'image', 'rm', name], capture_output=True)


if __name__ == '__main__':
    main()
