"""
Signo de cada movimiento de inventario y saldo del kardex.

Los movimientos guardan la cantidad siempre positiva; el sentido sale del tipo y, en los ajustes (ADJ),
de la referencia. Lo usan la pantalla del kardex y el chequeo stock.kardex de la SPEC-38, para que
los dos lean igual el mismo historial.
"""
import re
from collections import defaultdict
from decimal import Decimal

IN_TYPES = ('IN', 'PURCHASE_IN', 'SALE_CANCEL_IN', 'AUTO_ADJUST_IN')
OUT_TYPES = ('OUT',)

# SPEC-38: correcciones del Centro de diagnóstico
DIAG_PREFIX = 'Corrección por diagnóstico'
DIAG_STOCK_PREFIX = f'{DIAG_PREFIX}: stock'      # corrige el campo stock; no mueve mercadería (neutro)
DIAG_KARDEX_PREFIX = f'{DIAG_PREFIX}: kardex'    # registra la diferencia en el kardex (con signo)

_COUNT = re.compile(r'\(\s*(-?[\d.]+)\s*->\s*(-?[\d.]+)\s*\)')


def signed_quantity(movement_type, quantity, reference=''):
    quantity = Decimal(str(quantity or 0))
    reference = reference or ''
    if movement_type in IN_TYPES:
        return quantity
    if movement_type in OUT_TYPES:
        return -quantity
    if movement_type == 'ADJ':
        if reference.startswith(DIAG_STOCK_PREFIX):
            return Decimal('0')
        match = _COUNT.search(reference)
        if match and reference.startswith('Conteo'):
            before, after = Decimal(match.group(1)), Decimal(match.group(2))
            return quantity if after >= before else -quantity
        return -quantity if '(-' in reference else quantity
    return Decimal('0')


def kardex_balances(product_ids=None):
    """{product_id: saldo según los movimientos} (solo productos con al menos un movimiento)."""
    from .models import InventoryMovement

    movements = InventoryMovement.objects.all()
    if product_ids is not None:
        movements = movements.filter(product_id__in=list(product_ids))
    balances = defaultdict(lambda: Decimal('0'))
    for product_id, movement_type, quantity, reference in movements.values_list(
            'product_id', 'movement_type', 'quantity', 'reference').iterator():
        balances[product_id] += signed_quantity(movement_type, quantity, reference)
    return dict(balances)


def record_initial_stock(product, user=None, reference='Stock inicial'):
    """SPEC-38: el stock con el que se da de alta un producto queda en el kardex (si no, stock.kardex no cierra)."""
    from .models import InventoryMovement
    if product.stock and product.stock > 0:
        InventoryMovement.objects.create(product=product, quantity=product.stock, movement_type='IN',
                                         reference=reference[:100], reason='Alta del producto', user=user)


def record_stock_change(product, old_stock, user=None, label='Ajuste por importación', reason='Importación de archivo'):
    """SPEC-38: un cambio de stock hecho por fuera de los movimientos (importación) queda como ajuste."""
    from .models import InventoryMovement
    old_stock = Decimal(str(old_stock or 0))
    diff = Decimal(str(product.stock or 0)) - old_stock
    if diff:
        InventoryMovement.objects.create(product=product, quantity=abs(diff), movement_type='ADJ',
                                         reference=f"{label} ({'+' if diff > 0 else '-'}{abs(diff)})"[:100],
                                         reason=reason, user=user)
