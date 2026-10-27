from functools import wraps

from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.contrib import messages

ADMIN_GROUPS = ('Administrador', 'Administradores')
MANAGER_GROUPS = ADMIN_GROUPS + ('Encargado', 'Encargados')
CASHIER_GROUPS = ('Cajero', 'Cajeros')

# SPEC-SEC-23: roles que se asignan desde Gestión de Usuarios (nombre canónico del grupo)
ROLE_ADMIN = 'Administradores'
ROLE_MANAGER = 'Encargados'
ROLE_CASHIER = 'Cajeros'
ROLE_GROUPS = (ROLE_ADMIN, ROLE_MANAGER, ROLE_CASHIER)
_ROLE_ALIASES = {ROLE_ADMIN: ADMIN_GROUPS, ROLE_MANAGER: ('Encargado', 'Encargados'), ROLE_CASHIER: CASHIER_GROUPS}


def ensure_role_group(name):
    """Crea el grupo del rol si falta; todos los roles operativos pueden vender en el POS."""
    from django.contrib.auth.models import Group, Permission

    group, _ = Group.objects.get_or_create(name=name)
    add_sale = Permission.objects.filter(content_type__app_label='sales', codename='add_sale').first()
    if add_sale:
        group.permissions.add(add_sale)
    return group


def user_role(user):
    """Rol asignado (nombre canónico) según sus grupos, con la misma precedencia que los permisos."""
    names = {g.name for g in user.groups.all()}
    for role in ROLE_GROUPS:
        if names & set(_ROLE_ALIASES[role]):
            return role
    return ''


def set_user_role(user, role):
    """Reemplaza los grupos de rol del usuario (singular o plural) por `role`; '' lo deja sin rol."""
    from django.contrib.auth.models import Group

    all_names = [name for aliases in _ROLE_ALIASES.values() for name in aliases]
    user.groups.remove(*Group.objects.filter(name__in=all_names))
    if role:
        user.groups.add(ensure_role_group(role))


def role_badge(user):
    """Etiqueta y estilo del rol para la interfaz (barra superior y listado de usuarios)."""
    if user.is_superuser:
        return {'label': 'Administrador', 'css': 'role-admin'}
    role = user_role(user)
    if role == ROLE_ADMIN:
        return {'label': 'Administrador', 'css': 'role-admin'}
    if role == ROLE_MANAGER or user.is_staff:
        return {'label': 'Encargado', 'css': 'role-manager'}
    if role == ROLE_CASHIER:
        return {'label': 'Cajero', 'css': 'role-cashier'}
    return {'label': 'Usuario', 'css': 'role-cashier'}


def es_administrador(user):
    return user.is_superuser or user.groups.filter(name__in=ADMIN_GROUPS).exists()


def es_encargado_o_admin(user):
    """Roles con acceso a anulaciones, ajustes de caja y reportes financieros."""
    return (
        user.is_superuser
        or user.is_staff
        or user.groups.filter(name__in=MANAGER_GROUPS).exists()
    )


def es_arqueo_ciego(user):
    """
    SPEC-FIN-06 §6.1 / SPEC-UI-12 §12.1: solo Superuser y grupo Administrador(es) ven el efectivo
    esperado al cerrar caja; el resto (Cajeros, Encargados) declara a ciegas.
    """
    return not es_administrador(user)


def _role_required(check, error_message):
    def decorator(view_func):
        @wraps(view_func)
        @login_required
        def wrapped(request, *args, **kwargs):
            if not check(request.user):
                messages.error(request, error_message)
                return redirect('dashboard')
            return view_func(request, *args, **kwargs)
        return wrapped
    return decorator


admin_required = _role_required(
    es_administrador, "Acceso denegado: Se requieren privilegios de administrador."
)
manager_required = _role_required(
    es_encargado_o_admin, "Acceso denegado: Se requiere rol de Encargado o Administrador."
)
