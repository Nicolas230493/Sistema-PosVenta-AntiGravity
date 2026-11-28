"""SPEC-36 R9: en el Admin de Django las cuentas de Superadmin no se borran ni se neutralizan."""
from django.contrib import admin, messages
from django.contrib.admin.actions import delete_selected
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin
from django.contrib.auth.models import User

from .queries import visible_users_for

SUPERADMIN_READONLY = ('username', 'is_active', 'is_superuser')


def delete_selected_protected(modeladmin, request, queryset):
    skipped = queryset.filter(is_superuser=True).count()
    if skipped:
        modeladmin.message_user(
            request, f"Se omitieron {skipped} cuentas técnicas protegidas (Superadmin).", messages.WARNING)
    queryset = queryset.filter(is_superuser=False)
    if not queryset.exists():
        return None
    return delete_selected(modeladmin, request, queryset)


delete_selected_protected.allowed_permissions = ('delete',)
delete_selected_protected.short_description = delete_selected.short_description


admin.site.unregister(User)


@admin.register(User)
class ProtectedUserAdmin(DjangoUserAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request) & visible_users_for(request.user)

    def has_delete_permission(self, request, obj=None):
        if obj is not None and obj.is_superuser:
            return False
        return super().has_delete_permission(request, obj)

    def get_readonly_fields(self, request, obj=None):
        readonly = tuple(super().get_readonly_fields(request, obj))
        if obj is not None and obj.is_superuser:
            readonly += tuple(f for f in SUPERADMIN_READONLY if f not in readonly)
        return readonly

    def get_actions(self, request):
        actions = super().get_actions(request)
        if 'delete_selected' in actions:
            actions['delete_selected'] = (delete_selected_protected, 'delete_selected',
                                          delete_selected_protected.short_description)
        return actions
