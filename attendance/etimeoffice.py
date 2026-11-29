"""Fetching punches from eTimeOffice (https://api.etimeoffice.com/api/).

The punches go through services.record_punches, the same road the imported files and hand-made
punches take, so the day sheets, the review list and the unknown-code list behave the same.
Running a sync twice is safe: a punch already stored (same code and time) is skipped.

The login is three secrets kept OUT of the code and the repository, in the server's environment
or in the project's .env file:

    ETIMEOFFICE_CORPORATE_ID=...
    ETIMEOFFICE_USERNAME=...
    ETIMEOFFICE_PASSWORD=...

The API takes them as Basic authentication: base64("CorporateId:Username:Password:true"), as in the API documentation."""
import base64
import os
from datetime import datetime, timedelta
from pathlib import Path

import requests

from . import services

API_BASE = 'https://api.etimeoffice.com/api/'
PUNCHES_WITH_MACHINE = 'DownloadPunchDataMCID'          # raw punches, each with the machine it came from
ENV_NAMES = ('ETIMEOFFICE_CORPORATE_ID', 'ETIMEOFFICE_USERNAME', 'ETIMEOFFICE_PASSWORD')
ENV_FILE = Path(__file__).resolve().parent.parent / '.env'
WINDOW_DAYS = 7                                         # big date ranges are slow, so they are asked for a week at a time
TIMEOUT_SECONDS = 90


class EtimeofficeError(Exception):
    """Something to tell the person running the sync; the message never holds the login."""


# ---- the login -------------------------------------------------------------------

def _from_env_file(name):
    try:
        lines = ENV_FILE.read_text(encoding='utf-8').splitlines()
    except OSError:
        return ''
    for line in lines:
        key, sep, value = line.strip().partition('=')
        if sep and key.strip() == name:
            return value.strip().strip('"').strip("'")
    return ''


def read_setting(name):
    return os.environ.get(name) or _from_env_file(name)


def credentials():
    """(corporate id, username, password), or an error saying which settings are missing."""
    values = [read_setting(name) for name in ENV_NAMES]
    missing = [name for name, value in zip(ENV_NAMES, values) if not value]
    if missing:
        raise EtimeofficeError('eTimeOffice login is not set up. Add ' + ', '.join(missing)
                               + ' to the server environment or the .env file.')
    return tuple(values)


def auth_header(corporate_id, username, password):
    raw = f'{corporate_id}:{username}:{password}:true'
    return 'Basic ' + base64.b64encode(raw.encode('utf-8')).decode('ascii')


# ---- asking the API --------------------------------------------------------------

def api_date(when):
    """The API's date format: dd/MM/yyyy_HH:mm."""
    return when.strftime('%d/%m/%Y_%H:%M')


def punch_rows(payload):
    """The punches in a reply, as dicts for record_punches. A reply is a list of punches or an object
    with PunchData; Error true is a failure, except "no record found", which is only an empty answer."""
    if isinstance(payload, dict):
        if payload.get('Error'):
            message = str(payload.get('Msg') or '')
            if 'no record' in message.lower():
                return []
            raise EtimeofficeError(f'eTimeOffice said: {message or "an error with no message"}')
        items = payload.get('PunchData') or []
    elif isinstance(payload, list):
        items = payload
    else:
        raise EtimeofficeError('eTimeOffice sent a reply that is not a list of punches.')
    rows = []
    for item in items:
        machine = item.get('mcid') if item.get('mcid') is not None else item.get('Mcid')
        rows.append({'emp_code': item.get('Empcode'), 'punched_at': item.get('PunchDate'),
                     'device': '' if machine is None else str(machine)})
    return rows


def fetch_punches(start, end, empcode='ALL'):
    """Every punch of one employee (or ALL) from start to end, as dicts for record_punches."""
    headers = {'Authorization': auth_header(*credentials()), 'Content-Type': 'application/json'}
    params = {'Empcode': empcode, 'FromDate': api_date(start), 'ToDate': api_date(end)}
    try:
        reply = requests.get(API_BASE + PUNCHES_WITH_MACHINE, params=params, headers=headers, timeout=TIMEOUT_SECONDS)
    except requests.RequestException as error:
        raise EtimeofficeError(f'Could not reach eTimeOffice ({type(error).__name__}).')
    if reply.status_code == 401:
        raise EtimeofficeError('eTimeOffice refused the login: check the corporate id, username and password.')
    if reply.status_code != 200:
        raise EtimeofficeError(f'eTimeOffice answered with an error (HTTP {reply.status_code}).')
    try:
        payload = reply.json()
    except ValueError:
        raise EtimeofficeError('eTimeOffice sent a reply that could not be read.')
    return punch_rows(payload)


def windows(start, end, days=WINDOW_DAYS):
    """start..end cut into pieces of at most `days` days: [(from, to), ...]."""
    pieces, current = [], start
    while current < end:
        upto = min(current + timedelta(days=days), end)
        pieces.append((current, upto))
        current = upto
    return pieces or [(start, end)]


# ---- the sync --------------------------------------------------------------------

def sync(start, end, empcode='ALL', save=True):
    """Fetch the punches between two datetimes and store them. Returns the counts
    (received / created / duplicates / unmatched / invalid), or with save=False only 'received'."""
    if end < start:
        raise EtimeofficeError('The end must not be before the start.')
    rows = []
    for piece_start, piece_end in windows(start, end):
        rows.extend(fetch_punches(piece_start, piece_end, empcode))
    if not save:
        return {'received': len(rows)}
    return services.record_punches(rows, source='etimeoffice')


def default_start(days, now=None):
    """The start of the day `days` ago: a sync always reads whole days again, which is harmless."""
    now = now or datetime.now()
    return datetime.combine((now - timedelta(days=days)).date(), datetime.min.time())
