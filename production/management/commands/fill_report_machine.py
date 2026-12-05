"""Fill the machine on production reports that have none, from the report's process.

    python manage.py fill_report_machine            # shows what would change
    python manage.py fill_report_machine --apply    # writes it

Pouching has two machines: a report goes to POUCHING-2 when manpower's shift entries show
that job running on POUCHING-2 only (same day, otherwise the day before or after).

Only blank reports are touched, so it is safe to run again and never overrides a machine
somebody chose. Other processes (REPACKING, ...) are left blank."""
from collections import defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from itemmaster.models import Machine
from manpower.models import Activity
from production.models import ProdReport

# process name -> machine name
PROCESS_MACHINE = {
    'Printing': 'PRINTING-1',
    'Lamination': 'LAMINATION-1',
    'Slitting': 'SLITTING-1',
    'Pouching': 'POUCHING-1',
    'Doctoring': 'SLITTING-1',
}

# process name -> its other machine, used when manpower shows only that one ran the job
SECOND_MACHINE = {'Pouching': 'POUCHING-2'}


def find_machine(name):
    """The one machine with this name; refuses to guess if it is missing or appears twice."""
    matches = list(Machine.objects.filter(machinename__iexact=name))
    if len(matches) != 1:
        raise CommandError(f'Expected exactly one machine called {name}, found {len(matches)}. Nothing was changed.')
    return matches[0]


def blank_reports(process):
    return ProdReport.objects.filter(machine__isnull=True, prodprocess__process__process__iexact=process)


def run_on_only(reports, first, second):
    """Ids of the reports that manpower shows were run on `second` and not on `first`: the
    job's shift entries on the report's day, or failing that the day before or after."""
    ran_on = defaultdict(set)
    for job, day, machine in Activity.objects.filter(shift__machine__in=[first, second]).values_list(
            'jobid_id', 'shift__production_date', 'shift__machine_id'):
        ran_on[(job, day)].add(machine)
    ids = []
    for pk, job, when in reports.values_list('pk', 'prodprocess__job_id', 'processdate'):
        for days in (0, -1, 1):
            machines = ran_on.get((job, when.date() + timedelta(days=days)))
            if machines:
                if machines == {second.pk}:
                    ids.append(pk)
                break
    return ids


class Command(BaseCommand):
    help = 'Fill the machine on old production reports from their process (dry run unless --apply).'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Write the changes. Without this nothing is saved.')

    def handle(self, *args, **options):
        apply = options['apply']
        # look every machine up before writing anything
        machines = {process: find_machine(name) for process, name in PROCESS_MACHINE.items()}
        seconds = {process: find_machine(name) for process, name in SECOND_MACHINE.items()}
        total = 0
        with transaction.atomic():
            for process, machine in machines.items():
                steps = []
                if process in seconds:
                    second = seconds[process]
                    ids = run_on_only(blank_reports(process), machine, second)
                    steps.append((second, blank_reports(process).filter(pk__in=ids), len(ids)))
                    steps.append((machine, blank_reports(process).exclude(pk__in=ids), None))
                else:
                    steps.append((machine, blank_reports(process), None))
                for target, reports, expected in steps:
                    # update() writes only this column: the reports' "edited" time and editor stay as they were
                    count = reports.update(machine=target) if apply else (reports.count() if expected is None
                                                                           else expected)
                    total += count
                    self.stdout.write(f'{process:12s} -> {target.machinename:14s} {count:6d} reports')
        left = ProdReport.objects.filter(machine__isnull=True).count() - (0 if apply else total)
        self.stdout.write(f'{"Total":30s} {total:6d} reports {"filled" if apply else "would be filled"}')
        self.stdout.write(f'Left without a machine: {left}')
        if not apply:
            self.stdout.write('Dry run: nothing was changed. Add --apply to write it.')
