from datetime import date

from django.contrib import admin, messages

from . import services
from .models import AttendanceDay, PunchLog, ShiftAssignment, ShiftType


@admin.register(ShiftType)
class ShiftTypeAdmin(admin.ModelAdmin):
    """The shifts the factory runs. A shift's code is what days and entries store, so it is fixed once saved;
    a shift that was used is switched off, not deleted."""
    list_display = ('code', 'label', 'start_time', 'minutes', 'ends', 'is_active', 'sort_order')
    list_filter = ('is_active',)
    list_editable = ('sort_order',)
    ordering = ('sort_order', 'start_time')

    @admin.display(description='Ends')
    def ends(self, obj):
        return obj.times_text().split('\u2013')[1]

    def get_readonly_fields(self, request, obj=None):
        return ('code',) if obj else ()

    def has_delete_permission(self, request, obj=None):
        return obj is None or not obj.is_used()

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if change and ({'start_time', 'minutes'} & set(form.changed_data)):
            # Overtime is measured against the shift's length, so this month's days that carry it are
            # worked out again. Earlier months keep what they were paid on.
            today = date.today()
            workers = {r.worker for r in AttendanceDay.objects.filter(
                shift=obj.code, date__gte=today.replace(day=1), date__lte=today).select_related('worker')}
            changed = sum(services.rebuild_days(worker, today.replace(day=1), today) for worker in workers)
            self.message_user(request, f'This month\'s days on {obj.code} were worked out again ({changed} changed). '
                                       'Earlier months are left as they were.', messages.INFO)


@admin.register(ShiftAssignment)
class ShiftAssignmentAdmin(admin.ModelAdmin):
    """View only: shifts are given on the Shift Roster page, which keeps a worker's entries from
    overlapping and works the days out again."""
    list_display = ('worker', 'from_date', 'to_date', 'shift')
    list_filter = ('shift',)
    search_fields = ('worker__worker_name', 'worker__emp_code')
    date_hierarchy = 'from_date'

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(PunchLog)
class PunchLogAdmin(admin.ModelAdmin):
    list_display = ('emp_code', 'worker', 'punched_at', 'source', 'device')
    list_filter = ('source',)
    search_fields = ('emp_code', 'worker__worker_name')
    raw_id_fields = ('worker',)
    date_hierarchy = 'punched_at'


@admin.register(AttendanceDay)
class AttendanceDayAdmin(admin.ModelAdmin):
    list_display = ('worker', 'date', 'status', 'shift', 'in_time', 'out_time', 'worked_minutes', 'is_manual')
    list_filter = ('status', 'shift', 'is_manual')
    search_fields = ('worker__worker_name', 'worker__emp_code')
    raw_id_fields = ('worker',)
    date_hierarchy = 'date'
