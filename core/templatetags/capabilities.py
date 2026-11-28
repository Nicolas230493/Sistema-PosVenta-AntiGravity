"""SPEC-33 §5.4: {% if request|can:"ventas.anular" %} para menú, botones y accesos."""
from django import template

from core.capabilities import has_cap, is_owner_or_superadmin, is_superadmin

register = template.Library()


def _user(value):
    return getattr(value, 'user', value)


@register.filter
def can(request_or_user, code):
    user = _user(request_or_user)
    return bool(user is not None and has_cap(user, code))


@register.filter
def is_owner(request_or_user):
    """Dueño o Superadmin (funciones de §4.3)."""
    return is_owner_or_superadmin(_user(request_or_user))


@register.filter
def is_super(request_or_user):
    return is_superadmin(_user(request_or_user))
