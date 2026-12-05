from rest_framework.permissions import SAFE_METHODS, BasePermission

from crm.querysets import can_use_attendance, can_view_attendance


class IsAttendanceUser(BasePermission):
    """Attendance holds every worker's times, so it is only for HR (staff, superusers and the 'hr'
    department) and the 'attendance' and 'attendance_view_only' departments. Reading (GET) is open to all
    of them; anything that changes something is not open to view-only users."""

    def has_permission(self, request, view):
        if request.method in SAFE_METHODS:
            return can_view_attendance(request.user)
        return can_use_attendance(request.user)
