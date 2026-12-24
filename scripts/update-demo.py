#!/usr/bin/env python3
"""Update the existing synthetic demo, including its database schema.

Execute privately with sudo on bs-manager-staging. The independently verified
archive checksum must come from a reviewed clean Mac commit, not from an
untrusted archive supplier. No volume deletion or Access changes.

The encrypted backup is decrypted and restored into a separate database before
anything changes. New migrations run there first, then on the demo with the
owner role. If a later step fails, the previous database and image come back.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import tarfile
import urllib.request

BASE = Path('/home/bsmanager/bs-manager-preview')
MANAGED = Path('/var/lib/bs-manager-staging')
PROJECT = 'bs-manager-staging'
DATABASE = 'bsmanager'
DOCKER = '/usr/bin/docker'
# Not business records: they change with every migration, sign-in attempt, visit and backup.
UNTRACKED = ('alembic_version', 'login_throttle', 'sign_in', 'backup_run')
# An age public key: the classic kind, or the much longer post-quantum kind.
RECIPIENT = r'age1(?:[0-9a-z]{58}|pq1[0-9a-z]{1000,2500})'


def validate_archive(payload, digest, commit):
    """Validate immutable bytes; checksum trust is supplied by the operator."""
    if not re.fullmatch(r'[0-9a-f]{40}', commit) or not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError('Invalid release identity.')
    if len(payload) > 30*1024*1024 or hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError('Release archive size/checksum mismatch.')
    prefix = 'release-'+commit
    with tarfile.open(fileobj=io.BytesIO(payload)) as source:
        if source.pax_headers.get('comment') != commit:
            raise ValueError('Archive comment differs from the expected source identity.')
        members = source.getmembers()
        if len(members)>1000 or sum(item.size for item in members)>20*1024*1024:
            raise ValueError('Archive exceeds expected limits.')
        names=set()
        for item in members:
            parts=Path(item.name).parts
            if (not parts or parts[0]!=prefix or item.name.startswith('/') or '..' in parts
                    or not (item.isdir() or item.isfile()) or item.name in names):
                raise ValueError('Unsafe/duplicate archive member.')
            names.add(item.name)
        for name in ('Dockerfile','docker-compose.yml','docker-compose.pilot.yml','docker-compose.demo.yml','app/__init__.py'):
            if prefix+'/'+name not in names:raise ValueError('Incomplete application archive.')
    return prefix


def extract_archive(payload, destination):
    # The same validated bytes are extracted; the caller-owned path is never reopened.
    destination.mkdir(mode=0o755); destination.chmod(0o755)
    with tarfile.open(fileobj=io.BytesIO(payload)) as source:
        for item in source.getmembers():
            target=destination.joinpath(*Path(item.name).parts[1:])
            if item.isdir():
                target.mkdir(parents=True,exist_ok=True,mode=0o755);target.chmod(0o755)
            else:
                target.parent.mkdir(parents=True,exist_ok=True,mode=0o755)
                with target.open('xb') as output:output.write(source.extractfile(item).read())
                target.chmod(0o755 if item.mode & 0o111 else 0o644)


def recover(actions):
    """Try every named action in order, even after one fails; return the names that failed."""
    errors=[]
    for name, action in actions:
        try:action()
        except BaseException:errors.append(name)
    return errors


def migration_target(current, revisions):
    """The schema this release needs, which must be the current one or a later step from it."""
    if len(revisions['heads'])!=1:raise ValueError('The release must have exactly one final migration.')
    if current not in revisions['history']:raise ValueError('The demo schema '+current+' is not part of this release.')
    return revisions['heads'][0]


def fingerprint_query(table, columns):
    """Count and digest the chosen columns, so records can be compared across an added column.

    Each row is digested on its own first: stored documents would not fit in one text."""
    names=','.join('"'+column+'"' for column in columns)
    return ("SET TIME ZONE 'UTC'; SELECT count(*)::text || ':' || md5(COALESCE(string_agg(digest,E'\\n' ORDER BY digest),'')) "
            "FROM (SELECT md5(row_to_json(t)::text) AS digest FROM (SELECT "+names+' FROM "'+table+'") t) d;')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive',required=True,type=Path)
    parser.add_argument('--sha256',required=True)
    parser.add_argument('--commit',required=True)
    parser.add_argument('--recipient-file',required=True,type=Path)
    args=parser.parse_args()
    if os.geteuid()!=0 or socket.gethostname()!='bs-manager-staging':
        raise SystemExit('Run privately with sudo only on bs-manager-staging.')
    if not BASE.is_dir() or not (BASE/'current').is_symlink():
        raise SystemExit('Expected existing demo; no bootstrap/reset is allowed.')
    os.umask(0o077)
    MANAGED.mkdir(mode=0o755,exist_ok=True)
    parent=MANAGED.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid!=0 or parent.st_mode & 0o022:
        raise SystemExit('Managed deployment parent must be root-owned and non-writable by others.')
    if args.archive.stat().st_size>30*1024*1024:raise SystemExit('Release archive is too large.')
    payload=args.archive.read_bytes()
    prefix=validate_archive(payload,args.sha256,args.commit)
    recipient=args.recipient_file.read_text().strip()
    if not re.fullmatch(RECIPIENT,recipient):raise SystemExit('Expected an age public recipient only.')
    if shutil.disk_usage(BASE).free<4*2**30:raise SystemExit('At least 4 GiB free is required; no resize is allowed.')
    state_dir=MANAGED/args.commit
    if state_dir.exists():raise SystemExit('Update directory exists; reconcile before retrying.')
    state_dir.mkdir(mode=0o700)
    release=MANAGED/prefix
    if release.exists():raise SystemExit('Release exists; refusing overwrite.')
    extract_archive(payload,release)
    # Snapshot the existing credential file once into a root-private directory.
    descriptor=os.open(BASE/'preview.env',os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
    try:
        info=os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode)!=0o600 or info.st_size>65536:
            raise SystemExit('Expected a private regular environment file.')
        config=state_dir/'preview.env'
        with os.fdopen(descriptor,'rb',closefd=False) as source,config.open('xb') as output:
            output.write(source.read())
    finally:os.close(descriptor)
    record={'source_commit':args.commit,'archive_sha256':args.sha256,'project':PROJECT,
            'phase':'preflight','started_at':datetime.now(timezone.utc).isoformat()}
    def run(command,timeout=900,env=None):
        result=subprocess.run(command,stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=timeout,env=env)
        if result.returncode:
            # Root-only: tool output can name records, so it is never printed or exported.
            with (state_dir/'failure.log').open('a') as log:log.write('== '+record['phase']+'\n'+(result.stdout+result.stderr)[-20000:]+'\n')
            raise RuntimeError('Operation failed during '+record['phase']+'; exit '+str(result.returncode))
        return result.stdout.strip()
    def export(name,payload):
        # Drop privilege before writing into the operator's user-owned directory.
        code="""import os,sys
from pathlib import Path
root=Path.home()/'bs-manager-updates'/sys.argv[1]
root.mkdir(parents=True,exist_ok=True,mode=0o700)
fd=os.open(root/sys.argv[2],os.O_WRONLY|os.O_CREAT|os.O_TRUNC|getattr(os,'O_NOFOLLOW',0),0o600)
with os.fdopen(fd,'wb') as output:output.write(sys.stdin.buffer.read())
"""
        result=subprocess.run(['/usr/sbin/runuser','-u','bsmanager','--','/usr/bin/python3','-c',code,args.commit,name],input=payload,capture_output=True,timeout=60)
        return result.returncode==0
    def save():
        data=(json.dumps(record,indent=2)+'\n').encode()
        temporary=state_dir/'result.tmp'
        with temporary.open('wb') as output:output.write(data);output.flush();os.fsync(output.fileno())
        os.replace(temporary,state_dir/'result.json')
        export('result.json',data)  # Root-owned record remains authoritative if export fails.
    command=[DOCKER,'compose','--project-name',PROJECT,'--env-file',str(config),
             '-f',str(release/'docker-compose.yml'),'-f',str(release/'docker-compose.pilot.yml'),
             '-f',str(release/'docker-compose.demo.yml')]
    image='bs-manager-staging:'+args.commit
    def compose(*arguments,image_override=image):
        return run(command+list(arguments),env={'PATH':'/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin','BS_MANAGER_IMAGE':image_override})
    def container(service):
        value=run([DOCKER,'ps','--filter','label=com.docker.compose.project='+PROJECT,
                   '--filter','label=com.docker.compose.service='+service,'--format','{{.ID}}'])
        if not re.fullmatch(r'[0-9a-f]{12,64}',value):raise RuntimeError('Expected one existing '+service+' container.')
        return value
    web,database=container('web'),container('db')
    old_image=run([DOCKER,'inspect','--format','{{.Image}}',web])
    bindings=json.loads(run([DOCKER,'inspect','--format','{{json .HostConfig.PortBindings}}',web]))
    if bindings!={'8000/tcp':[{'HostIp':'127.0.0.1','HostPort':'8000'}]}:raise SystemExit('Unexpected web exposure.')
    if json.loads(run([DOCKER,'inspect','--format','{{json .HostConfig.PortBindings}}',database])):raise SystemExit('Database host exposure is forbidden.')
    def sql(query,name=DATABASE):return run([DOCKER,'exec',database,'psql','-U','bsmanager_owner','-d',name,'-At','-v','ON_ERROR_STOP=1','-c',query])
    current_schema=sql('SELECT version_num FROM alembic_version')
    # Reuse only unchanged infrastructure, and never a release that rewrites an applied migration.
    managed=(MANAGED/'current').is_symlink()
    old_release=((MANAGED if managed else BASE)/'current').resolve()
    def previous(*command):return run(['/usr/sbin/runuser','-u','bsmanager','--',*command]).split()
    immutable_files=['docker-compose.yml','docker-compose.pilot.yml','docker/init-db.sql']
    if (old_release/'docker-compose.demo.yml').exists():immutable_files.append('docker-compose.demo.yml')
    immutable_files+=['migrations/versions/'+name for name in sorted(previous('ls',str(old_release/'migrations/versions'))) if name.endswith('.py')]
    for name in immutable_files:
        observed=previous('sha256sum',str(old_release/name))[0]
        if not (release/name).is_file() or observed!=hashlib.sha256((release/name).read_bytes()).hexdigest():
            raise SystemExit('Infrastructure or an applied migration differs from the running release: '+name)
    def columns(name=DATABASE):
        result={}
        for row in sql("SELECT c.table_name||'|'||c.column_name FROM information_schema.columns c JOIN information_schema.tables t "
                       "USING (table_schema,table_name) WHERE table_schema='public' AND t.table_type='BASE TABLE' "
                       "ORDER BY c.table_name,c.ordinal_position",name).splitlines():
            table,column=row.split('|')
            if table not in UNTRACKED:result.setdefault(table,[]).append(column)
        return result
    def fingerprint(tables,name=DATABASE):
        return {table:sql(fingerprint_query(table,names),name).splitlines()[-1] for table,names in tables.items()}
    rollback_image='bs-manager-staging:rollback-'+old_image.removeprefix('sha256:')[:12]
    record.update(previous_image=old_image,rollback_image=rollback_image,image=image)
    record['phase']='build';save()
    run([DOCKER,'image','tag',old_image,rollback_image])
    compose('build','--build-arg','SOURCE_COMMIT='+args.commit,'web')
    revisions=json.loads(run([DOCKER,'run','--rm','--network','none','--entrypoint','python',image,'-c',"import json; from alembic.script import ScriptDirectory; s=ScriptDirectory('/app/migrations'); print(json.dumps({'heads':list(s.get_heads()),'history':[r.revision for r in s.walk_revisions()]}))"]))
    target_schema=migration_target(current_schema,revisions)
    migrating=target_schema!=current_schema
    record.update(previous_schema=current_schema,schema=target_schema)
    record['python_packages']=json.loads(run([DOCKER,'run','--rm','--network','none','--entrypoint','python',image,'-c',"import importlib.metadata as m,json; print(json.dumps(sorted(d.metadata['Name']+'=='+d.version for d in m.distributions())))"]))
    save()
    backup_image='bs-manager-backup:'+args.commit
    run([DOCKER,'build','-t',backup_image,str(release/'docker/backup')])
    previous_pointer=(MANAGED/'current').readlink() if (MANAGED/'current').is_symlink() else None
    recovery_needed=False
    copy,check=DATABASE+'_before_'+args.commit[:12],DATABASE+'_check_'+args.commit[:12]
    replaced=False  # Whether the demo database may differ from its copy.
    isolated=['--rm','-i','--log-driver','none','--network','none','--read-only','--cap-drop=ALL','--security-opt=no-new-privileges']
    def migrate(name):
        compose('run','--rm','-T','--no-deps','-e','DATABASE_NAME='+name,'migrate','flask','--app','wsgi','db','upgrade')
        if sql('SELECT version_num FROM alembic_version',name)!=target_schema:raise RuntimeError('Migration did not reach the expected schema.')
        if fingerprint(tracked,name)!=record['before']:raise RuntimeError('The migration changed existing records.')
    def restore_database():
        if not replaced:return
        failed=DATABASE+'_failed_'+args.commit[:12]
        compose('stop','--timeout','30','web')
        sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname IN ('"+DATABASE+"','"+copy+"')",'postgres')
        sql('ALTER DATABASE "'+DATABASE+'" RENAME TO "'+failed+'"','postgres')
        sql('ALTER DATABASE "'+copy+'" RENAME TO "'+DATABASE+'"','postgres')
        sql('DROP DATABASE "'+failed+'" WITH (FORCE)','postgres')
    def restore_pointer():
        link=MANAGED/'current.pending'
        link.unlink(missing_ok=True)
        if previous_pointer is None:(MANAGED/'current').unlink(missing_ok=True)
        else:link.symlink_to(previous_pointer);os.replace(link,MANAGED/'current')
    try:
        record['phase']='backup';save()
        recovery_needed=True  # A failed/timed-out stop can still have stopped the service.
        compose('stop','--timeout','30','web',image_override=rollback_image)
        tracked=columns()
        record['before']=fingerprint(tracked);save()
        # A second, temporary key lets this script decrypt the very file it keeps. It exists only in
        # this process's memory, so afterwards only the operator's private key opens the backup.
        # age refuses to mix key kinds, so the temporary key is of the operator's kind.
        keys=run([DOCKER,'run',*isolated,'--entrypoint','age-keygen',backup_image,'-pq='+('true' if recipient.startswith('age1pq1') else 'false')])
        identity=re.search(r'^AGE-SECRET-KEY-\S+$',keys,re.M).group()
        temporary=re.search(RECIPIENT+'$',keys,re.M).group()
        backup=state_dir/'pre-update.age';partial=state_dir/'pre-update.partial'
        dump=subprocess.Popen([DOCKER,'exec',database,'pg_dump','-U','bsmanager_owner','-d','bsmanager','--format=custom','--no-owner','--no-acl'],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            with partial.open('xb') as output:
                encrypted=subprocess.run([DOCKER,'run',*isolated,'--entrypoint','age',backup_image,'--encrypt','--recipient',recipient,'--recipient',temporary],stdin=dump.stdout,stdout=output,stderr=subprocess.PIPE,timeout=120)
            dump.stdout.close();dump.communicate(timeout=120)
            if dump.returncode or encrypted.returncode or partial.stat().st_size<100:raise RuntimeError('Dump/encryption failed.')
            partial.rename(backup)
        finally:
            if dump.poll() is None:dump.kill();dump.wait()
            partial.unlink(missing_ok=True)
        if not export('pre-update.age',backup.read_bytes()):raise RuntimeError('Encrypted backup could not be exported to the operator.')
        record['backup_sha256']=hashlib.sha256(backup.read_bytes()).hexdigest();save()
        record['phase']='restore-test';save()
        sql('CREATE DATABASE "'+check+'"','postgres')
        decrypt=subprocess.Popen([DOCKER,'run',*isolated,'-v',str(backup)+':/backup.age:ro','--entrypoint','age',backup_image,'--decrypt','--identity','-','/backup.age'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        restore=None
        try:
            restore=subprocess.Popen([DOCKER,'exec','-i',database,'pg_restore','-U','bsmanager_owner','-d',check,'--exit-on-error','--no-owner','--no-acl'],stdin=decrypt.stdout,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            decrypt.stdout.close();decrypt.stdin.write(identity.encode()+b'\n');decrypt.stdin.close()
            if restore.wait(timeout=300) or decrypt.wait(timeout=30):raise RuntimeError('The backup could not be decrypted and restored.')
        finally:
            for process in (decrypt,restore):
                if process and process.poll() is None:process.kill();process.wait()
        if fingerprint(tracked,check)!=record['before']:raise RuntimeError('The restored backup differs from the demo.')
        record['restore_verified']=True
        if migrating:
            record['phase']='migration-rehearsal';save()
            migrate(check)
        sql('DROP DATABASE "'+check+'"','postgres')
        if fingerprint(tracked)!=record['before']:raise RuntimeError('Records changed while the application was stopped.')
        if migrating:
            record['phase']='migrate';save()
            sql('CREATE DATABASE "'+copy+'" TEMPLATE "'+DATABASE+'"','postgres')
            replaced=True
            migrate(DATABASE)
        record['after']=fingerprint(columns())
        record['phase']='activate';save()
        compose('up','-d','--wait','--no-deps','--force-recreate','web')
        with urllib.request.urlopen('http://127.0.0.1:8000/health/ready',timeout=10) as response:
            if response.status!=200 or json.load(response)!={'status':'ok'}:raise RuntimeError('Readiness failed.')
        active_web=container('web')
        record['image_id']=run([DOCKER,'inspect','--format','{{.Image}}',active_web])
        revision=run([DOCKER,'image','inspect','--format','{{index .Config.Labels "org.opencontainers.image.revision"}}',record['image_id']])
        if revision!=args.commit:raise RuntimeError('Active image revision differs from the reviewed commit.')
        link=MANAGED/'current.pending';link.symlink_to(release);os.replace(link,MANAGED/'current')
        record['phase']='healthy';record['completed_at']=datetime.now(timezone.utc).isoformat();save()
        if migrating and recover([('copy',lambda:sql('DROP DATABASE "'+copy+'"','postgres'))]):
            print('The previous database is still present as '+copy+'; remove it after checking the update.')
        print('Demo updated'+(' and migrated from '+current_schema+' to '+target_schema if migrating else '')+'. Existing records, credentials and connector retained. The encrypted backup was restored and compared before the change. Off-host restore and Access verification remain required.')
    except BaseException:
        if record['phase']=='healthy':raise
        record['failed_phase'],record['phase']=record['phase'],'rollback'
        errors=recover([
            ('database',restore_database),
            ('service',lambda:compose('up','-d','--wait','--no-deps','--force-recreate','web',image_override=rollback_image) if recovery_needed else None),
            ('pointer',restore_pointer),
            ('check database',lambda:sql('DROP DATABASE IF EXISTS "'+check+'" WITH (FORCE)','postgres')),
            ('report',save)])
        record['phase']='rollback_failed' if any(name!='report' for name in errors) else 'rolled_back'
        try:save()
        except BaseException:pass
        if errors:print('Recovery actions needing operator review: '+', '.join(errors))
        raise


if __name__=='__main__':
    try:main()
    except (ValueError,RuntimeError,OSError,subprocess.TimeoutExpired) as error:raise SystemExit(str(error)) from None
