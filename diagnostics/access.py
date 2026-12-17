"""
SPEC-38 §5 y §5.1: quién ve qué en el Centro de diagnóstico.

- Superadmin: todo, incluidos Sistema, Auditoría técnica y los tracebacks.
- Dueño: todo menos Sistema, Auditoría técnica y los tracebacks.
- Encargado con «diagnostico.ver» (SPEC-33, delegable solo al Encargado): Inventario y Promociones,
  sin arreglar ni ignorar. Cajeros nunca.
"""
from core.capabilities import MANAGER, has_cap, is_owner_or_superadmin, is_superadmin, user_roles

from .checks.base import AREAS, DELEGABLE_AREAS, SUPERADMIN_AREAS

CAPABILITY = 'diagnostico.ver'


def can_open(user):
    return is_owner_or_superadmin(user) or (MANAGER in user_roles(user) and has_cap(user, CAPABILITY))


def visible_areas(user):
    if is_superadmin(user):
        return [code for code, _ in AREAS]
    if is_owner_or_superadmin(user):
        return [code for code, _ in AREAS if code not in SUPERADMIN_AREAS]
    if can_open(user):
        return list(DELEGABLE_AREAS)
    return []


def can_fix(user):
    return is_owner_or_superadmin(user)


def can_see_errors(user):
    return is_owner_or_superadmin(user)


def can_see_traceback(user):
    return is_superadmin(user)
