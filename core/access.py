from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

from .decorators import (
    CASHIER_GROUPS, es_administrador, es_encargado_o_admin,
)


OPERATOR_ACTIONS = frozenset({
    'sell', 'view_own_sales', 'reprint_receipt', 'view_customer_balance',
    'register_collection', 'receive_stock', 'open_cash', 'close_cash',
    'view_inventory', 'manage_customer_contact', 'view_suppliers',
})
MANAGER_ACTIONS = frozenset({
    'view_other_sales', 'view_product_cost', 'manage_current_account',
    'adjust_stock', 'authorize_return', 'view_cash_reports', 'manage_suppliers',
})
ADMIN_ACTIONS = frozenset({
    'view_blind_results', 'resolve_sync_conflicts', 'manage_users', 'manage_terminals',
})


def allows(user, action):
    if not user.is_authenticated or not user.is_active:
        return False
    if action in OPERATOR_ACTIONS:
        return (
            user.has_perm('sales.add_sale')
            or es_encargado_o_admin(user)
            or user.groups.filter(name__in=CASHIER_GROUPS).exists()
        )
    if action in MANAGER_ACTIONS:
        return es_encargado_o_admin(user)
    if action in ADMIN_ACTIONS:
        return es_administrador(user)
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
