"""SPEC-AUDIT-26 Capa 1 (dinámica): la Ganancia Neta ignora los movimientos que no son gasto operativo."""
import re
from datetime import timedelta
from decimal import Decimal as D

from django.utils import timezone

from .findings import ALTO, CRITICO
from .sandbox import isolated
from .utils import base_dir, line_of, read

LAYER = 1


def run(report, fx):
    check_net_profit_neutral_movements(report, fx)


def check_net_profit_neutral_movements(report, fx):
    from finance.models import CashExpense, TreasuryMovement as TM
    from finance.services import close_session, net_profit
    from finance.treasury import record_movement, register_manual_movement, shift_relief

    start, end = timezone.now() - timedelta(days=1), timezone.now() + timedelta(days=1)
    with isolated():
        before = net_profit(start, end)
        register_manual_movement(category=TM.CAPITAL_IN, channel=TM.CASH, amount=D('50000'), user=fx.admin)
        register_manual_movement(category=TM.OTHER_IN, channel=TM.DIGITAL, amount=D('20000'), user=fx.admin)
        register_manual_movement(category=TM.OWNER_DRAW, channel=TM.CASH, amount=D('700'), user=fx.admin)
        register_manual_movement(category=TM.FLOAT_TO_POS, channel=TM.CASH, amount=D('200'), user=fx.admin)
        record_movement(category=TM.SUPPLIER_PAYMENT, channel=TM.DIGITAL, amount=D('900'), user=fx.admin)
        shift_relief(amount=D('300'), user=fx.cashier)
        CashExpense.objects.create(session=fx.session, amount=D('500'), description='Pago proveedor auditoría',
                                   kind=CashExpense.KIND_SUPPLIER_PAYMENT)
        CashExpense.objects.create(session=fx.session, amount=D('50'), description='Devolución auditoría',
                                   kind=CashExpense.KIND_REFUND)
        close_session(user=fx.cashier, declared_cash=D('2000'), declared_digital=D('0'))
        after = net_profit(start, end)
        neutral_ok = (after['expenses'], after['treasury_expenses'], after['net_profit']) == (
            before['expenses'], before['treasury_expenses'], before['net_profit'])

        # Control positivo: un gasto real sí debe restar
        register_manual_movement(category=TM.ADMIN_EXPENSE, channel=TM.CASH, amount=D('100'), user=fx.admin)
        real = net_profit(start, end)
        positive_ok = real['net_profit'] == after['net_profit'] - D('100')

    report.check(LAYER, 'Ganancia Neta con aportes, retiros, rendiciones y pagos a proveedor', 9)
    if not neutral_ok:
        report.add(LAYER, CRITICO, 'L1-GN-NEUTROS', 'Movimientos neutros alteran la Ganancia Neta',
                   detail=(f"Antes: gastos ${before['expenses']}, Caja Grande ${before['treasury_expenses']}, neta ${before['net_profit']}. "
                           f"Después de aportes, retiro del dueño, fondeo, pago a proveedor, alivio, devolución y cierre: "
                           f"gastos ${after['expenses']}, Caja Grande ${after['treasury_expenses']}, neta ${after['net_profit']}."),
                   file='finance/services.py', line=line_of('finance/services.py', 'def net_profit'),
                   fix='Solo CashExpense.KIND_EXPENSE y TreasuryMovement.OPERATING_EXPENSE_CATEGORIES restan.')
    if not positive_ok:
        report.add(LAYER, ALTO, 'L1-GN-GASTO', 'Un gasto de administración de Caja Grande no resta en la Ganancia Neta',
                   detail=f"Neta antes ${after['net_profit']}, después de un ADMIN_EXPENSE de $100: ${real['net_profit']}.",
                   file='finance/treasury.py', line=line_of('finance/treasury.py', 'def operating_expenses'),
                   fix='operating_expenses() debe sumar OPERATING_EXPENSE_CATEGORIES del período.')


def check_pos_promotions_parity(report):
    """El POS muestra un total calculado en JS; el servidor recalcula con sus promociones."""
    from sales.models import Promotion

    path = 'templates/sales/pos.html'
    text = read(base_dir() / path)
    if not text:
        return
    # SPEC-27: el precio de cada renglón se calcula en static/js/pos-pricing.js (si el POS lo usa)
    pricing = read(base_dir() / 'static/js/pos-pricing.js') if 'pos-pricing.js' in text else ''
    server_types = {value for value, _ in Promotion.TYPES}
    source = text + pricing
    handled = set(re.findall(r"\b\w+\.type\s*[!=]==?\s*'([A-Z_]+)'", source))
    # SPEC-37: el motor JS agrupa tipos en listas (const PERCENT_TYPES = ['PERCENT', ...]) que recorre por tipo
    for group in re.findall(r"const\s+[A-Z_]+_TYPES\s*=\s*\[([^\]]*)\]", source):
        handled |= set(re.findall(r"'([A-Z_]+)'", group))
    missing = sorted(server_types - handled)
    uses_categories = 'category_ids' in pricing or 'category_ids' in text.split('const promotions', 1)[-1].split('function updateCart', 1)[-1]
    report.check(LAYER, 'Paridad de promociones POS (JS) ↔ servidor', len(server_types))
    if missing or not uses_categories:
        parts = []
        if missing:
            parts.append(f"tipos que el POS no calcula: {', '.join(missing)}")
        if not uses_categories:
            parts.append('el POS ignora las promociones por categoría (category_ids)')
        report.add(LAYER, ALTO, 'L1-PROMO-PARIDAD', 'El total que muestra el POS no coincide con el que registra el servidor',
                   detail=('; '.join(parts) + '. El cajero cobra el total de pantalla, pero la venta se guarda con el total del '
                           'servidor (con la promo): la diferencia aparece como sobrante en el arqueo. Con pago mixto o seña '
                           'el servidor rechaza la venta ("La suma de los pagos debe ser igual al total") y, si era offline, '
                           'queda trabada en la cola para siempre.'),
                   file=path, line=line_of(path, "promo.type === 'PERCENT'"),
                   reproduce='Crear una promo PERCENT por categoría (o un 2x1) vigente, vender un producto de esa categoría en el POS y comparar el total de pantalla con el ticket.',
                   fix='Portar _apply_server_promotions a JS (categorías, DAY_DISCOUNT, FIXED_QTY) o pedir el total al servidor antes de cobrar.')
