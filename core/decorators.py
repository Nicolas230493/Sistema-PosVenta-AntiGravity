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


def arqueo_ciego_activo():
    """
    SPEC-BLIND-28 §28.2: interruptor CASHIER_BLIND_MODE. Lo decide Configuración si el Administrador
    eligió un modo; si no, el valor del servidor (settings.CASHIER_BLIND_MODE, por defecto True).
    """
    from django.conf import settings
    from .models import ConfiguracionSistema

    elegido = ConfiguracionSistema.get_config().arqueo_ciego
    return getattr(settings, 'CASHIER_BLIND_MODE', True) if elegido is None else elegido


def es_arqueo_ciego(user):
    """
    SPEC-FIN-06 §6.1 / SPEC-UI-12 §12.1: solo Superuser y grupo Administrador(es) ven el efectivo
    esperado al cerrar caja; el resto (Cajeros, Encargados) declara a ciegas.
    SPEC-BLIND-28 §28.2: con el arqueo ciego apagado (Modo Visible), también lo ven ellos.
    Es el único punto de decisión: vistas y plantillas leen `blind` de acá.
    """
    return not es_administrador(user) and arqueo_ciego_activo()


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


NO_CASH_SESSION_MESSAGE = "No hay una caja abierta. Abrí la caja para empezar a vender."


def cash_session_required(view_func):
    """
    SPEC-POS-UX-27 §27.1: el POS solo opera con un turno de finance.CashSession abierto.
    Sin caja abierta, la pantalla redirige a la apertura de caja de finance (y vuelve al POS).
    Un cobro por AJAX recibe JSON 400 y no una redirección: pos-offline.js toma las respuestas
    redirigidas como sesión vencida y guardaría la venta en la cola offline.
    La sesión activa queda disponible en request.cash_session.
    """
    @wraps(view_func)
    def wrapped(request, *args, **kwargs):
        from urllib.parse import urlencode
        from django.urls import reverse
        from django.http import JsonResponse
        from finance.models import CashSession

        session = CashSession.get_active()
        if session is None:
            if request.method == 'POST' and request.headers.get('X-POS-Ajax') == '1':
                return JsonResponse({'ok': False, 'error': NO_CASH_SESSION_MESSAGE, 'code': 'NO_CASH_SESSION'}, status=400)
            messages.warning(request, NO_CASH_SESSION_MESSAGE)
            return redirect(f"{reverse('finance:open_cash')}?{urlencode({'next': request.path})}")
        request.cash_session = session
        return view_func(request, *args, **kwargs)
    return wrapped


admin_required = _role_required(
    es_administrador, "Acceso denegado: Se requieren privilegios de administrador."
)
manager_required = _role_required(
    es_encargado_o_admin, "Acceso denegado: Se requiere rol de Encargado o Administrador."
)
