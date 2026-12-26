#!/usr/bin/env python3
"""Run browser acceptance against a private, disposable loopback-only fixture."""
import os
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from datetime import timedelta

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from app import create_app,db
from app.attendance_time import utc_now
from app.models import AreaAccess, LeaveRequest, Task, Timer, User
from app.services import leave
from app.utils import today
from app.holidays import holidays
from flask_migrate import upgrade
from werkzeug.serving import make_server


def main():
    parser=argparse.ArgumentParser()
    scripts=parser.add_mutually_exclusive_group()
    scripts.add_argument('--responsive', dest='script', action='store_const', const='responsive-check.cjs', help='Check responsive navigation, report alignment and themes')
    scripts.add_argument('--business', dest='script', action='store_const', const='business-check.cjs', help='Check customers and the other business modules')
    options=parser.parse_args()
    # Do not inherit operator database/bootstrap settings.
    for key in ('DATABASE_URL','DATABASE_HOST','DATABASE_USER','DATABASE_PASSWORD','DATABASE_NAME','ADMIN_EMAIL','ADMIN_PASSWORD','ADMIN_NAME','SECRET_KEY'):
        os.environ.pop(key,None)
    with tempfile.TemporaryDirectory(prefix='bs-manager-browser-') as folder:
        app=create_app({'TESTING':True,'SECRET_KEY':os.urandom(32).hex(),'SQLALCHEMY_DATABASE_URI':'sqlite:///'+str(Path(folder)/'test.db')})
        with app.app_context():
            upgrade()
            # Each project, staff, time and notification flow of the business check has its own person, because everyone has only one timer, record, month and home page.
            members=[f'{role}-{engine}-{size}' for role in ('member','hire','time','notice') for engine in ('chromium','webkit') for size in ('desktop','phone')] if options.script=='business-check.cjs' else []
            for name in ('admin','worker','colleague','availability','seller','finance','people',*members):
                user=User(name='Synthetic '+name,email=name+'@example.invalid',is_admin=name=='admin')
                user.set_password('browser-synthetic-password')
                area={'seller':'comercial','finance':'financas','people':'pessoas'}.get(name)
                if area:user.areas=[AreaAccess(area=area,level='editar')]
                db.session.add(user)
                if name.startswith('member-'):
                    db.session.flush()
                    task=Task(title='Trabalho anterior',created_by_id=user.id,status=Task.DOING)
                    db.session.add(Timer(user_id=user.id,task=task,started_at=utc_now()-timedelta(hours=13)))
            db.session.commit()
            availability_user=User.query.filter_by(email='availability@example.invalid').one()
            admin=User.query.filter_by(email='admin@example.invalid').one()
            free=lambda ahead,count:[str(day) for day in (today()+timedelta(days=ahead+n) for n in range(30)) if day.weekday()<5 and day not in holidays(day.year)][:count]
            workdays=','.join(free(14,2)+free(60,4))
            weekdays={int(day) for day in availability_user.working_weekdays.split(',')}
            start=today()+timedelta(days=2)
            while start.weekday() not in weekdays or start in holidays(start.year):
                start+=timedelta(days=1)
            record=leave.create(availability_user.id,'baixa',start,start,'Private synthetic medical detail')
            leave.transition(admin,record,'aprovar','Synthetic approval')
            colleague=User.query.filter_by(email='colleague@example.invalid').one()
            leave.create(colleague.id,'teletrabalho',today(),today()+timedelta(days=13),'Private remote detail',actor=admin)
            if not options.script:
                # Exercise the dashboard even when the browser check runs on a weekend.
                seller=User.query.filter_by(email='seller@example.invalid').one()
                for kind in (LeaveRequest.REMOTE,LeaveRequest.MEDICAL):
                    db.session.add(LeaveRequest(user_id=seller.id,kind=kind,status=LeaveRequest.APPROVED,
                                                start_date=today(),end_date=today(),half='manha',working_weekdays=str(today().weekday())))
            db.session.commit()
        server=make_server('127.0.0.1',0,app,threaded=True)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            env={**os.environ,'BS_BROWSER_BASE':f'http://127.0.0.1:{server.server_port}','BS_BROWSER_WORKDAYS':workdays,'BS_BROWSER_ABSENCE':str(start)}
            result=subprocess.run(['node',str(ROOT/'scripts'/(options.script or 'browser-check.cjs'))],env=env,cwd=ROOT)
            return result.returncode
        finally:
            server.shutdown();thread.join(timeout=10)
            with app.app_context():db.session.remove();db.engine.dispose()


if __name__=='__main__':raise SystemExit(main())
