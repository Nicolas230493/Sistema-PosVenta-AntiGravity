"""
SPEC-33 (archivo SPEC_32_PERMISOS_POR_ROL.md): permisos configurables por rol.

El catálogo vive en código. La base (core.RoleCapability) guarda solo lo que el Dueño o el
Superadmin eligieron para Cajero y Encargado; si falta una fila se usa el valor de fábrica.
Los valores de fábrica salen del relevamiento del paso 0 (IMPLEMENTADO_SPEC_33.txt): reproducen
exactamente los chequeos de rol que había antes de este spec.

- is_owner_or_superadmin(user): Dueño (grupo Administradores) o Superadmin (is_superuser).
- is_superadmin(user): solo is_superuser.
- has_cap(user, code): el Dueño y el Superadmin siempre; Cajero y Encargado según la matriz
  (con varios roles se suman); sin rol, nunca.
"""
import contextvars
import logging
from dataclasses import dataclass
from functools import wraps

from django.conf import settings

logger = logging.getLogger(__name__)

CASHIER = 'cajero'
MANAGER = 'encargado'
ROLES = (CASHIER, MANAGER)
ROLE_LABELS = {CASHIER: 'Cajero', MANAGER: 'Encargado'}

_CASHIER_GROUP_NAMES = ('Cajero', 'Cajeros')
_MANAGER_GROUP_NAMES = ('Encargado', 'Encargados')
_OWNER_GROUP_NAMES = ('Administrador', 'Administradores')


@dataclass(frozen=True)
class Capability:
    code: str
    label: str
    description: str
    area: str
    default_cajero: bool
    default_encargado: bool
    delegable_a: tuple = ROLES
    sensible: bool = False
    requires: tuple = ()
    risk: str = ''

    def default_for(self, role):
        if role not in self.delegable_a:
            return False
        return self.default_cajero if role == CASHIER else self.default_encargado


C, E = (CASHIER,), (MANAGER,)
CE = ROLES
# Auditoría 28-11: exportar inventario y las compras muestran costos y márgenes, que el Cajero no ve
# (view_product_cost): no se le pueden delegar.

CATALOG = (
    # Ventas
    Capability('pos.vender', 'Vender en el POS', 'Cobrar ventas en el punto de venta.', 'Ventas', True, True),
    Capability('pos.descuento_recargo', 'Descuento manual y recargo',
               'Aplicar un descuento o un recargo al cobrar (el Cajero sigue con su tope de descuento).',
               'Ventas', True, True),
    Capability('pos.fiado', 'Cobrar con Cuenta Corriente (fiado)', 'Fiarle al cliente dentro de su límite.',
               'Ventas', True, True),
    Capability('pos.canje_puntos', 'Canjear puntos', 'Descontar puntos del cliente al cobrar.', 'Ventas', True, True),
    Capability('pos.pedido_sena', 'Pedidos con seña', 'Registrar pedidos con seña y entregarlos.', 'Ventas', True, True),
    # SPEC-37: promociones
    Capability('pos.promo_elegir', 'Aplicar promos "Para elegir" en el cobro',
               'Elegir promos y cupones en el panel de cobro (jubilados, promo bancaria, cupón…).', 'Ventas', True, True),
    Capability('pos.promo_quitar', 'Quitar una promo automática de una venta',
               'Sacar de la venta una promo que se aplicó sola.', 'Ventas', False, False, delegable_a=E,
               sensible=True, risk='podrá cobrar sin las promos automáticas o quitarlas a pedido.'),
    Capability('ventas.historial', 'Ver historial de ventas', 'Listado de ventas (el Cajero ve las suyas).',
               'Ventas', True, True),
    Capability('ventas.anular', 'Anular ventas', 'Anular una venta completa y devolver el stock.', 'Ventas',
               False, True, sensible=True, requires=('ventas.historial',),
               risk='podrá anular ventas completas: el stock vuelve y el dinero sale de la caja.'),
    Capability('ventas.devolver', 'Devoluciones parciales', 'Devolver parte de una venta.', 'Ventas',
               False, True, sensible=True, requires=('ventas.historial',),
               risk='podrá registrar devoluciones: el dinero sale de la caja o se acredita al cliente.'),
    # Caja
    Capability('caja.abrir', 'Abrir caja', 'Abrir el turno de caja.', 'Caja', True, True),
    Capability('caja.cerrar', 'Cerrar caja (a ciegas)', 'Cerrar el turno declarando el efectivo.', 'Caja', True, True),
    Capability('caja.gasto', 'Gasto de Caja Chica', 'Registrar un gasto pagado con la caja del turno.',
               'Caja', False, True),
    Capability('caja.retiro_fuerte', 'Retiro a Caja Fuerte', 'Pasar efectivo del turno a la Caja Fuerte.',
               'Caja', False, True),
    Capability('caja.pago_proveedor', 'Pagar a proveedor desde Caja Chica',
               'Pagarle a un proveedor con el efectivo del turno.', 'Caja', False, True, sensible=True,
               requires=('proveedores.gestionar',),
               risk='podrá sacar efectivo del turno para pagarle a un proveedor.'),
    Capability('caja.panel', 'Panel de Caja', 'KPIs del turno e historial de turnos.', 'Caja', False, True),
    Capability('caja.reportes_cierre', 'Reportes de cierres', 'Ver, exportar y enviar los reportes de turnos.',
               'Caja', False, True),
    # Productos
    Capability('productos.ver', 'Ver productos', 'Listado de inventario, fichas y movimientos.', 'Productos', True, True),
    Capability('productos.editar', 'Crear y editar productos', 'Alta y edición de productos y categorías (sin precios).',
               'Productos', False, True, requires=('productos.ver',)),
    Capability('productos.borrar', 'Borrar o desactivar productos', 'Borrar, desactivar y reactivar productos; borrar categorías.',
               'Productos', False, True, sensible=True, requires=('productos.ver',),
               risk='podrá borrar o desactivar productos y categorías.'),
    Capability('productos.importar', 'Importar productos', 'Cargar productos desde Excel o CSV.', 'Productos',
               False, True, sensible=True, requires=('productos.ver',),
               risk='podrá crear y modificar productos en masa desde un archivo.'),
    Capability('productos.exportar', 'Exportar inventario y etiquetas', 'Excel, CSV, PDF y etiquetas.', 'Productos',
               False, True, requires=('productos.ver',), delegable_a=E),
    # Inventario
    Capability('inventario.entrada', 'Ingreso rápido', 'Registrar entrada de mercadería.', 'Inventario', False, True),
    Capability('inventario.ajuste', 'Ajustes de stock', 'Corregir el stock a mano.', 'Inventario', False, True,
               sensible=True, risk='podrá corregir el stock a mano.'),
    Capability('inventario.bajas', 'Bajas y mermas', 'Registrar mercadería perdida o vencida.', 'Inventario',
               False, True, sensible=True, risk='podrá dar de baja mercadería del stock.'),
    Capability('inventario.liquidacion', 'Liquidación por vencimiento', 'Aplicar descuento a productos por vencer.',
               'Inventario', False, True),
    # Compras
    Capability('compras.cargar', 'Compras directas', 'Cargar compras y ver su historial.', 'Compras', False, True, delegable_a=E),
    Capability('compras.recepcion', 'Recepción por escáner y remitos',
               'Recibir mercadería con el escáner y cargar remitos de proveedor.', 'Compras', True, True),
    Capability('compras.ordenes', 'Órdenes de compra', 'Órdenes de compra y asistente de pedidos.', 'Compras', False, True, delegable_a=E),
    Capability('proveedores.gestionar', 'Proveedores y su cuenta corriente',
               'Crear, editar y borrar proveedores; ver su cuenta corriente.', 'Compras', False, True),
    Capability('proveedores.ranking', 'Ranking de proveedores', 'Comparar proveedores por márgenes.', 'Compras',
               False, True, delegable_a=E, sensible=True, risk='verá los márgenes por proveedor.'),
    # Clientes
    Capability('clientes.gestionar', 'Crear y editar clientes', 'Alta y datos de contacto de clientes.', 'Clientes', True, True),
    Capability('clientes.cobrar', 'Registrar pagos de fiado', 'Cobrar deudas de cuenta corriente.', 'Clientes', True, True),
    # Precios
    Capability('precios.cambiar', 'Cambiar precio de venta y costo',
               'Cambiar precios en la ficha y al importar. Cada cambio queda en el historial.', 'Precios',
               False, False, delegable_a=E, sensible=True,
               risk='podrá cambiar precios y costos. Cada cambio queda en el historial.'),
    Capability('precios.listas', 'Gestionar listas de precios',
               'Reservado: hoy las listas se administran desde el Admin de Django.', 'Precios',
               False, False, delegable_a=E, sensible=True, risk='podrá gestionar las listas de precios.'),
    # Promociones (SPEC-37)
    Capability('promos.ver', 'Ver la pantalla de Promociones', 'Promos vigentes, programadas y sus resultados.',
               'Promociones', False, True),
    Capability('promos.gestionar', 'Crear, editar, duplicar y desactivar promos',
               'Cargar ofertas, cupones y descuentos de grupo.', 'Promociones', False, False, delegable_a=E,
               sensible=True, requires=('promos.ver',),
               risk='podrá crear descuentos y cupones que bajan el precio de venta.'),
    # Informes
    Capability('informes.bi', 'Informes / BI', 'Tablero de inteligencia de negocio.', 'Informes', False, False,
               delegable_a=E, sensible=True, risk='verá ventas, márgenes y rentabilidad del negocio.'),
    Capability('informes.ganancia', 'Ganancia Neta', 'Ganancia real del período.', 'Informes', False, False,
               delegable_a=E, sensible=True, risk='verá la ganancia neta del negocio.'),
    Capability('informes.fiscales', 'Reportes fiscales (IVA)', 'Débito fiscal y ventas por alícuota.', 'Informes',
               False, True, delegable_a=E, sensible=True, risk='verá la facturación del período.'),
    # Tesorería
    Capability('tesoreria.ver', 'Ver Caja Grande', 'Saldos de Caja Grande y libro mayor.', 'Tesorería', False, False,
               delegable_a=E, sensible=True, risk='verá los saldos de la Caja Grande.'),
    Capability('tesoreria.operar', 'Movimientos en Caja Grande', 'Registrar ingresos, egresos y pagos desde la Caja Grande.',
               'Tesorería', False, False, delegable_a=E, sensible=True, requires=('tesoreria.ver',),
               risk='podrá mover dinero de la Caja Grande.'),
    # SPEC-38: Centro de diagnóstico (el Encargado ve solo Inventario y Promociones, sin arreglar)
    Capability('diagnostico.ver', 'Ver el Centro de diagnóstico',
               'Problemas de Inventario y Promociones detectados por el sistema (sin Dinero ni Sistema).',
               'Diagnóstico', False, False, delegable_a=E),
)

CATALOG_BY_CODE = {cap.code: cap for cap in CATALOG}
_LEGACY_STAFF_EXTRA = frozenset({'informes.ganancia'})
POS_CAPABILITIES = ('pos.descuento_recargo', 'pos.fiado', 'pos.canje_puntos', 'pos.pedido_sena', 'pos.promo_elegir',
                    'pos.promo_quitar')
AREAS = tuple(dict.fromkeys(cap.area for cap in CATALOG))

# §4.3: funciones que nunca se delegan (filas informativas de la pantalla)
OWNER_ONLY_FUNCTIONS = (
    ('Usuarios', 'Cajeros, Encargados y Administradores.'),
    ('Permisos por rol', 'Esta pantalla.'),
    ('Configuración', 'Incluido el interruptor de arqueo ciego o visible.'),
    ('Actualización de precios en lote', 'Productos → Actualizar precios (SPEC-34).'),
    ('Cerrar caja con ventas offline pendientes', '"Cerrar igual…".'),
    ('Esperado y diferencia del arqueo', 'Resultado del cierre (con arqueo ciego).'),
)
SUPERADMIN_ONLY_FUNCTIONS = (
    ('Descargar backup', 'Herramientas.'),
    ('Admin de Django', 'Administración técnica.'),
    ('Superusuarios y permisos técnicos', 'Crear o modificar cuentas de superusuario.'),
)


class UnknownCapability(Exception):
    pass


# ---------- Roles ----------

def is_superadmin(user):
    return bool(user is not None and user.is_authenticated and user.is_active and user.is_superuser)


def _group_names(user):
    memo = _memo()
    key = ('groups', user.pk)
    if memo is not None and key in memo:
        return memo[key]
    names = frozenset(user.groups.values_list('name', flat=True))
    if memo is not None:
        memo[key] = names
    return names


def is_owner_or_superadmin(user):
    """Dueño (grupo Administrador/Administradores) o Superadmin: las funciones de §4.3 y todo el catálogo."""
    if user is None or not user.is_authenticated or not user.is_active:
        return False
    return user.is_superuser or bool(_group_names(user) & set(_OWNER_GROUP_NAMES))


def owner_kind(user):
    """'Superadmin' o 'Dueño' para el log de actividad."""
    return 'Superadmin' if is_superadmin(user) else 'Dueño'


def user_roles(user):
    """Roles configurables del usuario. is_staff sin grupo cuenta como Encargado (como es_encargado_o_admin)."""
    if user is None or not user.is_authenticated or not user.is_active:
        return frozenset()
    names = _group_names(user)
    roles = set()
    if names & set(_CASHIER_GROUP_NAMES):
        roles.add(CASHIER)
    if names & set(_MANAGER_GROUP_NAMES) or user.is_staff:
        roles.add(MANAGER)
    # Antes de SPEC-33, el permiso técnico sales.add_sale sin grupo ya hacía "operador": cuenta como Cajero
    if not roles and not (names & set(_OWNER_GROUP_NAMES)) and user.has_perm('sales.add_sale'):
        roles.add(CASHIER)
    return frozenset(roles)


def has_role(user):
    """Tiene algún rol del negocio (Dueño, Superadmin, Encargado o Cajero)."""
    return is_owner_or_superadmin(user) or bool(user_roles(user))


# ---------- Matriz ----------

_request_memo = contextvars.ContextVar('capability_memo', default=None)
_matrix_cache = {'token': None, 'matrix': None}


def _memo():
    return _request_memo.get()


def start_request_memo():
    return _request_memo.set({})


def end_request_memo(token):
    _request_memo.reset(token)


def _version_token():
    from django.db.models import Count, Max
    from .models import RoleCapability

    data = RoleCapability.objects.aggregate(last=Max('updated_at'), rows=Count('id'))
    return (data['last'], data['rows'])


def factory_matrix():
    return {role: {cap.code: cap.default_for(role) for cap in CATALOG} for role in ROLES}


def _apply_dependencies(values):
    """Una función sin su requisito queda apagada (defensa en el servidor, además de la validación al guardar)."""
    changed = True
    while changed:
        changed = False
        for code, enabled in values.items():
            if enabled and any(not values.get(req, False) for req in CATALOG_BY_CODE[code].requires):
                values[code] = False
                changed = True
    return values


def load_matrix():
    """Copia de la matriz rol -> {code: bool} (se puede modificar sin tocar la caché)."""
    return {role: dict(values) for role, values in _matrix().items()}


def _matrix():
    """Matriz compartida (solo lectura). Caché por proceso con clave de versión; memoizada dentro del request."""
    memo = _memo()
    if memo is not None and 'matrix' in memo:
        return memo['matrix']
    from .models import RoleCapability

    token = _version_token()
    if _matrix_cache['token'] != token or _matrix_cache['matrix'] is None:
        matrix = factory_matrix()
        for role, code, enabled in RoleCapability.objects.values_list('role', 'code', 'enabled'):
            cap = CATALOG_BY_CODE.get(code)
            if cap is None or role not in matrix:
                continue
            matrix[role][code] = bool(enabled) and role in cap.delegable_a
        for role in ROLES:
            _apply_dependencies(matrix[role])
        _matrix_cache.update(token=token, matrix=matrix)
    if memo is not None:
        memo['matrix'] = _matrix_cache['matrix']
    return _matrix_cache['matrix']


def invalidate_cache():
    _matrix_cache.update(token=None, matrix=None)
    memo = _memo()
    if memo is not None:
        memo.pop('matrix', None)


def _check_code(code):
    if code in CATALOG_BY_CODE:
        return True
    if settings.DEBUG:
        raise UnknownCapability(code)
    logger.error("Permiso por rol desconocido: %s", code)
    return False


def has_cap(user, code):
    if not _check_code(code):
        return False
    if is_owner_or_superadmin(user):
        return True
    roles = user_roles(user)
    if not roles:
        return False
    # Antes de SPEC-33, un is_staff sin grupo pasaba @manager_required y el middleware no lo frenaba
    # en Ganancia Neta (solo frenaba al grupo Encargados): se conserva para no cambiar su acceso.
    if code in _LEGACY_STAFF_EXTRA and user.is_staff and not (_group_names(user) & set(_MANAGER_GROUP_NAMES + _CASHIER_GROUP_NAMES)):
        return True
    matrix = _matrix()
    return any(matrix[role].get(code, False) for role in roles)


def user_capabilities(user):
    """Códigos habilitados para el usuario (para el POS offline y las plantillas)."""
    if is_owner_or_superadmin(user):
        return sorted(CATALOG_BY_CODE)
    roles = user_roles(user)
    if not roles:
        return []
    matrix = _matrix()
    return sorted(code for code in CATALOG_BY_CODE if any(matrix[r][code] for r in roles))


# ---------- Vistas ----------

def denied_message(code):
    cap = CATALOG_BY_CODE.get(code)
    label = cap.label.lower() if cap else 'esta función'
    return f"No tenés permiso para {label}. Pedile al Dueño que lo habilite."


def _wants_json(request):
    accept = request.headers.get('Accept', '')
    return (
        request.headers.get('X-POS-Ajax') == '1'
        or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or request.content_type == 'application/json'
        or ('application/json' in accept and 'text/html' not in accept)
        or '/api/' in request.path
    )


def deny(request, code, redirect_to='dashboard'):
    """Sin permiso: 403 JSON en APIs; en pantallas, vuelve con el aviso."""
    from django.contrib import messages
    from django.http import JsonResponse
    from django.shortcuts import redirect

    message = denied_message(code)
    if _wants_json(request):
        return JsonResponse({'ok': False, 'error': message, 'code': 'CAPABILITY_DENIED', 'capability': code}, status=403)
    messages.error(request, message)
    return redirect(redirect_to)


def capability_required(code, redirect_to='dashboard'):
    """
    Exige la función `code`. Sin ningún rol del negocio: 403 (como antes). Con rol pero sin la
    función: aviso y redirección (o 403 JSON en APIs).
    """
    _check_code(code)

    def decorate(view):
        from django.contrib.auth.decorators import login_required
        from django.core.exceptions import PermissionDenied

        @login_required
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not has_cap(request.user, code):
                if not has_role(request.user):
                    raise PermissionDenied
                return deny(request, code, redirect_to)
            return view(request, *args, **kwargs)
        wrapped.capability_code = code
        return wrapped
    return decorate


class CapabilityRequiredMixin:
    capability = None
    capability_redirect = 'dashboard'

    def dispatch(self, request, *args, **kwargs):
        from django.contrib.auth.views import redirect_to_login
        from django.core.exceptions import PermissionDenied

        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not has_cap(request.user, self.capability):
            if not has_role(request.user):
                raise PermissionDenied
            return deny(request, self.capability, self.capability_redirect)
        return super().dispatch(request, *args, **kwargs)


def require_cap(user, code):
    from django.core.exceptions import PermissionDenied
    if not has_cap(user, code):
        raise PermissionDenied(denied_message(code))


class CapabilityMemoMiddleware:
    """Memoiza roles y matriz durante un request (los cambios se ven en el request siguiente)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = start_request_memo()
        try:
            return self.get_response(request)
        finally:
            end_request_memo(token)


# ---------- Guardado desde la pantalla ----------

class CapabilityChangeError(Exception):
    pass


def resolve_changes(requested):
    """
    `requested`: {role: {code: bool}} completo o parcial. Valida delegabilidad y aplica dependencias
    en cascada. Devuelve (nueva_matriz, avisos). Lanza CapabilityChangeError ante un pedido inválido.
    """
    current = load_matrix()
    new = {role: dict(current[role]) for role in ROLES}
    for role, values in requested.items():
        if role not in ROLES:
            raise CapabilityChangeError(f"Rol inválido: {role}")
        for code, enabled in values.items():
            cap = CATALOG_BY_CODE.get(code)
            if cap is None:
                raise CapabilityChangeError(f"Función inexistente o no delegable: {code}")
            if enabled and role not in cap.delegable_a:
                raise CapabilityChangeError(f"«{cap.label}» no se puede dar al {ROLE_LABELS[role]}.")
            new[role][code] = bool(enabled) and role in cap.delegable_a
    notices = []
    for role in ROLES:
        values = new[role]
        # Activar una función activa sus requisitos; apagar un requisito apaga lo que depende de él
        for code, enabled in list(values.items()):
            # Solo lo que se prendió en este pedido: si el Dueño apagó el requisito y dejó tildada la
            # función dependiente (sin JS o con un POST armado), gana el requisito apagado.
            requested_on = requested.get(role, {}).get(code) and not current[role][code]
            if enabled and requested_on:
                for req in CATALOG_BY_CODE[code].requires:
                    if not values[req]:
                        values[req] = True
                        notices.append(f"{ROLE_LABELS[role]}: «{CATALOG_BY_CODE[code].label}» necesita "
                                       f"«{CATALOG_BY_CODE[req].label}», que también se activó.")
        before = dict(values)
        _apply_dependencies(values)
        for code in values:
            if before[code] and not values[code]:
                reqs = ', '.join(f"«{CATALOG_BY_CODE[r].label}»" for r in CATALOG_BY_CODE[code].requires)
                notices.append(f"{ROLE_LABELS[role]}: «{CATALOG_BY_CODE[code].label}» se desactivó porque necesita {reqs}.")
    return new, notices


def save_matrix(new, *, actor, ip=None, reason=''):
    """Guarda la matriz y deja una entrada PERMISO_ROL_CAMBIADO por cada función que cambió."""
    from django.db import transaction
    from .models import ActivityLog, RoleCapability

    if not is_owner_or_superadmin(actor):
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    current = load_matrix()
    changes = []
    with transaction.atomic():
        for role in ROLES:
            for cap in CATALOG:
                after = bool(new[role].get(cap.code, False)) and role in cap.delegable_a
                before = current[role][cap.code]
                row = RoleCapability.objects.filter(role=role, code=cap.code).first()
                if row is None:
                    RoleCapability.objects.create(role=role, code=cap.code, enabled=after, updated_by=actor)
                elif row.enabled != after:
                    row.enabled = after
                    row.updated_by = actor
                    row.save()
                if before != after:
                    changes.append((role, cap, before, after))
        kind = owner_kind(actor)
        for role, cap, before, after in changes:
            ActivityLog.objects.create(
                user=actor, module='Permisos', action='PERMISO_ROL_CAMBIADO', ip_address=ip,
                details=(f"Rol: {ROLE_LABELS[role]} | Función: {cap.code} ({cap.label}) | "
                         f"Antes: {'Sí' if before else 'No'} | Después: {'Sí' if after else 'No'} | "
                         f"Por: {actor.username} ({kind})" + (f" | {reason}" if reason else '')),
            )
    invalidate_cache()
    return changes


def last_change():
    from .models import RoleCapability
    return RoleCapability.objects.filter(updated_by__isnull=False).select_related('updated_by').order_by('-updated_at').first()


def _with_requirements(code):
    seen, stack = [], [code]
    while stack:
        current = stack.pop()
        if current not in seen:
            seen.append(current)
            stack.extend(CATALOG_BY_CODE[current].requires)
    return seen


def revoked_at(user, code):
    """
    Desde cuándo el usuario no tiene `code`: la última vez que se apagó para alguno de sus roles
    (la función o un requisito). None si no consta que se haya apagado (p. ej. nunca la tuvo).
    """
    from django.db.models import Max
    from .models import RoleCapability

    roles = user_roles(user)
    if not roles:
        return None
    return RoleCapability.objects.filter(
        role__in=roles, code__in=_with_requirements(code), enabled=False,
    ).aggregate(last=Max('updated_at'))['last']


def log_offline_revoked(*, user, sale, codes):
    """§6: venta offline aceptada aunque el usuario ya no tenía el permiso."""
    from .models import ActivityLog
    for code in codes:
        ActivityLog.objects.create(
            user=user, module='Ventas', action='VENTA_OFFLINE_PERMISO_REVOCADO',
            details=f"Venta #{sale.pk} | Permiso: {code} ({CATALOG_BY_CODE[code].label}) | Usuario: {user.username}",
        )


def ensure_default_rows():
    """Crea las filas que falten con el valor de fábrica (setup_groups). Devuelve cuántas creó."""
    from .models import RoleCapability

    existing = set(RoleCapability.objects.values_list('role', 'code'))
    rows = [RoleCapability(role=role, code=cap.code, enabled=cap.default_for(role))
            for role in ROLES for cap in CATALOG if (role, cap.code) not in existing]
    RoleCapability.objects.bulk_create(rows)
    if rows:
        invalidate_cache()
    return len(rows)
