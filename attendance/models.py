from django.contrib.auth.models import User
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from employee.models import Worker


ROLES = [('in', 'In'), ('out', 'Out'), ('break_on', 'Break On'), ('break_off', 'Break Off'), ('other', 'Undefined')]


class ShiftType(models.Model):
    """A shift the factory runs: when it starts and how long it is. Managed in the admin; the code is what
    every day and entry stores, so it cannot be renamed, and a shift that has been used is switched off
    (not in use) instead of deleted."""
    code = models.CharField(max_length=10, unique=True, help_text='Short name kept on every day and entry that uses '
                                                                   'this shift, e.g. Mid. It cannot be changed later.')
    label = models.CharField(max_length=30, blank=True, help_text='What people read. Leave blank to use the code.')
    start_time = models.TimeField(help_text='When the shift starts, e.g. 12:00.')
    minutes = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(30), MaxValueValidator(24 * 60)],
        help_text='How long the shift is, in minutes (8 hours = 480). Time worked beyond it counts as overtime.')
    is_active = models.BooleanField('in use', default=True,
                                    help_text='Switched off, it is no longer offered but old days keep it.')
    sort_order = models.PositiveSmallIntegerField(default=100, help_text='Where it comes in lists: small numbers first.')

    class Meta:
        ordering = ['sort_order', 'start_time', 'code']

    def __str__(self):
        return f'{self.label or self.code} ({self.times_text()})'

    def save(self, *args, **kwargs):
        self.label = self.label or self.code
        super().save(*args, **kwargs)

    def times_text(self):
        end = (self.start_time.hour * 60 + self.start_time.minute + self.minutes) % (24 * 60)
        return f'{self.start_time:%H:%M}\u2013{end // 60:02d}:{end % 60:02d}'

    def is_used(self):
        """Whether any day, entry or worker's usual shift carries this code."""
        return (AttendanceDay.objects.filter(shift=self.code).exists()
                or ShiftAssignment.objects.filter(shift=self.code).exists()
                or Worker.objects.filter(default_shift=self.code).exists())


class PunchLog(models.Model):
    """One raw punch: somebody's card or finger on a reader (or a hand-entered one).
    Kept exactly as it came in. The day sheets are worked out from these."""
    SOURCES = [('manual', 'Entered by hand'), ('file', 'Imported file'), ('etimeoffice', 'eTimeOffice')]

    worker = models.ForeignKey(Worker, null=True, blank=True, on_delete=models.PROTECT, related_name='punches')
    # What the reader sent. Kept even when no worker has this code yet, so nothing is lost.
    emp_code = models.CharField(max_length=32)
    punched_at = models.DateTimeField()
    source = models.CharField(max_length=16, choices=SOURCES, default='manual')
    device = models.CharField(max_length=32, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    # Corrections that leave the punch itself as it came in: it can be left out of the day's calculation
    # ("deleted") and what it counts as (In, Out, Break On, Break Off, Undefined) can be set by hand.
    # A punch left out is kept, so a sync that fetches it again finds it there and does not add it back.
    ignored = models.BooleanField(default=False)
    role = models.CharField(max_length=10, choices=ROLES, blank=True)       # blank: worked out from the day
    edited = models.DateTimeField(null=True, blank=True)
    edited_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-punched_at', '-id']
        constraints = [models.UniqueConstraint(fields=['emp_code', 'punched_at'], name='one_punch_per_code_and_time')]
        indexes = [models.Index(fields=['worker', 'punched_at'])]

    def __str__(self):
        return f'{self.emp_code} {self.punched_at:%d/%m/%Y %H:%M}'


class ShiftAssignment(models.Model):
    """The shift one worker works from one date to another (both days included). A worker's
    entries never overlap (services.assign_shift sees to that). A day outside every entry takes
    the shift of the last entry before it; before the first one it is Worker.default_shift."""
    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name='shift_assignments')
    from_date = models.DateField()
    to_date = models.DateField()
    shift = models.CharField(max_length=10)                          # a ShiftType code
    edited = models.DateTimeField(auto_now=True)
    edited_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-from_date', 'worker__worker_name']
        constraints = [models.CheckConstraint(check=models.Q(to_date__gte=models.F('from_date')),
                                              name='shift_to_date_not_before_from_date')]
        indexes = [models.Index(fields=['worker', 'from_date'])]

    def __str__(self):
        return f'{self.worker} {self.from_date} to {self.to_date} {self.shift}'


class AttendanceDay(models.Model):
    """One worker, one working day: when they came and left, and what it counts as.
    Rows come from the punches; a row somebody corrected by hand (is_manual) is
    never overwritten by a rebuild."""
    PRESENT, HALF, ABSENT, LEAVE, WEEKLY_OFF, HOLIDAY, REVIEW = (
        'present', 'half', 'absent', 'leave', 'weekly_off', 'holiday', 'review')
    WORKING = 'working'                     # only ever shown, never stored: the shift is not over yet
    MANUAL_STATUSES = [                     # what a person can mark
        (PRESENT, 'Present'), (HALF, 'Half Day'), (ABSENT, 'Absent'), (LEAVE, 'Paid Leave'),
        (WEEKLY_OFF, 'Weekly Off'), (HOLIDAY, 'Holiday'), (REVIEW, 'Needs Review'),
    ]
    STATUSES = MANUAL_STATUSES + [(WORKING, 'Working')]

    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name='attendance_days')
    date = models.DateField()
    status = models.CharField(max_length=12, choices=STATUSES)
    shift = models.CharField(max_length=10, blank=True)               # a ShiftType code
    in_time = models.DateTimeField(null=True, blank=True)
    out_time = models.DateTimeField(null=True, blank=True)       # the next day for a night shift
    worked_minutes = models.PositiveIntegerField(default=0)       # first to last punch, less the break
    break_start = models.DateTimeField(null=True, blank=True)       # Break Start: the 2nd punch, when the day has four or more
    break_end = models.DateTimeField(null=True, blank=True)        # Break End: the 3rd
    break_minutes = models.PositiveIntegerField(default=0)
    overtime_minutes = models.PositiveIntegerField(default=0)
    remarks = models.CharField(max_length=200, blank=True)
    is_manual = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)
    edited = models.DateTimeField(auto_now=True)
    edited_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    class Meta:
        ordering = ['-date', 'worker__worker_name']
        constraints = [models.UniqueConstraint(fields=['worker', 'date'], name='one_attendance_row_per_worker_per_day')]
        indexes = [models.Index(fields=['date'])]

    def __str__(self):
        return f'{self.worker} {self.date} {self.get_status_display()}'
