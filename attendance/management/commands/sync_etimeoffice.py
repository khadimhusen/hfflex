"""Fetch the latest punches from eTimeOffice and store them.

    python manage.py sync_etimeoffice                   # the last 2 days, every employee (what cron runs)
    python manage.py sync_etimeoffice --days 30         # a month, to catch up
    python manage.py sync_etimeoffice --from 01/11/2026 --to 15/11/2026
    python manage.py sync_etimeoffice --dry-run         # fetch and count, save nothing
    python manage.py sync_etimeoffice --empcode 1095    # one employee

Needs ETIMEOFFICE_CORPORATE_ID, ETIMEOFFICE_USERNAME and ETIMEOFFICE_PASSWORD in the environment or
the project's .env file (see attendance/etimeoffice.py). Safe to run again: stored punches are skipped."""
from datetime import datetime

from django.core.management.base import BaseCommand, CommandError

from attendance import etimeoffice


def day_argument(text):
    try:
        return datetime.strptime(text, '%d/%m/%Y')
    except ValueError:
        raise CommandError(f'"{text}" is not a date: write it as dd/mm/yyyy.')


class Command(BaseCommand):
    help = 'Fetch punches from eTimeOffice and store them (safe to repeat).'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=2, help='how many days back to read (default 2)')
        parser.add_argument('--from', dest='start', help='first day, dd/mm/yyyy (instead of --days)')
        parser.add_argument('--to', dest='end', help='last day, dd/mm/yyyy (default: now)')
        parser.add_argument('--empcode', default='ALL', help='one employee code (default ALL)')
        parser.add_argument('--dry-run', action='store_true', help='fetch and count, save nothing')

    def handle(self, *args, **options):
        if options['days'] < 0:
            raise CommandError('--days must be 0 or more.')
        now = datetime.now().replace(second=0, microsecond=0)
        start = day_argument(options['start']) if options['start'] else etimeoffice.default_start(options['days'], now)
        end = day_argument(options['end']).replace(hour=23, minute=59) if options['end'] else now
        try:
            result = etimeoffice.sync(start, end, options['empcode'], save=not options['dry_run'])
        except etimeoffice.EtimeofficeError as error:
            raise CommandError(str(error))
        span = f'{start:%d/%m/%Y %H:%M} to {end:%d/%m/%Y %H:%M}'
        if options['dry_run']:
            self.stdout.write(f'Dry run, {span}: {result["received"]} punches fetched, nothing saved.')
            return
        self.stdout.write(self.style.SUCCESS(
            f'eTimeOffice, {span}: {result["received"]} fetched, {result["created"]} new, '
            f'{result["duplicates"]} already stored, {result["unmatched"]} from codes with no worker, '
            f'{result["invalid"]} unreadable.'))
        for line in result['errors']:
            self.stderr.write(line)
