from django.contrib import admin

from .models import CheckRun, ErrorEvent, Finding, FixLog


@admin.register(ErrorEvent)
class ErrorEventAdmin(admin.ModelAdmin):
    list_display = ('code', 'category', 'severity', 'message', 'count', 'last_seen', 'version', 'status')
    list_filter = ('category', 'severity', 'status')
    search_fields = ('code', 'message', 'location')
    readonly_fields = [f.name for f in ErrorEvent._meta.fields]


@admin.register(Finding)
class FindingAdmin(admin.ModelAdmin):
    list_display = ('check_code', 'record_key', 'severity', 'status', 'last_seen')
    list_filter = ('area', 'severity', 'status', 'check_code')
    readonly_fields = [f.name for f in Finding._meta.fields]


@admin.register(FixLog)
class FixLogAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'check_code', 'record_key', 'user', 'action', 'reason')
    list_filter = ('check_code',)
    readonly_fields = [f.name for f in FixLog._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CheckRun)
class CheckRunAdmin(admin.ModelAdmin):
    list_display = ('started_at', 'trigger', 'user', 'version')
    readonly_fields = [f.name for f in CheckRun._meta.fields]
