from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

from .capabilities import has_cap, has_role, is_owner_or_superadmin, user_roles, MANAGER

# SPEC-33: las acciones que corresponden a una función del catálogo se deciden con la matriz de
# permisos por rol (core/capabilities.py). Las demás siguen fijas por rol, como antes: no son
# funciones configurables (ver el relevamiento del paso 0 en IMPLEMENTADO_SPEC_33.txt).
CAPABILITY_ACTIONS = {
    'sell': 'pos.vender',
    'view_own_sales': 'ventas.historial',
    'register_collection': 'clientes.cobrar',
    'receive_stock': 'compras.recepcion',
    'open_cash': 'caja.abrir',
    'close_cash': 'caja.cerrar',
    'manage_customer_contact': 'clientes.gestionar',
    'manage_suppliers': 'proveedores.gestionar',
    'manage_current_account': 'compras.ordenes',
}

# Fijas: cualquier rol del negocio (Cajero, Encargado, Dueño o Superadmin)
OPERATOR_ACTIONS = frozenset({
    'view_inventory', 'reprint_receipt', 'view_customer_balance', 'view_suppliers',
    # §6: sincronizar ventas ya hechas offline nunca depende de un permiso revocado después
    'sync_offline',
})
# Fijas: Encargado, Dueño o Superadmin
MANAGER_ACTIONS = frozenset({
    'view_other_sales', 'view_product_cost', 'override_prices', 'manage_customer_credit',
    'delete_customer', 'view_forced_adjustments', 'export_sales',
})
# §4.3: Dueño y Superadmin
ADMIN_ACTIONS = frozenset({
    'view_blind_results', 'resolve_sync_conflicts', 'manage_users', 'manage_terminals',
})


def _is_manager(user):
    return is_owner_or_superadmin(user) or MANAGER in user_roles(user)


def allows(user, action):
    if user is None or not user.is_authenticated or not user.is_active:
        return False
    if action in CAPABILITY_ACTIONS:
        return has_cap(user, CAPABILITY_ACTIONS[action])
    if action in OPERATOR_ACTIONS:
        return has_role(user) or user.has_perm('sales.add_sale')
    if action in MANAGER_ACTIONS:
        return _is_manager(user)
    if action in ADMIN_ACTIONS:
        return is_owner_or_superadmin(user)
    return False


def require_action(user, action):
    if not allows(user, action):
        raise PermissionDenied


def action_required(action):
    def decorate(view):
        @login_required
        @wraps(view)
        def authorized(request, *args, **kwargs):
            require_action(request.user, action)
            return view(request, *args, **kwargs)
        return authorized
    return decorate
