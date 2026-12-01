from django.contrib.auth.models import User
from django.db import models


class UsageDay(models.Model):
    """How long one person was actively using the site on one day.

    "Active" is decided by the browser (the tab is visible and in focus, and there was
    mouse, keyboard, scroll or touch input in the last couple of minutes) and reported in
    small heartbeats. Only durations and page names are kept, never what was typed."""
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='usage_days')
    date = models.DateField()
    active_seconds = models.PositiveIntegerField(default=0)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField()
    modules = models.JSONField(default=dict, blank=True)       # {"CRM": 1260, "Planning": 300}
    pages = models.JSONField(default=dict, blank=True)         # {"/leads": 600, "/leads/[id]": 420}

    class Meta:
        ordering = ['-date', 'user_id']
        constraints = [models.UniqueConstraint(fields=['user', 'date'], name='one_usage_row_per_user_per_day')]
        indexes = [models.Index(fields=['date'])]

    def __str__(self):
        return f'{self.user} {self.date} {self.active_seconds}s'
