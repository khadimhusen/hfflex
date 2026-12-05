"""The command that fills the machine on old reports."""
import datetime
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from itemmaster.models import Machine
from manpower.models import Activity, Shift
from order.models import JobProcess
from production.management.commands.fill_report_machine import PROCESS_MACHINE
from production.models import ProdReport


def run(*args):
    out = StringIO()
    call_command('fill_report_machine', *args, stdout=out)
    return out.getvalue()


class FillReportMachineTests(TestCase):
    def setUp(self):
        self.processes = {}
        for name in [*PROCESS_MACHINE, 'REPACKING']:
            found = JobProcess.objects.filter(process__process=name).order_by('-id').first()
            if found is None:
                self.skipTest(f'needs an existing {name} job process')
            self.processes[name] = found
        self.reports = {name: self.report(name) for name in self.processes}

    def report(self, process, **extra):
        return ProdReport.objects.create(prodprocess=self.processes[process],
                                         processdate=datetime.datetime(2001, 3, 5, 10, 0), **extra)

    def name_of(self, report):
        report.refresh_from_db()
        return report.machine.machinename if report.machine else None

    def test_a_dry_run_changes_nothing(self):
        output = run()
        self.assertIn('would be filled', output)
        self.assertIsNone(self.name_of(self.reports['Printing']))

    def test_each_process_gets_its_machine_and_others_stay_blank(self):
        run('--apply')
        for process, machine in PROCESS_MACHINE.items():
            self.assertEqual(self.name_of(self.reports[process]), machine, process)
        self.assertEqual(self.name_of(self.reports['Doctoring']), 'SLITTING-1')
        self.assertIsNone(self.name_of(self.reports['REPACKING']))

    def ran(self, machine_name, day):
        """A manpower shift entry: the pouching job running on a machine on a day."""
        shift, _ = Shift.objects.get_or_create(shift='Day', production_date=day,
                                               machine=Machine.objects.get(machinename=machine_name))
        Activity.objects.create(shift=shift, jobid=self.processes['Pouching'].job, qty=1, speed=0, makeready='Running')

    def pouching_on(self, day):
        report = self.report('Pouching')
        ProdReport.objects.filter(pk=report.pk).update(processdate=datetime.datetime.combine(day, datetime.time(10)))
        return report

    def test_pouching_goes_to_the_second_machine_only_when_manpower_shows_just_that_one(self):
        only_two, both, next_day, nothing = (datetime.date(2001, 5, d) for d in (1, 8, 15, 22))
        self.ran('POUCHING-2', only_two)
        self.ran('POUCHING-1', both)
        self.ran('POUCHING-2', both)
        self.ran('POUCHING-2', next_day + datetime.timedelta(days=1))
        reports = {day: self.pouching_on(day) for day in (only_two, both, next_day, nothing)}
        run('--apply')
        self.assertEqual([self.name_of(reports[d]) for d in (only_two, both, next_day, nothing)],
                         ['POUCHING-2', 'POUCHING-1', 'POUCHING-2', 'POUCHING-1'])

    def test_the_same_day_counts_before_the_days_around_it(self):
        day = datetime.date(2001, 6, 5)
        self.ran('POUCHING-1', day)
        self.ran('POUCHING-2', day - datetime.timedelta(days=1))
        report = self.pouching_on(day)
        run('--apply')
        self.assertEqual(self.name_of(report), 'POUCHING-1')

    def test_a_machine_somebody_chose_is_never_replaced(self):
        other = Machine.objects.create(machinename='FILLTEST OTHER', max_speed=1, mode_speed=1,
                                       est_date=datetime.date(2020, 1, 1))
        chosen = self.report('Printing', machine=other)
        run('--apply')
        self.assertEqual(self.name_of(chosen), 'FILLTEST OTHER')

    def test_the_edit_time_and_editor_are_not_touched(self):
        report = self.reports['Slitting']
        old = datetime.datetime(2001, 4, 1, 9, 0)
        ProdReport.objects.filter(pk=report.pk).update(edited=old, editedby=None)
        run('--apply')
        report.refresh_from_db()
        self.assertEqual((report.edited, report.editedby), (old, None))

    def test_running_twice_does_nothing_more(self):
        run('--apply')
        self.assertIn(f'{"Total":30s} {0:6d} reports filled', run('--apply'))

    def test_a_missing_or_doubled_machine_name_stops_everything(self):
        Machine.objects.create(machinename='Pouching-1', max_speed=1, mode_speed=1, est_date=datetime.date(2020, 1, 1))
        with self.assertRaises(CommandError):
            run('--apply')
        self.assertIsNone(self.name_of(self.reports['Printing']))
