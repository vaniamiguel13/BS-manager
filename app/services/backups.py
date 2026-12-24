"""What the app knows about the automatic backups. The backup container writes one row after each attempt."""
from datetime import timedelta
from types import SimpleNamespace

from ..attendance_time import utc_now
from ..models import BackupRun

# Daily, with half a day to spare.
LATE = timedelta(hours=36)


def state():
    """The last attempt and the last good backup, or None while there has never been one."""
    last = BackupRun.query.order_by(BackupRun.finished_at.desc(), BackupRun.id.desc()).first()
    if last is None:
        return None
    good = last if last.ok else BackupRun.query.filter_by(ok=True).order_by(BackupRun.finished_at.desc(), BackupRun.id.desc()).first()
    late = good is None or good.finished_at < utc_now() - LATE
    return SimpleNamespace(last=last, good=good, late=late, wrong=late or not last.ok or not last.copied)
