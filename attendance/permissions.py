from rest_framework.permissions import BasePermission

from crm.querysets import can_use_attendance


class IsAttendanceUser(BasePermission):
    """Attendance holds every worker's times, so it is only for HR (staff, superusers and the 'hr'
    department) and the users of the 'attendance' department (crm.querysets.can_use_attendance)."""

    def has_permission(self, request, view):
        return can_use_attendance(request.user)
