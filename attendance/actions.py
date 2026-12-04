"""Things a person asks for from a screen -- add a punch, import a file, fetch from eTimeOffice --
used by both the API (the new app) and the old app's pages, so the rules live in one place.
Each raises AttendanceError, whose .field says which input is wrong."""
import csv
import io
import re
from datetime import date as date_type, datetime, time, timedelta

from . import etimeoffice, services
from .models import PunchLog

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_ROWS = 50000
FETCH_MAX_DAYS = 14                 # "Fetch now" from the screen: a longer range could outlast the server's request time limit


def add_manual_punch(worker, when, note, user):
    """A punch typed in by hand (a worker who forgot to punch, a broken reader)."""
    when = when.replace(tzinfo=None, microsecond=0)
    code = services.clean_code(worker.emp_code) or f'W{worker.pk}'
    if PunchLog.objects.filter(emp_code=code, punched_at=when).exists():
        raise services.AttendanceError('This punch is already recorded.', 'punched_at')
    punch = PunchLog.objects.create(worker=worker, emp_code=code, punched_at=when, source='manual',
                                    note=note, created_by=user)
    services.rebuild_since(worker, when.date())                # a punch can regroup the sessions after it
    return punch


def import_csv(upload, user):
    """A CSV with a code column (emp_code, Empcode, code or id) and either one date-and-time
    column (punched_at, PunchDate, datetime) or separate date and time columns. Returns the counts."""
    if upload is None:
        raise services.AttendanceError('Choose a CSV file.', 'file')
    if upload.size > MAX_UPLOAD_BYTES:
        raise services.AttendanceError('The file is larger than 5 MB.', 'file')
    try:
        text = upload.read().decode('utf-8-sig')
    except UnicodeDecodeError:
        raise services.AttendanceError('The file is not a text CSV (save it as CSV UTF-8).', 'file')
    reader = csv.DictReader(io.StringIO(text))
    key = lambda name: re.sub(r'[^a-z]', '', (name or '').lower())
    rows = []
    for line in reader:
        cells = {key(k): (v or '').strip() for k, v in line.items() if k}
        code = next((cells[k] for k in ('empcode', 'code', 'id', 'employeecode') if cells.get(k)), '')
        when = next((cells[k] for k in ('punchedat', 'punchdate', 'datetime', 'punchtime') if cells.get(k)), '')
        if not when and cells.get('date'):
            when = f"{cells['date']} {cells.get('time', '')}".strip()
        rows.append({'emp_code': code, 'punched_at': when, 'device': cells.get('device') or cells.get('mcid', '')})
        if len(rows) > MAX_ROWS:
            raise services.AttendanceError(f'At most {MAX_ROWS} rows.', 'file')
    if not rows:
        raise services.AttendanceError('The file has no rows.', 'file')
    return services.record_punches(rows, source='file', user=user)


def fetch_now(first=None, last=None):
    """Fetch the punches from eTimeOffice now, by default the last two days up to this moment. At most
    FETCH_MAX_DAYS days at a time (the server gives up on a request that takes too long); use the
    sync_etimeoffice command for a bigger catch-up. Safe to repeat: punches already stored are skipped.
    Returns the counts and the range."""
    today = date_type.today()
    first = first or today - timedelta(days=2)
    last = last or today
    if last < first:
        raise services.AttendanceError('The to date must not be before the from date.', 'date_to')
    if (last - first).days + 1 > FETCH_MAX_DAYS:
        raise services.AttendanceError(f'Fetch at most {FETCH_MAX_DAYS} days at a time.', 'date_to')
    start = datetime.combine(first, time.min)
    end = min(datetime.now().replace(second=0, microsecond=0), datetime.combine(last, time(23, 59)))
    try:
        result = etimeoffice.sync(start, end)
    except etimeoffice.EtimeofficeError as error:
        raise services.AttendanceError(str(error))
    return {**result, 'date_from': first.isoformat(), 'date_to': last.isoformat()}
