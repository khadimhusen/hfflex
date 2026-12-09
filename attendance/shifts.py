"""The shifts the factory runs, kept in the database (attendance.ShiftType) and managed in the admin.

A shift has a code (its short name, stored on every day and entry that uses it), a label, a start time
and a length. The length is what overtime is measured against: time worked beyond it counts as overtime.

Read the list once with load() and hand the Catalogue it returns to whatever loops: the table is small,
but a month sheet asks about thousands of days."""
from collections import namedtuple

Shift = namedtuple('Shift', 'key label start_hour start_minute minutes active')

# What the table is filled with the first time it is empty (after a migrate). After that the table rules.
DEFAULTS = [
    # code, label, start hour, start minute, length in minutes
    ('Day', 'Day', 8, 0, 12 * 60),
    ('Night', 'Night', 20, 0, 12 * 60),
    ('1st', '1st', 8, 0, 8 * 60),
    ('2nd', '2nd', 16, 0, 8 * 60),
    ('3rd', '3rd', 0, 0, 8 * 60),
    ('General', 'General', 9, 0, 9 * 60),
    ('Mid', 'Mid', 12, 0, 8 * 60),
]


def times_text(shift):
    """'08:00-20:00' (the end past midnight is just a clock time: 16:00-00:00)."""
    end = (shift.start_hour * 60 + shift.start_minute + shift.minutes) % (24 * 60)
    return f'{shift.start_hour:02d}:{shift.start_minute:02d}–{end // 60:02d}:{end % 60:02d}'


def text(shift):
    """What a person reads in a dropdown: 'Mid (12:00-20:00)'."""
    return f'{shift.label} ({times_text(shift)})'


class Catalogue:
    """The shifts as they were when load() ran."""

    def __init__(self, shifts):
        self.shifts = list(shifts)
        self.by_key = {shift.key: shift for shift in self.shifts}

    def get(self, key):
        return self.by_key.get(key)

    def has(self, key, active_only=False):
        shift = self.by_key.get(key)
        return shift is not None and (shift.active or not active_only)

    def minutes(self, key):
        """How long the shift is, or None when there is no such shift."""
        shift = self.by_key.get(key)
        return shift.minutes if shift else None

    def active(self):
        return [shift for shift in self.shifts if shift.active]

    def choices(self, active_only=True):
        """(code, text) pairs for a dropdown; shifts no longer in use are marked when they are included."""
        return [(shift.key, text(shift) + ('' if shift.active else ' - not in use'))
                for shift in self.shifts if shift.active or not active_only]


def names():
    """{code: 'Mid (12:00-20:00)'} for printing a stored code the way a dropdown shows it."""
    return {shift.key: text(shift) for shift in load().shifts}


def load():
    from .models import ShiftType
    return Catalogue(Shift(row.code, row.label, row.start_time.hour, row.start_time.minute, row.minutes, row.is_active)
                     for row in ShiftType.objects.all())


def choices(active_only=True):
    """For a form field: the choices, read when the form is drawn or checked (so a new shift needs no restart)."""
    return load().choices(active_only)


def seed_defaults():
    """Fill an empty shift table with the shifts the factory started with. Returns how many were added."""
    from datetime import time

    from .models import ShiftType
    if ShiftType.objects.exists():
        return 0
    for order, (code, label, hour, minute, minutes) in enumerate(DEFAULTS, start=1):
        ShiftType.objects.create(code=code, label=label, start_time=time(hour, minute), minutes=minutes,
                                 sort_order=order * 10)
    return len(DEFAULTS)
