from django.contrib import admin

from .models import UsageDay


@admin.register(UsageDay)
class UsageDayAdmin(admin.ModelAdmin):
    list_display = ('user', 'date', 'active_seconds', 'first_seen', 'last_seen')
    list_filter = ('date',)
    search_fields = ('user__username', 'user__first_name', 'user__last_name')
    date_hierarchy = 'date'
