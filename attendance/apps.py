from django.apps import AppConfig
from django.db import connection
from django.db.models.signals import post_migrate


def fill_shift_types(sender, **kwargs):
    """After a migrate: an empty shift table gets the shifts the factory started with."""
    from . import shifts
    from .models import ShiftType
    if ShiftType._meta.db_table in connection.introspection.table_names():
        shifts.seed_defaults()


class AttendanceConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'attendance'
    verbose_name = 'Worker attendance'

    def ready(self):
        post_migrate.connect(fill_shift_types, sender=self)
