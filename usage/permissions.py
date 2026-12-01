from rest_framework.permissions import BasePermission

from employee.models import Department

DIRECTORS = 'directors'


def is_director(user):
    """Directors (the 'directors' department) and superusers: the people who may see screen time."""
    if not (user and user.is_authenticated and user.is_active):
        return False
    return user.is_superuser or Department.objects.filter(
        department_name__iexact=DIRECTORS, user=user).exists()


class IsDirector(BasePermission):
    def has_permission(self, request, view):
        return is_director(request.user)
